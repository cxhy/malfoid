"""Snapshot ingest tests (offline)."""

from __future__ import annotations

import json
from pathlib import Path

import ingest_book_v2
import pytest
import segment_state
import source_snapshot


def _markdown(path: Path, chapters: list[tuple[int, str]]) -> Path:
    body = []
    for number, text in chapters:
        body.append(f"# Chapter {number}\n\n{text}")
    path.write_text("\n\n".join(body) + "\n", encoding="utf-8")
    return path


def _book(tmp_path: Path, chapters: list[tuple[int, str]]) -> Path:
    works = tmp_path / "works" / "series"
    source = _markdown(tmp_path / "initial.md", chapters)
    result = ingest_book_v2.ingest_book(
        works,
        series_id="snapshot-test",
        title="Snapshot Test",
        author="tester",
        book_number=1,
        sources=[source],
        book_title="Book 1",
        complete=False,
    )
    return Path(result["book_dir"])


def _snapshot(tmp_path: Path, chapters: list[tuple[int, str]]) -> Path:
    downloads = tmp_path / "downloads" / "series"
    derived = _markdown(tmp_path / f"download-{len(chapters)}.md", chapters)
    return Path(source_snapshot.create_snapshot(downloads, derived_files=[derived])["snapshot"])


def test_ingest_snapshot_carries_unchanged_targets_and_adds_chapter(tmp_path: Path) -> None:
    book = _book(tmp_path, [(1, "First chapter.")])
    chapter_path = segment_state.chapter_path(book, 1)
    chapter = segment_state.load_chapter(chapter_path)
    text = next(segment for segment in chapter["segments"] if segment["kind"] == "text")
    text["target"] = "第一章。"
    segment_state.save_chapter(chapter_path, chapter)

    snapshot = _snapshot(tmp_path, [(1, "First chapter."), (2, "Second chapter.")])
    result = ingest_book_v2.ingest_snapshot(
        tmp_path / "works" / "series",
        snapshot,
        series_id="snapshot-test",
        title="Snapshot Test",
        author="tester",
        book_number=1,
        book_title="Book 1",
    )

    assert result["plan"]["added"] == [2]
    assert result["plan"]["unchanged"] == [1]
    carried = segment_state.load_chapter(chapter_path)
    carried_text = next(segment for segment in carried["segments"] if segment["kind"] == "text")
    assert carried_text["target"] == "第一章。"
    new = segment_state.load_chapter(segment_state.chapter_path(book, 2))
    assert new["segments"][0]["target"] is None

    meta = json.loads((book / "meta.json").read_text(encoding="utf-8"))
    assert meta["source_snapshot"] == snapshot.name
    current = json.loads(
        (tmp_path / "downloads" / "series" / "current.json").read_text(encoding="utf-8")
    )
    assert current["ingested_snapshot"] == snapshot.name
    assert current["ingested_through"] == 2
    assert current["source_complete"] is False


def test_ingest_snapshot_refuses_to_drop_existing_chapters(tmp_path: Path) -> None:
    book = _book(tmp_path, [(1, "First chapter."), (2, "Second chapter.")])
    snapshot = _snapshot(tmp_path, [(1, "First chapter.")])

    with pytest.raises(ingest_book_v2.SnapshotMismatch, match="missing existing chapters"):
        ingest_book_v2.ingest_snapshot(
            tmp_path / "works" / "series",
            snapshot,
            series_id="snapshot-test",
            title="Snapshot Test",
            author="tester",
            book_number=1,
            book_title="Book 1",
        )
    assert segment_state.chapter_path(book, 2).is_file()


def test_ingest_snapshot_replaces_changed_chapter(tmp_path: Path) -> None:
    book = _book(tmp_path, [(1, "First chapter.")])
    chapter_path = segment_state.chapter_path(book, 1)
    chapter = segment_state.load_chapter(chapter_path)
    text = next(segment for segment in chapter["segments"] if segment["kind"] == "text")
    text["target"] = "旧译文。"
    segment_state.save_chapter(chapter_path, chapter)

    snapshot = _snapshot(tmp_path, [(1, "Changed first chapter."), (2, "Second chapter.")])
    result = ingest_book_v2.ingest_snapshot(
        tmp_path / "works" / "series",
        snapshot,
        series_id="snapshot-test",
        title="Snapshot Test",
        author="tester",
        book_number=1,
        book_title="Book 1",
    )

    assert result["plan"]["changed"] == [1]
    replaced = segment_state.load_chapter(chapter_path)
    replaced_text = next(segment for segment in replaced["segments"] if segment["kind"] == "text")
    assert replaced_text["source"] == "Changed first chapter."
    assert replaced_text["target"] is None
    assert any((book / "archive").rglob("ch-01.json"))
