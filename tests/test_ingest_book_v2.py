"""v2 book ingestion entry tests (offline)."""

from __future__ import annotations

import json
from pathlib import Path

import book_state
import ingest_book_v2
import segment_state


def test_ingest_book_creates_series_book_and_chapters(tmp_path: Path) -> None:
    root = tmp_path / "series"
    source = tmp_path / "source.txt"
    source.write_text("=== Book 1: Chapter 5-7 ===\n\nOne.\n\nCh 6\n\nTwo.\n", encoding="utf-8")
    summary = ingest_book_v2.ingest_book(
        root,
        series_id="hp",
        title="Test",
        author="A",
        book_number=1,
        sources=[source],
        book_title="Book 1",
    )
    assert summary["chapter_count"] == 2
    assert summary["source_complete"] is True
    assert book_state.is_series_root(root)
    book = book_state.resolve_book(root, 1)
    meta = json.loads((book / "meta.json").read_text(encoding="utf-8"))
    assert meta["source_complete"] is True
    assert [c["index"] for c in meta["chapters"]] == [5, 6]


def test_ingest_book_can_mark_partial(tmp_path: Path) -> None:
    root = tmp_path / "series"
    source = tmp_path / "source.txt"
    source.write_text("=== Book 1: Chapter 5-7 ===\n\nOne.\n", encoding="utf-8")
    summary = ingest_book_v2.ingest_book(
        root,
        series_id="hp",
        title="Test",
        author="A",
        book_number=1,
        sources=[source],
        book_title="Book 1",
        complete=False,
    )
    assert summary["source_complete"] is False


def test_ingest_book_ignores_bare_book_label_before_first_chapter(tmp_path: Path) -> None:
    root = tmp_path / "series"
    source = tmp_path / "source.txt"
    source.write_text(
        "=== Book 2: Chapters 1-5 ===\n\nBook 2\n\nCh 1\n\nOne.\n\nCh 2\n\nTwo.\n",
        encoding="utf-8",
    )
    summary = ingest_book_v2.ingest_book(
        root,
        series_id="hp",
        title="Test",
        author="A",
        book_number=2,
        sources=[source],
        book_title="Book 2",
    )
    assert summary["chapter_count"] == 2
    book = book_state.resolve_book(root, 2)
    meta = json.loads((book / "meta.json").read_text(encoding="utf-8"))
    assert [c["index"] for c in meta["chapters"]] == [1, 2]


def test_ingest_book_supports_decimal_chapter_numbers(tmp_path: Path) -> None:
    root = tmp_path / "series"
    source = tmp_path / "source.txt"
    source.write_text(
        "=== Book 4: Chapters 23-23.5 ===\n\n"
        "Ch 23\n\nTwenty-three.\n\n"
        "Ch 23.5\n\nTwenty-three point five.\n\n"
        "Ch 37\n\nThirty-seven.\n\n"
        "Ch 37.5\n\nThirty-seven point five.\n",
        encoding="utf-8",
    )
    summary = ingest_book_v2.ingest_book(
        root,
        series_id="hp",
        title="Test",
        author="A",
        book_number=4,
        sources=[source],
        book_title="Book 4",
    )
    assert summary["chapter_count"] == 4
    book = book_state.resolve_book(root, 4)
    meta = json.loads((book / "meta.json").read_text(encoding="utf-8"))
    assert [c["index"] for c in meta["chapters"]] == [23, 23.5, 37, 37.5]
    names = sorted(p.name for p in (book / "source" / "chapters").glob("ch-*.json"))
    assert names == ["ch-23.5.json", "ch-23.json", "ch-37.5.json", "ch-37.json"]
    assert segment_state.render_book(book).startswith("# Ch 23")


def test_ingest_book_handles_combined_and_parenthetical_markers(tmp_path: Path) -> None:
    root = tmp_path / "series"
    source = tmp_path / "source.txt"
    source.write_text(
        "=== Book 4: Chapters 8-9 ===\n\n"
        "Ch 8\n\nEight.\n\n"
        "Ch 9 (Combination)\n\nNine.\n\n"
        "Ch 30 happens as it normally does, and this is prose.\n\n"
        "Ch 33+34\n\nThirty-three and thirty-four.\n",
        encoding="utf-8",
    )
    summary = ingest_book_v2.ingest_book(
        root,
        series_id="hp",
        title="Test",
        author="A",
        book_number=4,
        sources=[source],
        book_title="Book 4",
    )
    assert summary["chapter_count"] == 3
    book = book_state.resolve_book(root, 4)
    meta = json.loads((book / "meta.json").read_text(encoding="utf-8"))
    assert [c["index"] for c in meta["chapters"]] == [8, 9, 33]
    chapter = segment_state.load_chapter(segment_state.chapter_path(book, 9))
    texts = [seg["source"] for seg in chapter["segments"] if seg["kind"] == "text"]
    assert "Ch 30 happens as it normally does, and this is prose." in texts


def test_ingest_records_covered_chapters_and_uses_them_for_headings(tmp_path: Path) -> None:
    root = tmp_path / "series"
    source = tmp_path / "source.txt"
    source.write_text(
        "=== Book 3: Chapters 1-22 ===\n\n"
        "Ch 1-4\n\nOne.\n\n"
        "Ch18-19-20\n\nTwo.\n\n"
        "Ch 21-22\n\nThree.\n",
        encoding="utf-8",
    )
    summary = ingest_book_v2.ingest_book(
        root,
        series_id="hp",
        title="Test",
        author="A",
        book_number=3,
        sources=[source],
        book_title="Book 3",
    )
    assert summary["chapter_count"] == 3
    book = book_state.resolve_book(root, 3)
    meta = json.loads((book / "meta.json").read_text(encoding="utf-8"))
    assert [c["covered_chapters"] for c in meta["chapters"]] == [[1, 4], [18, 19, 20], [21, 22]]
    first = segment_state.load_chapter(segment_state.chapter_path(book, 1))
    assert first["covered_chapters"] == [1, 4]
    assert segment_state.display_chapter_heading(first) == "第一至四章"


def test_reingest_reuses_targets_for_unchanged_segments(tmp_path: Path) -> None:
    root = tmp_path / "series"
    first_source = tmp_path / "first.txt"
    first_source.write_text(
        "Ch 1\n\nOne stays.\n\nOne changes.\n\nCh 2\n\nTwo stays.\n",
        encoding="utf-8",
    )
    ingest_book_v2.ingest_book(
        root,
        series_id="hp",
        title="Test",
        author="A",
        book_number=1,
        sources=[first_source],
        book_title="Book 1",
    )
    book = book_state.resolve_book(root, 1)
    chapter = segment_state.load_chapter(segment_state.chapter_path(book, 1))
    chapter["segments"][1]["target"] = "第一段不变。"
    chapter["segments"][2]["target"] = "第二段会变。"
    segment_state.save_chapter(segment_state.chapter_path(book, 1), chapter)
    chapter2 = segment_state.load_chapter(segment_state.chapter_path(book, 2))
    chapter2["segments"][1]["target"] = "第二章不变。"
    segment_state.save_chapter(segment_state.chapter_path(book, 2), chapter2)

    updated_source = tmp_path / "updated.txt"
    updated_source.write_text(
        "Ch 1\n\nOne stays.\n\nOne has changed.\n\nCh 2\n\nTwo stays.\n\nCh 3\n\nThree is new.\n",
        encoding="utf-8",
    )
    ingest_book_v2.ingest_book(
        root,
        series_id="hp",
        title="Test",
        author="A",
        book_number=1,
        sources=[updated_source],
        book_title="Book 1",
    )
    chapter = segment_state.load_chapter(segment_state.chapter_path(book, 1))
    assert chapter["segments"][1]["target"] == "第一段不变。"
    assert chapter["segments"][2]["target"] is None
    chapter2 = segment_state.load_chapter(segment_state.chapter_path(book, 2))
    assert chapter2["segments"][1]["target"] == "第二章不变。"
    chapter3 = segment_state.load_chapter(segment_state.chapter_path(book, 3))
    assert chapter3["segments"][1]["source"] == "Three is new."
    archives = list((book / "archive").glob("*/chapters/ch-01.json"))
    assert archives, "changed chapter should be archived before overwrite"


def test_append_book_adds_chapter_without_touching_existing_state(tmp_path: Path) -> None:
    root = tmp_path / "series"
    first = tmp_path / "ch1.txt"
    first.write_text("Ch 1\n\nOne stays.\n", encoding="utf-8")
    ingest_book_v2.ingest_book(
        root,
        series_id="hp",
        title="Test",
        author="A",
        book_number=1,
        sources=[first],
        book_title="Book 1",
        complete=False,
    )
    book = book_state.resolve_book(root, 1)
    chapter = segment_state.load_chapter(segment_state.chapter_path(book, 1))
    chapter["segments"][1]["target"] = "第一段译文。"
    segment_state.save_chapter(segment_state.chapter_path(book, 1), chapter)
    before = segment_state.chapter_path(book, 1).read_bytes()

    second = tmp_path / "ch2.txt"
    second.write_text("Two is new.\n\nSecond paragraph.\n", encoding="utf-8")
    summary = ingest_book_v2.append_book(
        root,
        series_id="hp",
        title="Test",
        author="A",
        book_number=1,
        sources=[second],
        book_title="Book 1",
    )
    assert summary["chapter_count"] == 2
    assert summary["source_complete"] is False
    assert segment_state.chapter_path(book, 1).read_bytes() == before
    assert not (book / "archive").exists() or not list((book / "archive").glob("*"))

    new = segment_state.load_chapter(segment_state.chapter_path(book, 2))
    assert new["chapter"] == 2
    assert new["title"] == "Chapter 2"
    assert new["segments"][0]["kind"] == "heading"
    assert new["segments"][0]["source"] == "Chapter 2"
    texts = [seg["source"] for seg in new["segments"] if seg["kind"] == "text"]
    assert texts == ["Two is new.", "Second paragraph."]

    meta = json.loads((book / "meta.json").read_text(encoding="utf-8"))
    assert [c["index"] for c in meta["chapters"]] == [1, 2]
    work_md = (book / "source" / "work.md").read_text(encoding="utf-8")
    assert "One stays." in work_md and "Two is new." in work_md


def test_append_book_rejects_chapter_number_collision(tmp_path: Path) -> None:
    root = tmp_path / "series"
    first = tmp_path / "ch1.txt"
    first.write_text("Ch 1\n\nOne.\n", encoding="utf-8")
    ingest_book_v2.ingest_book(
        root,
        series_id="hp",
        title="Test",
        author="A",
        book_number=1,
        sources=[first],
        book_title="Book 1",
    )
    duplicate = tmp_path / "duplicate.txt"
    duplicate.write_text("Ch 1\n\nAgain.\n", encoding="utf-8")
    book = book_state.resolve_book(root, 1)
    try:
        ingest_book_v2.append_book(
            root,
            series_id="hp",
            title="Test",
            author="A",
            book_number=1,
            sources=[duplicate],
            book_title="Book 1",
        )
    except ValueError as exc:
        assert "collide" in str(exc)
    else:
        raise AssertionError("duplicate chapter number should be rejected")
    assert not segment_state.chapter_path(book, 1).with_name("ch-1.json").exists()


def test_append_book_keeps_marked_chapter_number(tmp_path: Path) -> None:
    root = tmp_path / "series"
    first = tmp_path / "ch1.txt"
    first.write_text("Ch 1\n\nOne.\n", encoding="utf-8")
    ingest_book_v2.ingest_book(
        root,
        series_id="hp",
        title="Test",
        author="A",
        book_number=1,
        sources=[first],
        book_title="Book 1",
    )
    book = book_state.resolve_book(root, 1)
    before = segment_state.chapter_path(book, 1).read_bytes()

    marked = tmp_path / "ch5.txt"
    marked.write_text("Ch 5\n\nFive.\n", encoding="utf-8")
    ingest_book_v2.append_book(
        root,
        series_id="hp",
        title="Test",
        author="A",
        book_number=1,
        sources=[marked],
        book_title="Book 1",
    )
    assert segment_state.chapter_path(book, 1).read_bytes() == before
    assert segment_state.chapter_path(book, 5).is_file()
    meta = json.loads((book / "meta.json").read_text(encoding="utf-8"))
    assert [c["index"] for c in meta["chapters"]] == [1, 5]


def test_append_book_continues_numbering_across_sources(tmp_path: Path) -> None:
    root = tmp_path / "series"
    first = tmp_path / "ch1.txt"
    first.write_text("Ch 1\n\nOne.\n", encoding="utf-8")
    ingest_book_v2.ingest_book(
        root,
        series_id="hp",
        title="Test",
        author="A",
        book_number=1,
        sources=[first],
        book_title="Book 1",
    )
    second = tmp_path / "ch2.txt"
    second.write_text("Two.\n", encoding="utf-8")
    third = tmp_path / "ch3.txt"
    third.write_text("Three.\n", encoding="utf-8")
    ingest_book_v2.append_book(
        root,
        series_id="hp",
        title="Test",
        author="A",
        book_number=1,
        sources=[second, third],
        book_title="Book 1",
        complete=True,
    )
    book = book_state.resolve_book(root, 1)
    meta = json.loads((book / "meta.json").read_text(encoding="utf-8"))
    assert [c["index"] for c in meta["chapters"]] == [1, 2, 3]
    assert meta["source_complete"] is True
    assert segment_state.load_chapter(segment_state.chapter_path(book, 2))["title"] == "Chapter 2"
    assert segment_state.load_chapter(segment_state.chapter_path(book, 3))["title"] == "Chapter 3"


def test_append_book_rejects_chapter_number_collision_without_writing(tmp_path: Path) -> None:
    root = tmp_path / "series"
    first = tmp_path / "ch1.txt"
    first.write_text("Ch 1\n\nOne.\n", encoding="utf-8")
    ingest_book_v2.ingest_book(
        root,
        series_id="hp",
        title="Test",
        author="A",
        book_number=1,
        sources=[first],
        book_title="Book 1",
    )
    book = book_state.resolve_book(root, 1)
    before = segment_state.chapter_path(book, 1).read_bytes()
    duplicate = tmp_path / "duplicate.txt"
    duplicate.write_text("Ch 1\n\nAgain.\n", encoding="utf-8")
    try:
        ingest_book_v2.append_book(
            root,
            series_id="hp",
            title="Test",
            author="A",
            book_number=1,
            sources=[duplicate],
            book_title="Book 1",
        )
    except ValueError as exc:
        assert "collide" in str(exc)
    else:
        raise AssertionError("duplicate chapter number should be rejected")
    assert segment_state.chapter_path(book, 1).read_bytes() == before
