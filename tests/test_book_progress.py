"""Derived book progress tests (offline)."""

from __future__ import annotations

import json
from pathlib import Path

import book_progress
import segment_state


def _book(tmp_path: Path) -> Path:
    book = tmp_path / "works" / "series" / "books" / "book-01"
    (book / "source" / "chapters").mkdir(parents=True)
    (book / "work_temp").mkdir()
    (book / "translation").mkdir()
    meta = {
        "series_id": "series",
        "book_number": 1,
        "source_complete": False,
        "source_snapshot": "20260101T000000Z",
    }
    (book / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return book


def _chapter(book: Path, number: int, target: str | None) -> None:
    chapter = {
        "chapter": number,
        "title": f"Chapter {number}",
        "segments": [
            {
                "index": 0,
                "kind": "text",
                "source": f"Source {number}",
                "source_hash": f"hash-{number}",
                "target": target,
            }
        ],
    }
    segment_state.save_chapter(segment_state.chapter_path(book, number), chapter)


def test_progress_derives_translation_review_and_delivery(tmp_path: Path) -> None:
    book = _book(tmp_path)
    _chapter(book, 1, "译文一")
    _chapter(book, 2, None)

    review = book / "translation" / "review" / "ch-01"
    review.mkdir(parents=True)
    (review / "summary.json").write_text(
        json.dumps({"verdict": "PASS", "counts": {"PASS": 1, "FAIL": 0}}), encoding="utf-8"
    )
    (book / "translation" / "Book One - Ch 01.md").write_text("译文一\n", encoding="utf-8")
    (book / "work_temp" / "progress.jsonl").write_text(
        json.dumps(
            {
                "chapter": 1,
                "pending": 1,
                "translated": 1,
                "polished": 1,
                "failures": 0,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    progress = book_progress.build_progress(book)

    first = progress["chapters"][0]
    assert first["chapter"] == 1
    assert first["translated"] is True
    assert first["polished"] is True
    assert first["reviewed"] is True
    assert first["review_verdict"] == "PASS"
    assert first["delivered"] is True
    assert first["delivery_files"] == ["Book One - Ch 01.md"]
    second = progress["chapters"][1]
    assert second["translated"] is False
    assert second["missing_segments"] == 1
    assert second["missing_source_words"] == 1
    assert second["polished"] is False
    assert second["reviewed"] is False
    assert progress["summary"]["pending"] == [2]


def test_progress_infers_polish_from_a_completed_final_batch(tmp_path: Path) -> None:
    book = _book(tmp_path)
    _chapter(book, 1, "译文一")
    _chapter(book, 2, None)
    (book / "work_temp" / "progress.jsonl").write_text(
        json.dumps({"chapter": 1, "pending": 1, "translated": 1, "polished": 1, "failures": 0})
        + "\n",
        encoding="utf-8",
    )

    progress = book_progress.build_progress(book)

    assert progress["chapters"][0]["polished"] is True


def test_progress_marks_full_book_delivery_for_all_chapters(tmp_path: Path) -> None:
    book = _book(tmp_path)
    _chapter(book, 1, "译文一")
    _chapter(book, 2, "译文二")
    (book / "translation" / "Book One.md").write_text("全文\n", encoding="utf-8")

    progress = book_progress.build_progress(book)

    assert [chapter["delivered"] for chapter in progress["chapters"]] == [True, True]
    assert progress["chapters"][0]["delivery_files"] == ["Book One.md"]


def test_progress_handles_multi_chapter_review_label(tmp_path: Path) -> None:
    book = _book(tmp_path)
    _chapter(book, 1, "译文一")
    _chapter(book, 2, "译文二")
    review = book / "translation" / "review" / "ch-01-ch-02"
    review.mkdir(parents=True)
    (review / "summary.json").write_text(json.dumps({"verdict": "FAIL"}), encoding="utf-8")

    progress = book_progress.build_progress(book)

    assert [chapter["reviewed"] for chapter in progress["chapters"]] == [True, True]
    assert [chapter["review_verdict"] for chapter in progress["chapters"]] == ["FAIL", "FAIL"]
