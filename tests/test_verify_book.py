"""Deterministic delivery verification tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import segment_state
import verify_book


def _segment(index: int, source: str, target: str, *, kind: str = "text") -> dict:
    return {
        "index": index,
        "kind": kind,
        "source": source,
        "source_hash": segment_state.source_hash(source),
        "target": target,
    }


def _book(
    tmp_path: Path,
    *,
    heading: str = "第一章",
    text: str = "德拉科妮娅等待着。",
    title: str = "Chapter 1",
) -> Path:
    book = tmp_path / "book"
    (book / "meta.json").parent.mkdir(parents=True, exist_ok=True)
    (book / "meta.json").write_text("{}", encoding="utf-8")
    chapter = {
        "chapter": 1,
        "title": title,
        "heading_level": 1,
        "segments": [
            _segment(0, "Chapter 1", heading, kind="heading"),
            _segment(1, "Draconia waited.", text),
        ],
    }
    segment_state.save_chapter(segment_state.chapter_path(book, 1), chapter)
    return book


def _set_text(book: Path, text: str) -> None:
    path = segment_state.chapter_path(book, 1)
    chapter = segment_state.load_chapter(path)
    chapter["segments"][1]["target"] = text
    segment_state.save_chapter(path, chapter)


def test_verify_book_passes_a_clean_book(tmp_path: Path) -> None:
    report = verify_book.verify_book(_book(tmp_path))
    assert report["ok"] is True
    assert report["errors"] == []


def test_verify_book_reports_missing_targets(tmp_path: Path) -> None:
    book = _book(tmp_path)
    path = segment_state.chapter_path(book, 1)
    chapter = segment_state.load_chapter(path)
    chapter["segments"][1]["target"] = ""
    segment_state.save_chapter(path, chapter)
    report = verify_book.verify_book(book)
    assert report["ok"] is False
    assert any(item["kind"] == "missing_targets" for item in report["errors"])


def test_verify_book_rejects_bare_draco_and_english(tmp_path: Path) -> None:
    book = _book(tmp_path)
    _set_text(book, "德拉科等待着 Harry。")
    report = verify_book.verify_book(book)
    kinds = {item["kind"] for item in report["errors"]}
    assert "bare_draco" in kinds
    assert "english_residue" in kinds


def test_verify_book_reports_glossary_variant_drift(tmp_path: Path) -> None:
    book = _book(tmp_path, text="他靠快速咒语课程学魔法。")
    glossary = {
        "version": 2,
        "high_frequency_top_n": 20,
        "applied_meta_hashes": {},
        "terms": [
            {
                "id": "Kwikspell",
                "source": "Kwikspell",
                "target": "速成咒术课程",
                "aliases": [],
                "category": "item",
                "gender": "unknown",
                "confidence": "high",
                "frequency": 1,
                "evidence_refs": [],
                "notes": "",
                "forbidden_targets": ["快速咒语课程"],
            }
        ],
    }
    path = book / "work_temp" / "glossary.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(glossary, ensure_ascii=False), encoding="utf-8")
    report = verify_book.verify_book(book)
    assert report["ok"] is False
    assert any(item["kind"] == "glossary_variant" for item in report["errors"])


def test_verify_book_heading_format_is_a_warning_for_custom_titles(tmp_path: Path) -> None:
    report = verify_book.verify_book(_book(tmp_path, heading="第1章", title="Prologue"))
    assert report["ok"] is True
    assert any(item["kind"] == "heading_digits" for item in report["warnings"])


def test_verify_book_uses_the_deterministic_heading(tmp_path: Path) -> None:
    report = verify_book.verify_book(_book(tmp_path, heading="第1章-6", title="Ch1-6"))
    assert report["ok"] is True
    assert report["warnings"] == []


def test_verify_book_allows_the_canonical_foreign_inscription(tmp_path: Path) -> None:
    book = _book(
        tmp_path,
        text="铭文：“Erised stra ehru oyt ube cafru oyt on wohsi”。",
    )
    report = verify_book.verify_book(book)
    assert report["ok"] is True
    assert report["counts"]["english_words"] == 0


def test_verify_book_strict_translation_coverage_turns_warning_into_error(
    tmp_path: Path,
) -> None:
    book = _book(tmp_path)
    path = segment_state.chapter_path(book, 1)
    chapter = segment_state.load_chapter(path)
    source = ("甲" * 150) + "\n---\n" + ("乙" * 100)
    chapter["segments"][1]["source"] = source
    chapter["segments"][1]["source_hash"] = segment_state.source_hash(source)
    chapter["segments"][1]["target"] = "只翻译了前半段。" * 5
    segment_state.save_chapter(path, chapter)
    report = verify_book.verify_book(book)
    assert report["ok"] is True
    assert report["counts"]["paragraph_repairs"] == 1
    assert any(item["kind"] == "possible_missing_scene_tail" for item in report["warnings"])
    strict = verify_book.verify_book(book, strict_translation_coverage=True)
    assert strict["ok"] is False
    assert any(item["kind"] == "possible_missing_scene_tail" for item in strict["errors"])


def test_verify_book_can_limit_checks_to_selected_chapters(tmp_path: Path) -> None:
    book = _book(tmp_path)
    second = {
        "chapter": 2,
        "title": "Chapter 2",
        "heading_level": 1,
        "segments": [
            _segment(0, "Chapter 2", "第二章", kind="heading"),
            _segment(1, "Still untranslated.", ""),
        ],
    }
    segment_state.save_chapter(segment_state.chapter_path(book, 2), second)

    full = verify_book.verify_book(book)
    selected = verify_book.verify_book(book, chapters=[1])

    assert full["ok"] is False
    assert selected["ok"] is True
    assert selected["counts"]["chapters"] == 1


def test_verify_book_rejects_unknown_chapter_selection(tmp_path: Path) -> None:
    book = _book(tmp_path)
    with pytest.raises(ValueError):
        verify_book.verify_book(book, chapters=[99])
    with pytest.raises(ValueError):
        verify_book.verify_book(book, chapters=[1, 99])
    with pytest.raises(ValueError):
        verify_book.verify_book(book, chapters=[])


def test_verify_book_main_rejects_an_empty_chapter_selection(tmp_path: Path) -> None:
    book = _book(tmp_path)
    with pytest.raises(SystemExit):
        verify_book.main([str(book), "--chapters", ""])


def _set_source_and_target(book: Path, source: str, target: str) -> None:
    path = segment_state.chapter_path(book, 1)
    chapter = segment_state.load_chapter(path)
    chapter["segments"][1]["source"] = source
    chapter["segments"][1]["source_hash"] = segment_state.source_hash(source)
    chapter["segments"][1]["target"] = target
    segment_state.save_chapter(path, chapter)


def test_verify_book_warns_on_quote_count_mismatch(tmp_path: Path) -> None:
    book = _book(tmp_path)
    _set_source_and_target(book, "“Hello,” she said.", "你好，她说。")
    report = verify_book.verify_book(book)
    assert report["ok"] is True
    assert report["counts"]["quote_structure_warnings"] == 1
    assert any(item["kind"] == "quote_structure" for item in report["warnings"])


def test_verify_book_warns_when_target_breaks_balanced_quotes(tmp_path: Path) -> None:
    book = _book(tmp_path)
    _set_source_and_target(book, "“Hello,” she said.", "“你好，她说。")
    report = verify_book.verify_book(book)
    assert report["ok"] is True
    assert report["counts"]["quote_structure_warnings"] == 1


def test_verify_book_ignores_source_side_quote_imbalance(tmp_path: Path) -> None:
    book = _book(tmp_path)
    _set_source_and_target(book, "”Hello!”", "“你好！”")
    report = verify_book.verify_book(book)
    assert report["ok"] is True
    assert report["counts"]["quote_structure_warnings"] == 0


def test_verify_book_accepts_matching_quote_counts(tmp_path: Path) -> None:
    book = _book(tmp_path)
    _set_source_and_target(book, "“Hello,” she said.", "“你好，”她说。")
    report = verify_book.verify_book(book)
    assert report["ok"] is True
    assert report["counts"]["quote_structure_warnings"] == 0


def test_verify_book_accepts_straight_to_curly_quote_conversion(tmp_path: Path) -> None:
    book = _book(tmp_path)
    _set_source_and_target(book, '"Hello," she said.', "“你好，”她说。")
    report = verify_book.verify_book(book)
    assert report["ok"] is True
    assert report["counts"]["quote_structure_warnings"] == 0


def test_verify_book_warns_when_target_drops_straight_quoted_pair(tmp_path: Path) -> None:
    book = _book(tmp_path)
    _set_source_and_target(book, '"Hi," he said.', "你好，他说。")
    report = verify_book.verify_book(book)
    assert report["ok"] is True
    assert report["counts"]["quote_structure_warnings"] == 1


def test_verify_book_accepts_unmatched_straight_quote_source(tmp_path: Path) -> None:
    book = _book(tmp_path)
    _set_source_and_target(book, '"Hi, he said.', "“你好，”他说。")
    report = verify_book.verify_book(book)
    assert report["ok"] is True
    assert report["counts"]["quote_structure_warnings"] == 0


def test_verify_book_accepts_matching_single_newline_paragraphs(tmp_path: Path) -> None:
    book = _book(tmp_path)
    _set_source_and_target(book, "First line.\nSecond line.", "第一行。\n第二行。")
    report = verify_book.verify_book(book)
    assert report["ok"] is True
    assert report["counts"]["paragraph_mismatches"] == 0


def test_verify_book_warns_when_paragraphs_are_repairable(tmp_path: Path) -> None:
    book = _book(tmp_path)
    _set_source_and_target(book, "First line.\nSecond line.", "第一行。第二行。")
    report = verify_book.verify_book(book)
    assert report["ok"] is True
    assert report["counts"]["paragraph_repairs"] == 1
    assert any(item["kind"] == "paragraph_structure_repaired" for item in report["warnings"])


def test_verify_book_accepts_matching_blank_line_paragraphs(tmp_path: Path) -> None:
    book = _book(tmp_path)
    _set_source_and_target(book, "First paragraph.\n\nSecond paragraph.", "第一段。\n\n第二段。")
    report = verify_book.verify_book(book)
    assert report["ok"] is True


def test_verify_book_warns_when_blank_line_paragraphs_are_repairable(
    tmp_path: Path,
) -> None:
    book = _book(tmp_path)
    _set_source_and_target(book, "First paragraph.\n\nSecond paragraph.", "第一段。第二段。")
    report = verify_book.verify_book(book)
    assert report["ok"] is True
    assert report["counts"]["paragraph_repairs"] == 1


def test_verify_book_accepts_continuation_parts_with_line_boundary(tmp_path: Path) -> None:
    book = _book(tmp_path)
    path = segment_state.chapter_path(book, 1)
    chapter = segment_state.load_chapter(path)
    chapter["segments"] = [
        chapter["segments"][0],
        {
            "index": 1,
            "kind": "text",
            "source": "First line.\n",
            "source_hash": segment_state.source_hash("First line.\n"),
            "target": "第一行。",
        },
        {
            "index": 2,
            "kind": "text",
            "source": "Second line.",
            "source_hash": segment_state.source_hash("Second line."),
            "target": "第二行。",
            "cont": True,
        },
    ]
    segment_state.save_chapter(path, chapter)
    report = verify_book.verify_book(book)
    assert report["ok"] is True


def test_verify_book_checks_paragraphs_around_embedded_separator(tmp_path: Path) -> None:
    book = _book(tmp_path)
    source = "First line.\nSecond line.\n---\nThird line.\nFourth line."
    target = "第一行。\n第二行。\n---\n第三行。\n第四行。"
    _set_source_and_target(book, source, target)
    report = verify_book.verify_book(book)
    assert report["ok"] is True
    assert report["counts"]["paragraph_mismatches"] == 0


def test_verify_book_warns_when_text_before_embedded_separator_is_repairable(
    tmp_path: Path,
) -> None:
    book = _book(tmp_path)
    source = "First line.\nSecond line.\n---\nThird line.\nFourth line."
    target = "第一行。第二行。\n---\n第三行。\n第四行。"
    _set_source_and_target(book, source, target)
    report = verify_book.verify_book(book)
    assert report["ok"] is True
    assert report["counts"]["paragraph_repairs"] == 1


def test_verify_book_warns_when_missing_embedded_separator_is_repairable(
    tmp_path: Path,
) -> None:
    book = _book(tmp_path)
    source = "First line.\nSecond line.\n---\nThird line.\nFourth line."
    target = "第一行。\n第二行。\n第三行。\n第四行。"
    _set_source_and_target(book, source, target)
    report = verify_book.verify_book(book)
    assert report["ok"] is True
    assert report["counts"]["paragraph_repairs"] == 1


def test_verify_book_warns_when_continuation_merge_around_separator_is_repairable(
    tmp_path: Path,
) -> None:
    book = _book(tmp_path)
    path = segment_state.chapter_path(book, 1)
    chapter = segment_state.load_chapter(path)
    chapter["segments"] = [
        chapter["segments"][0],
        {
            "index": 1,
            "kind": "text",
            "source": "First line.\nSecond line.",
            "source_hash": segment_state.source_hash("First line.\nSecond line."),
            "target": "第一行。第二行。",
        },
        {
            "index": 2,
            "kind": "text",
            "cont": True,
            "source": "Third line.\n---\nFourth line.",
            "source_hash": segment_state.source_hash("Third line.\n---\nFourth line."),
            "target": "第三行。\n---\n第四行。",
        },
    ]
    segment_state.save_chapter(path, chapter)
    report = verify_book.verify_book(book)
    assert report["ok"] is True
    assert report["counts"]["paragraph_repairs"] == 1


def test_verify_book_treats_wrapped_source_lines_as_one_paragraph(tmp_path: Path) -> None:
    book = _book(tmp_path)
    _set_source_and_target(
        book,
        "And the worst part was that the younger version of her was becoming increasingly\ndifficult to distinguish.",
        "而最糟的是，年轻版的她正变得越来越难分辨。",
    )
    report = verify_book.verify_book(book)
    assert report["ok"] is True
    assert report["counts"]["paragraph_mismatches"] == 0
    assert report["counts"]["paragraph_repairs"] == 0


def test_verify_book_rejects_paragraph_alignment_with_large_deviation(
    tmp_path: Path,
) -> None:
    book = _book(tmp_path)
    _set_source_and_target(
        book,
        "First.\nSecond.",
        "甲。乙。丙。丁。戊。己。庚。辛。壬。癸。子。丑。",
    )
    report = verify_book.verify_book(book)
    assert report["ok"] is False
    assert any(item["kind"] == "paragraph_structure" for item in report["errors"])
