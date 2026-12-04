"""Issue lifecycle ledger tests (offline)."""

from __future__ import annotations

from pathlib import Path

import issue_ledger
import segment_state


def _book(tmp_path: Path) -> tuple[Path, list[dict]]:
    book = tmp_path / "book"
    chapters_dir = book / "source" / "chapters"
    chapters_dir.mkdir(parents=True)
    source = "Draco waited."
    chapter = {
        "chapter": 1,
        "segments": [
            {
                "index": 0,
                "kind": "text",
                "source": source,
                "source_hash": segment_state.source_hash(source),
                "target": "德拉科等待着。",
            }
        ],
    }
    segment_state.save_chapter(chapters_dir / "ch-01.json", chapter)
    return book, [chapter]


def _record(chapters: list[dict], *, status: str = "confirmed", message: str = "误译") -> dict:
    segment = chapters[0]["segments"][0]
    return {
        "candidate": {
            "chapter": 1,
            "segment_index": 0,
            "message": message,
            "proposal": "改掉",
            "category": "mistranslation",
            "severity": "medium",
        },
        "status": status,
        "reason": "evidence supports it",
        "evidence": [
            {
                "chapter": 1,
                "segment_index": 0,
                "ref": "ch-01:0",
                "source": segment["source"],
                "target": segment["target"],
            }
        ],
    }


def test_confirmed_review_creates_a_ledger_entry(tmp_path: Path) -> None:
    book, chapters = _book(tmp_path)
    issue_ledger.ingest_review(
        book,
        chapters,
        [_record(chapters)],
        scope_chapters=[1],
        round_label="review@1",
    )
    ledger = issue_ledger.load(book)
    entry = next(iter(ledger["issues"].values()))
    assert entry["status"] == "confirmed"
    assert entry["chapter"] == 1
    assert entry["observations"][0]["message"] == "误译"
    assert issue_ledger.summary(book)["by_status"]["confirmed"] == 1


def test_paraphrase_keeps_the_same_issue_slot(tmp_path: Path) -> None:
    book, chapters = _book(tmp_path)
    issue_ledger.ingest_review(
        book,
        chapters,
        [_record(chapters, message="误译")],
        scope_chapters=[1],
        round_label="review@1",
    )
    first = next(iter(issue_ledger.load(book)["issues"].values()))["id"]
    issue_ledger.ingest_review(
        book,
        chapters,
        [_record(chapters, message="意思译错了")],
        scope_chapters=[1],
        round_label="review@2",
    )
    ledger = issue_ledger.load(book)
    assert len(ledger["issues"]) == 1
    assert first in ledger["issues"]


def test_full_scope_absence_marks_not_rereported(tmp_path: Path) -> None:
    book, chapters = _book(tmp_path)
    issue_ledger.ingest_review(
        book,
        chapters,
        [_record(chapters)],
        scope_chapters=[1],
        round_label="review@1",
    )
    issue_ledger.ingest_review(
        book,
        chapters,
        [],
        scope_chapters=[1],
        round_label="review@2",
        full_scope=True,
    )
    entry = next(iter(issue_ledger.load(book)["issues"].values()))
    assert entry["status"] == "not_rereported"


def test_smoke_round_does_not_close_issues(tmp_path: Path) -> None:
    book, chapters = _book(tmp_path)
    issue_ledger.ingest_review(
        book,
        chapters,
        [_record(chapters)],
        scope_chapters=[1],
        round_label="review@1",
    )
    issue_ledger.ingest_review(
        book,
        chapters,
        [],
        scope_chapters=[1],
        round_label="smoke@1",
        full_scope=False,
    )
    entry = next(iter(issue_ledger.load(book)["issues"].values()))
    assert entry["status"] == "confirmed"


def test_fix_outcomes_update_the_lifecycle(tmp_path: Path) -> None:
    book, chapters = _book(tmp_path)
    issue_ledger.ingest_review(
        book,
        chapters,
        [_record(chapters)],
        scope_chapters=[1],
        round_label="review@1",
    )
    issue_ledger.ingest_fix(
        book,
        [
            {
                "chapter": 1,
                "index": 0,
                "status": "applied",
                "before": "德拉科等待着。",
                "after": "德拉科等着。",
            }
        ],
        round_label="fix@1",
    )
    entry = next(iter(issue_ledger.load(book)["issues"].values()))
    assert entry["status"] == "fixed"
    assert entry["fixes"][0]["raw_status"] == "applied"

    issue_ledger.ingest_fix(
        book,
        [{"chapter": 1, "index": 0, "status": "failed"}],
        round_label="fix@2",
    )
    entry = next(iter(issue_ledger.load(book)["issues"].values()))
    assert entry["status"] == "still_failing"


def test_changed_since_review_is_a_manual_edit(tmp_path: Path) -> None:
    book, chapters = _book(tmp_path)
    issue_ledger.ingest_review(
        book,
        chapters,
        [_record(chapters)],
        scope_chapters=[1],
        round_label="review@1",
    )
    issue_ledger.ingest_fix(
        book,
        [{"chapter": 1, "index": 0, "status": "changed_since_review"}],
        round_label="fix@1",
    )
    entry = next(iter(issue_ledger.load(book)["issues"].values()))
    assert entry["status"] == "manual_edit"


def test_rejected_evidence_dismisses_an_existing_slot(tmp_path: Path) -> None:
    book, chapters = _book(tmp_path)
    issue_ledger.ingest_review(
        book,
        chapters,
        [_record(chapters)],
        scope_chapters=[1],
        round_label="review@1",
    )
    issue_ledger.ingest_review(
        book,
        chapters,
        [_record(chapters, status="rejected")],
        scope_chapters=[1],
        round_label="review@2",
    )
    entry = next(iter(issue_ledger.load(book)["issues"].values()))
    assert entry["status"] == "dismissed"


def test_changed_source_creates_a_new_slot(tmp_path: Path) -> None:
    book, chapters = _book(tmp_path)
    issue_ledger.ingest_review(
        book,
        chapters,
        [_record(chapters)],
        scope_chapters=[1],
        round_label="review@1",
    )
    chapter = chapters[0]
    chapter["segments"][0]["source"] = "Draco waited longer."
    chapter["segments"][0]["source_hash"] = segment_state.source_hash(
        chapter["segments"][0]["source"]
    )
    segment_state.save_chapter(book / "source" / "chapters" / "ch-01.json", chapter)
    issue_ledger.ingest_review(
        book,
        chapters,
        [_record(chapters)],
        scope_chapters=[1],
        round_label="review@2",
    )
    assert len(issue_ledger.load(book)["issues"]) == 2
