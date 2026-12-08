"""Source ingestion, segment state and Markdown rendering tests (ticket 02)."""

from __future__ import annotations

import json
from pathlib import Path

import book_state
import segment_state

MARKDOWN_SOURCE = """# Chapter 1: Start

First paragraph with *emphasis*.

Second **paragraph**.

# Chapter 2: End

Final paragraph.
"""

MARKER_SOURCE = """=== Book 1: Chapter 5-7 ===

First paragraph.

Second paragraph.

=== Book 1: Chapters 8-12 ===

Third paragraph.
"""


def _book(tmp_path: Path) -> Path:
    root = tmp_path / "series"
    book_state.create_series(
        root,
        series_id="hp-tsundere",
        title="Tsundere",
        author="GuardBro",
        books=[{"number": 1, "title": "Book 1"}],
    )
    return book_state.resolve_book(root, 1)


def test_markdown_source_becomes_chapters_and_segments(tmp_path: Path) -> None:
    source = tmp_path / "book.md"
    source.write_text(MARKDOWN_SOURCE, encoding="utf-8")
    chapters = segment_state.read_source(source)
    assert [c["title"] for c in chapters] == ["Chapter 1: Start", "Chapter 2: End"]
    assert [c["chapter"] for c in chapters] == [1, 2]
    first = chapters[0]
    assert [s["kind"] for s in first["segments"]] == ["heading", "text", "text"]
    assert first["segments"][0]["source"] == "Chapter 1: Start"
    assert first["segments"][0]["level"] == 1
    assert first["segments"][1]["source"] == "First paragraph with *emphasis*."
    assert first["segments"][2]["source"] == "Second **paragraph**."
    assert [s["index"] for s in first["segments"]] == [0, 1, 2]


def test_wattpad_marker_source_becomes_chapters(tmp_path: Path) -> None:
    source = tmp_path / "book.txt"
    source.write_text(MARKER_SOURCE, encoding="utf-8")
    chapters = segment_state.read_source(source)
    assert [c["title"] for c in chapters] == [
        "Book 1: Chapter 5-7",
        "Book 1: Chapters 8-12",
    ]
    assert chapters[0]["segments"][0]["kind"] == "heading"
    assert chapters[0]["segments"][0]["level"] == 1
    assert [s["source"] for s in chapters[0]["segments"][1:]] == [
        "First paragraph.",
        "Second paragraph.",
    ]


def test_source_without_headings_is_one_chapter(tmp_path: Path) -> None:
    source = tmp_path / "notes.txt"
    source.write_text("One paragraph.\n\nTwo paragraph.\n", encoding="utf-8")
    chapters = segment_state.read_source(source)
    assert len(chapters) == 1
    assert chapters[0]["title"] == "notes"
    assert [s["kind"] for s in chapters[0]["segments"]] == ["text", "text"]


def test_text_before_the_first_heading_is_its_own_chapter(tmp_path: Path) -> None:
    source = tmp_path / "book.md"
    source.write_text("Intro paragraph.\n\n# Chapter 1: Start\n\nBody.\n", encoding="utf-8")
    chapters = segment_state.read_source(source)
    assert [c["title"] for c in chapters] == ["book", "Chapter 1: Start"]
    assert [s["kind"] for s in chapters[0]["segments"]] == ["text"]
    assert chapters[1]["segments"][0]["kind"] == "heading"


def test_every_heading_starts_a_chapter(tmp_path: Path) -> None:
    source = tmp_path / "book.md"
    source.write_text(
        "# Chapter 1: Start\n\n## Scene One\n\nText.\n\n# Chapter 2: End\n\nMore.\n",
        encoding="utf-8",
    )
    chapters = segment_state.read_source(source)
    assert [c["title"] for c in chapters] == [
        "Chapter 1: Start",
        "Scene One",
        "Chapter 2: End",
    ]
    assert chapters[0]["segments"][0]["level"] == 1
    assert chapters[1]["segments"][0]["level"] == 2
    assert chapters[1]["segments"][1]["source"] == "Text."


def test_segment_hashes_are_stable_and_content_addressed(tmp_path: Path) -> None:
    source = tmp_path / "book.md"
    source.write_text(MARKDOWN_SOURCE, encoding="utf-8")
    first = segment_state.read_source(source)
    second = segment_state.read_source(source)
    assert [s["source_hash"] for s in first[0]["segments"]] == [
        s["source_hash"] for s in second[0]["segments"]
    ]
    assert segment_state.source_hash("abc") == segment_state.source_hash("abc")
    assert segment_state.source_hash("abc") != segment_state.source_hash("abd")
    assert len(segment_state.source_hash("abc")) == 64


def test_chapter_state_round_trips_through_json(tmp_path: Path) -> None:
    source = tmp_path / "book.md"
    source.write_text(MARKDOWN_SOURCE, encoding="utf-8")
    chapter = segment_state.read_source(source)[0]
    path = segment_state.chapter_path(tmp_path / "book", 1)
    segment_state.save_chapter(path, chapter)
    loaded = segment_state.load_chapter(path)
    assert loaded == chapter


def test_render_markdown_reproduces_headings_and_paragraphs(tmp_path: Path) -> None:
    source = tmp_path / "book.md"
    source.write_text(MARKDOWN_SOURCE, encoding="utf-8")
    chapters = segment_state.read_source(source)
    rendered = segment_state.render_markdown(chapters[0])
    assert rendered == (
        "# Chapter 1: Start\n\nFirst paragraph with *emphasis*.\n\nSecond **paragraph**."
    )


def test_verify_round_trip_accepts_and_rejects(tmp_path: Path) -> None:
    source = tmp_path / "book.md"
    source.write_text(MARKDOWN_SOURCE, encoding="utf-8")
    chapter = segment_state.read_source(source)[0]
    assert segment_state.verify_round_trip(chapter) is True
    chapter["segments"].append(
        {
            "index": 3,
            "kind": "heading",
            "source": "Extra",
            "source_hash": segment_state.source_hash("Extra"),
            "target": None,
            "level": 1,
        }
    )
    assert segment_state.verify_round_trip(chapter) is False


def test_ingest_source_writes_chapter_state_work_md_and_meta(tmp_path: Path) -> None:
    book = _book(tmp_path)
    source = tmp_path / "book.txt"
    source.write_text(MARKER_SOURCE, encoding="utf-8")
    paths = segment_state.ingest_source(book, source)
    assert [p.name for p in paths] == ["ch-01.json", "ch-02.json"]
    assert (book / "source" / "chapters" / "ch-01.json").is_file()
    assert (book / "source" / "work.md").is_file()
    meta = json.loads((book / "meta.json").read_text(encoding="utf-8"))
    assert meta["chapter_count"] == 2
    assert [c["index"] for c in meta["chapters"]] == [1, 2]
    assert meta["chapters"][0]["title"] == "Book 1: Chapter 5-7"
    assert meta["source_files"] == [str(source)]


def test_reingest_does_not_delete_unrelated_chapter_state(tmp_path: Path) -> None:
    book = _book(tmp_path)
    extra = segment_state.chapter_path(book, 99)
    segment_state.save_chapter(
        extra,
        {"chapter": 99, "title": "Extra", "heading_level": 1, "segments": []},
    )
    source = tmp_path / "book.txt"
    source.write_text(MARKER_SOURCE, encoding="utf-8")
    segment_state.ingest_source(book, source)
    assert extra.is_file()


def test_render_book_orders_chapters_numerically(tmp_path: Path) -> None:
    book = _book(tmp_path)
    for number, title in ((99, "Ninety-nine"), (100, "One hundred")):
        segment_state.save_chapter(
            segment_state.chapter_path(book, number),
            {
                "chapter": number,
                "title": title,
                "heading_level": 1,
                "segments": [
                    {
                        "index": 0,
                        "kind": "heading",
                        "source": title,
                        "source_hash": segment_state.source_hash(title),
                        "target": None,
                        "level": 1,
                    }
                ],
            },
        )
    rendered = segment_state.render_book(book)
    assert rendered.index("Ninety-nine") < rendered.index("One hundred")


def test_render_book_joins_chapters_in_order(tmp_path: Path) -> None:
    book = _book(tmp_path)
    source = tmp_path / "book.txt"
    source.write_text(MARKER_SOURCE, encoding="utf-8")
    segment_state.ingest_source(book, source)
    rendered = segment_state.render_book(book)
    assert rendered.startswith("# Book 1: Chapter 5-7\n\nFirst paragraph.")
    assert "# Book 1: Chapters 8-12" in rendered
    assert rendered.index("First paragraph.") < rendered.index("Third paragraph.")


def test_render_markdown_translated_mode_uses_targets_and_falls_back_to_source() -> None:
    chapter = {
        "chapter": 1,
        "title": "Chapter 1",
        "heading_level": 1,
        "segments": [
            {
                "index": 0,
                "kind": "heading",
                "source": "Chapter 1",
                "source_hash": segment_state.source_hash("Chapter 1"),
                "target": "第一章",
                "level": 1,
            },
            {
                "index": 1,
                "kind": "text",
                "source": "First part.",
                "source_hash": segment_state.source_hash("First part."),
                "target": "第一段。",
            },
            {
                "index": 2,
                "kind": "text",
                "source": "Second part.",
                "source_hash": segment_state.source_hash("Second part."),
                "target": "第二段。",
                "cont": True,
            },
            {
                "index": 3,
                "kind": "text",
                "source": "Untranslated source.",
                "source_hash": segment_state.source_hash("Untranslated source."),
                "target": None,
            },
        ],
    }
    assert segment_state.render_markdown(chapter) == (
        "# Chapter 1\n\nFirst part.Second part.\n\nUntranslated source."
    )
    assert segment_state.render_markdown(chapter, translated=True) == (
        "# 第一章\n\n第一段。第二段。\n\nUntranslated source."
    )


def test_display_chapter_heading_parses_ranges_and_decimals() -> None:
    assert segment_state.display_chapter_heading({"title": "Ch 7"}) == "第七章"
    assert segment_state.display_chapter_heading({"title": "Ch18-19-20"}) == "第十八至二十章"
    assert segment_state.display_chapter_heading({"title": "Ch 10-10.5"}) == "第十至十点五章"
    assert segment_state.display_chapter_heading({"title": "Ch 9 (Combination)"}) == "第九章"
    assert (
        segment_state.display_chapter_heading({"title": "Love at Second Sight Chapter 3"})
        == "第三章"
    )
    assert (
        segment_state.display_chapter_heading(
            {"title": "Some Work Chapter 2", "covered_chapters": [2]}
        )
        == "第二章"
    )
    assert segment_state.display_chapter_heading({"title": "Prologue"}) is None
    assert (
        segment_state.display_chapter_heading(
            {"title": "Ch 20.5: Interlude: The Morgoth in the Details"}
        )
        is None
    )
    assert segment_state.display_chapter_heading({"title": "插曲：细节中的魔苟斯"}) is None


def test_render_book_translated_uses_deterministic_headings(tmp_path: Path) -> None:
    book = tmp_path / "book"
    chapter = {
        "chapter": 1,
        "title": "Ch1-6",
        "heading_level": 1,
        "segments": [
            {
                "index": 0,
                "kind": "heading",
                "source": "Ch1-6",
                "source_hash": "h0",
                "target": "第1章-6",
                "level": 1,
            },
            {
                "index": 1,
                "kind": "text",
                "source": "Text.",
                "source_hash": "h1",
                "target": "译文。",
            },
        ],
    }
    segment_state.save_chapter(segment_state.chapter_path(book, 1), chapter)
    rendered = segment_state.render_book(book, translated=True)
    assert rendered.startswith("# 第一至六章")
    assert "第1章-6" not in rendered


def test_render_book_keeps_translated_heading_for_custom_titles(tmp_path: Path) -> None:
    book = tmp_path / "book"
    chapter = {
        "chapter": 1,
        "title": "Prologue",
        "heading_level": 1,
        "segments": [
            {
                "index": 0,
                "kind": "heading",
                "source": "Prologue",
                "source_hash": "h0",
                "target": "序章",
                "level": 1,
            },
            {
                "index": 1,
                "kind": "text",
                "source": "Text.",
                "source_hash": "h1",
                "target": "译文。",
            },
        ],
    }
    segment_state.save_chapter(segment_state.chapter_path(book, 1), chapter)
    assert segment_state.render_book(book, translated=True).startswith("# 序章")


def test_scene_separator_is_a_hard_boundary(tmp_path: Path) -> None:
    source = tmp_path / "book.md"
    source.write_text(
        "# Chapter 1: Start\n\nBefore.\n---\nAfter.\n",
        encoding="utf-8",
    )
    chapters = segment_state.read_source(source)
    chapter = chapters[0]
    assert [s["kind"] for s in chapter["segments"]] == [
        "heading",
        "text",
        "separator",
        "text",
    ]
    separator = chapter["segments"][2]
    assert separator["source"] == "---"
    assert separator["target"] == "---"
    assert all("---" not in s["source"] for s in chapter["segments"] if s["kind"] == "text")
    rendered = segment_state.render_markdown(chapter)
    assert "Before.\n\n---\n\nAfter." in rendered
    assert segment_state.verify_round_trip(chapter)


def test_long_paragraph_splits_at_line_boundaries(tmp_path: Path) -> None:
    source = tmp_path / "book.md"
    lines = [f"Dialogue line {number}: " + "word " * 12 + "." for number in range(24)]
    paragraph = "\n".join(lines)
    source.write_text(f"# Chapter 1: Start\n\n{paragraph}\n", encoding="utf-8")
    chapters = segment_state.read_source(source, max_segment_tokens=100)
    parts = [s["source"] for s in chapters[0]["segments"] if s["kind"] == "text"]
    assert len(parts) > 1
    assert "".join(parts) == paragraph
    for part in parts:
        assert part.startswith("Dialogue line")
    for part in parts[:-1]:
        assert part.endswith("\n")


def test_serialized_source_keeps_scene_separator(tmp_path: Path) -> None:
    source = tmp_path / "book.txt"
    source.write_text(
        "=== Book 1: Chapter 5 ===\n\nFirst.\n---\nSecond.\n",
        encoding="utf-8",
    )
    chapters = segment_state.read_source(source)
    kinds = [s["kind"] for s in chapters[0]["segments"]]
    assert kinds == ["heading", "text", "separator", "text"]
    assert chapters[0]["segments"][2]["target"] == "---"


def test_source_offsets_match_normalized_chapter_text(tmp_path: Path) -> None:
    source = tmp_path / "book.md"
    source.write_text(
        "# Chapter 1: Start\n\nFirst paragraph.\n\n---\n\nSecond paragraph.\n",
        encoding="utf-8",
    )
    chapters = segment_state.read_source(source)
    chapter = chapters[0]
    text = segment_state.chapter_text(chapter)
    for segment in chapter["segments"]:
        assert text[segment["source_start"] : segment["source_end"]] == segment["source"]


def test_render_markdown_promotes_single_newline_source_lines_to_paragraphs() -> None:
    chapter = {
        "chapter": 1,
        "title": "Chapter 1",
        "heading_level": 1,
        "segments": [
            {
                "index": 0,
                "kind": "heading",
                "source": "Chapter 1",
                "source_hash": segment_state.source_hash("Chapter 1"),
                "target": "第一章",
                "level": 1,
            },
            {
                "index": 1,
                "kind": "text",
                "source": "First line.\nSecond line.\nThird line.",
                "source_hash": segment_state.source_hash("First line.\nSecond line.\nThird line."),
                "target": "第一行。\n第二行。\n第三行。",
            },
        ],
    }
    assert segment_state.render_markdown(chapter, translated=True) == (
        "# 第一章\n\n第一行。\n\n第二行。\n\n第三行。"
    )


def test_render_markdown_keeps_existing_blank_line_paragraphs() -> None:
    chapter = {
        "chapter": 1,
        "segments": [
            {
                "index": 0,
                "kind": "text",
                "source": "First paragraph.\n\nSecond paragraph.",
                "source_hash": segment_state.source_hash("First paragraph.\n\nSecond paragraph."),
                "target": "第一段。\n\n第二段。",
            },
        ],
    }
    assert segment_state.render_markdown(chapter, translated=True) == ("第一段。\n\n第二段。")


def test_render_markdown_does_not_double_blank_lines_in_target() -> None:
    chapter = {
        "chapter": 1,
        "segments": [
            {
                "index": 0,
                "kind": "text",
                "source": "First line.\nSecond line.",
                "source_hash": segment_state.source_hash("First line.\nSecond line."),
                "target": "第一行。\n\n第二行。",
            },
        ],
    }
    assert segment_state.render_markdown(chapter, translated=True) == ("第一行。\n\n第二行。")


def test_render_preserves_line_boundary_between_continuation_parts() -> None:
    chapter = {
        "chapter": 1,
        "segments": [
            {
                "index": 0,
                "kind": "text",
                "source": "First line.\n",
                "source_hash": segment_state.source_hash("First line.\n"),
                "target": "第一行。",
            },
            {
                "index": 1,
                "kind": "text",
                "source": "Second line.",
                "source_hash": segment_state.source_hash("Second line."),
                "target": "第二行。",
                "cont": True,
            },
        ],
    }
    assert segment_state.render_markdown(chapter, translated=True) == ("第一行。\n\n第二行。")


def test_render_keeps_sentence_boundary_inside_one_paragraph() -> None:
    chapter = {
        "chapter": 1,
        "segments": [
            {
                "index": 0,
                "kind": "text",
                "source": "First sentence. ",
                "source_hash": segment_state.source_hash("First sentence. "),
                "target": "第一句。",
            },
            {
                "index": 1,
                "kind": "text",
                "source": "Second sentence.",
                "source_hash": segment_state.source_hash("Second sentence."),
                "target": "第二句。",
                "cont": True,
            },
        ],
    }
    assert segment_state.render_markdown(chapter, translated=True) == ("第一句。第二句。")


def test_render_does_not_double_newline_at_continuation_boundary() -> None:
    chapter = {
        "chapter": 1,
        "segments": [
            {
                "index": 0,
                "kind": "text",
                "source": "First line.\n",
                "source_hash": segment_state.source_hash("First line.\n"),
                "target": "第一行。\n",
            },
            {
                "index": 1,
                "kind": "text",
                "source": "Second line.",
                "source_hash": segment_state.source_hash("Second line."),
                "target": "第二行。",
                "cont": True,
            },
        ],
    }
    assert segment_state.render_markdown(chapter, translated=True) == ("第一行。\n\n第二行。")


def test_render_repairs_merged_target_paragraphs_from_source() -> None:
    chapter = {
        "chapter": 1,
        "segments": [
            {
                "index": 0,
                "kind": "text",
                "source": "First line.\nSecond line.",
                "source_hash": segment_state.source_hash("First line.\nSecond line."),
                "target": "第一行。第二行。",
            },
        ],
    }
    assert segment_state.render_markdown(chapter, translated=True) == ("第一行。\n\n第二行。")


def test_render_repairs_missing_embedded_separator_from_source() -> None:
    chapter = {
        "chapter": 1,
        "segments": [
            {
                "index": 0,
                "kind": "text",
                "source": "First line.\n---\nSecond line.",
                "source_hash": segment_state.source_hash("First line.\n---\nSecond line."),
                "target": "第一行。第二行。",
            },
        ],
    }
    assert segment_state.render_markdown(chapter, translated=True) == (
        "第一行。\n\n---\n\n第二行。"
    )


def test_render_repairs_single_em_dash_source_separator() -> None:
    chapter = {
        "segments": [
            {
                "index": 0,
                "kind": "text",
                "source": "—",
                "source_hash": segment_state.source_hash("—"),
                "target": "——",
            }
        ]
    }
    assert segment_state.render_markdown(chapter, translated=True) == ("—")


def test_render_replaces_target_only_em_dash_separator_with_source_separator() -> None:
    chapter = {
        "segments": [
            {
                "index": 0,
                "kind": "text",
                "source": "First.\n---\nSecond.",
                "source_hash": segment_state.source_hash("First.\n---\nSecond."),
                "target": "第一。\n——\n第二。",
            }
        ]
    }
    assert segment_state.render_markdown(chapter, translated=True) == ("第一。\n\n---\n\n第二。")


def test_render_recognizes_four_hyphen_source_separator() -> None:
    chapter = {
        "segments": [
            {
                "index": 0,
                "kind": "text",
                "source": "First.\n----\nSecond.",
                "source_hash": segment_state.source_hash("First.\n----\nSecond."),
                "target": "第一。\n第二。",
            }
        ]
    }
    assert segment_state.render_markdown(chapter, translated=True) == ("第一。\n\n----\n\n第二。")


def test_render_repairs_blank_line_source_to_blank_line_output() -> None:
    chapter = {
        "segments": [
            {
                "index": 0,
                "kind": "text",
                "source": "First paragraph.\n\nSecond paragraph.",
                "source_hash": segment_state.source_hash("First paragraph.\n\nSecond paragraph."),
                "target": "第一段。第二段。",
            }
        ]
    }
    assert segment_state.render_markdown(chapter, translated=True) == ("第一段。\n\n第二段。")


def test_render_merges_wrapped_source_line_into_one_paragraph() -> None:
    chapter = {
        "segments": [
            {
                "index": 0,
                "kind": "text",
                "source": "He missed his wife. Merlin, he missed her.\nAnd the worst part was that the younger version of her was becoming increasingly\ndifficult to distinguish.",
                "source_hash": segment_state.source_hash(
                    "He missed his wife. Merlin, he missed her.\nAnd the worst part was that the younger version of her was becoming increasingly\ndifficult to distinguish."
                ),
                "target": "他想念他的妻子。梅林啊，他想念她。\n而最糟的是，年轻版的她正变得越来越难分辨。",
            }
        ]
    }
    assert segment_state.render_markdown(chapter, translated=True) == (
        "他想念他的妻子。梅林啊，他想念她。\n\n而最糟的是，年轻版的她正变得越来越难分辨。"
    )


def test_render_merges_target_split_of_one_source_paragraph() -> None:
    chapter = {
        "segments": [
            {
                "index": 0,
                "kind": "text",
                "source": "First paragraph. Second sentence.\nSecond paragraph has three sentences. Another. And another.",
                "source_hash": segment_state.source_hash(
                    "First paragraph. Second sentence.\nSecond paragraph has three sentences. Another. And another."
                ),
                "target": "第一段。\n第二句。\n第二段有三句。又一句。还有一句。",
            }
        ]
    }
    assert segment_state.render_markdown(chapter, translated=True) == (
        "第一段。第二句。\n\n第二段有三句。又一句。还有一句。"
    )


def test_render_preserves_boundaries_when_paragraph_counts_match() -> None:
    chapter = {
        "segments": [
            {
                "index": 0,
                "kind": "text",
                "source": "First sentence. Second sentence. Third sentence. Fourth sentence.\nFifth sentence. Sixth sentence.",
                "source_hash": segment_state.source_hash(
                    "First sentence. Second sentence. Third sentence. Fourth sentence.\nFifth sentence. Sixth sentence."
                ),
                "target": "第一句。第二句。第三句。\n第四句。",
            }
        ]
    }
    assert segment_state.render_markdown(chapter, translated=True) == (
        "第一句。第二句。第三句。\n\n第四句。"
    )
    assert segment_state.paragraph_structure_issues(chapter) == []


def test_render_prefers_exact_sentence_total_merge_over_wrong_1to1() -> None:
    source = "A. B. C.\nD."
    target = "甲。乙。\n丙。\n丁。"
    chapter = {
        "segments": [
            {
                "index": 0,
                "kind": "text",
                "source": source,
                "source_hash": segment_state.source_hash(source),
                "target": target,
            }
        ]
    }
    assert segment_state.render_markdown(chapter, translated=True) == ("甲。乙。丙。\n\n丁。")
