"""Generic v2 book delivery tests."""

from __future__ import annotations

import json
from pathlib import Path

import book_delivery
import book_state
import pytest
import segment_state
import verify_book


def _segment(index: int, source: str, target: str | None, *, kind: str = "text") -> dict:
    return {
        "index": index,
        "kind": kind,
        "source": source,
        "source_hash": segment_state.source_hash(source),
        "target": target,
    }


def _write_book(tmp_path: Path) -> Path:
    book = tmp_path / "book"
    meta = {"title": "Book One", "author": "Test Author"}
    (book / "meta.json").parent.mkdir(parents=True, exist_ok=True)
    (book / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    chapters = [
        {
            "chapter": 1,
            "title": "Chapter One",
            "heading_level": 1,
            "segments": [
                _segment(0, "Chapter One", "第一章", kind="heading"),
                _segment(1, "Draconia waited.", "德拉科妮娅等待着。"),
            ],
        },
        {
            "chapter": 2,
            "title": "Chapter Two",
            "heading_level": 1,
            "segments": [
                _segment(0, "Chapter Two", "第二章", kind="heading"),
                _segment(1, "Harry looked up.", "哈利抬起头。"),
            ],
        },
    ]
    for chapter in chapters:
        segment_state.save_chapter(
            segment_state.chapter_path(book, int(chapter["chapter"])), chapter
        )
    return book


def test_write_delivery_writes_translated_markdown_and_template_html(tmp_path: Path) -> None:
    book = _write_book(tmp_path)

    result = book_delivery.write_delivery(book)

    assert result.title == "Book One"
    assert result.markdown == book / "translation" / "Book One.md"
    assert result.html == book / "translation" / "Book One.html"
    assert result.markdown.is_file()
    assert result.html.is_file()

    markdown = result.markdown.read_text(encoding="utf-8")
    assert markdown.startswith("# 第一章")
    assert "德拉科妮娅等待着。" in markdown
    assert "哈利抬起头。" in markdown
    assert "Draconia waited." not in markdown

    html = result.html.read_text(encoding="utf-8")
    assert "FangSong" in html
    assert "toc-toggle" in html
    assert "目录" in html
    assert "德拉科妮娅等待着。" in html
    assert "哈利抬起头。" in html
    assert 'content="Test Author"' in html


def test_write_delivery_accepts_title_and_author_overrides(tmp_path: Path) -> None:
    book = _write_book(tmp_path)

    result = book_delivery.write_delivery(book, title="Override/Title", author="Other")

    assert result.markdown == book / "translation" / "Override-Title.md"
    assert result.html == book / "translation" / "Override-Title.html"
    meta = json.loads((book / "meta.json").read_text(encoding="utf-8"))
    assert meta["title"] == "Override/Title"
    assert meta["author"] == "Other"


def test_safe_title_removes_path_separators() -> None:
    assert book_delivery.safe_title("A/B\\C") == "A-B-C"
    assert book_delivery.safe_title("   ") == "book"


def _write_book_with_sized_chapters(tmp_path: Path, sizes: list[int]) -> Path:
    book = tmp_path / "book"
    meta = {"title": "Book One", "author": "Test Author"}
    (book / "meta.json").parent.mkdir(parents=True, exist_ok=True)
    (book / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    for number, size in enumerate(sizes, start=1):
        chapter = {
            "chapter": number,
            "title": f"Chapter {number}",
            "heading_level": 1,
            "segments": [
                _segment(0, f"Chapter {number}", f"第{number}章", kind="heading"),
                _segment(1, f"Source {number}", "字" * size),
            ],
        }
        segment_state.save_chapter(segment_state.chapter_path(book, number), chapter)
    return book


def test_write_delivery_splits_markdown_at_chapter_boundaries(tmp_path: Path) -> None:
    book = _write_book_with_sized_chapters(tmp_path, [40, 40, 40, 40])
    result = book_delivery.write_delivery(book, split_chars=100)
    assert result.markdown.is_file()
    assert result.html.is_file()
    assert len(result.markdown_parts) >= 2
    for index, path in enumerate(result.markdown_parts, start=1):
        assert path == book / "translation" / f"Book One - Part {index}.md"
        assert path.is_file()
        assert len(path.read_text(encoding="utf-8")) <= 100
    assert "字" * 40 in result.markdown.read_text(encoding="utf-8")


def test_write_delivery_keeps_single_markdown_when_under_limit(tmp_path: Path) -> None:
    book = _write_book_with_sized_chapters(tmp_path, [10, 10])
    result = book_delivery.write_delivery(book, split_chars=1000)
    assert result.markdown_parts == []


def test_write_delivery_per_chapter_mode_writes_one_chapter_file_per_chapter(
    tmp_path: Path,
) -> None:
    book = _write_book_with_sized_chapters(tmp_path, [40, 40, 40, 40])
    result = book_delivery.write_delivery(book, split_chars=100, split_mode="per-chapter")
    assert len(result.markdown_parts) == 4
    for index, path in enumerate(result.markdown_parts, start=1):
        assert path == book / "translation" / f"Book One - Ch {index:02d}.md"
        assert path.is_file()
        assert path.with_suffix(".html").is_file()
        text = path.read_text(encoding="utf-8")
        assert text.count("# 第") == 1
        assert text.count("章") == 1
        assert len(text) <= 100
    assert not (book / "translation" / "Book One - Part 1.md").exists()


def test_write_delivery_reads_per_chapter_mode_from_meta(tmp_path: Path) -> None:
    book = _write_book_with_sized_chapters(tmp_path, [40, 40, 40, 40])
    meta_path = book / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["split_mode"] = "per-chapter"
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    result = book_delivery.write_delivery(book, split_chars=100)
    assert len(result.markdown_parts) == 4
    assert [path.name for path in result.markdown_parts] == [
        f"Book One - Ch {index:02d}.md" for index in range(1, 5)
    ]


def test_split_markdown_per_chapter_splits_an_oversized_chapter() -> None:
    paragraphs = ["字" * 10 for _ in range(5)]
    markdown = "# 第一章\n\n" + "\n\n".join(paragraphs) + "\n"
    parts = book_delivery.split_markdown_per_chapter(markdown, 20)
    assert len(parts) > 1
    assert parts[0].startswith("# 第一章")
    assert all(len(part) <= 20 for part in parts)


def test_split_markdown_fills_each_part_in_chapter_order() -> None:
    markdown = "\n\n".join(f"# 第{i}章\n\n{'字' * 10}" for i in range(1, 5)) + "\n"
    parts = book_delivery.split_markdown(markdown, 40)
    assert len(parts) == 2
    assert [len(part) for part in parts] == [37, 37]


def test_split_markdown_greedily_packs_chapters_instead_of_balancing() -> None:
    # Total is 141 chars and the limit is 100: balancing would split 47/94,
    # greedy packing fills the first Part with chapters 1-2 (96 chars).
    markdown = "\n\n".join(f"# 第{i}章\n\n{'字' * 40}" for i in range(1, 4)) + "\n"
    parts = book_delivery.split_markdown(markdown, 100)
    assert len(parts) == 2
    assert "# 第1章" in parts[0] and "# 第2章" in parts[0]
    assert "# 第3章" not in parts[0]
    assert "# 第3章" in parts[1]


def test_split_mode_accepts_legacy_balanced_alias() -> None:
    assert book_delivery._resolve_split_mode("balanced") == "greedy"
    assert book_delivery._resolve_split_mode(None) == "greedy"


def test_split_markdown_splits_a_single_oversized_chapter_at_paragraphs() -> None:
    paragraphs = ["字" * 10 for _ in range(5)]
    markdown = "# 第一章\n\n" + "\n\n".join(paragraphs) + "\n"
    parts = book_delivery.split_markdown(markdown, 20)
    assert len(parts) > 1
    assert parts[0].startswith("# 第一章")
    assert all(len(part) <= 20 for part in parts)


def test_write_delivery_rejects_forbidden_names(tmp_path: Path) -> None:
    book = _write_book(tmp_path)
    path = segment_state.chapter_path(book, 1)
    chapter = segment_state.load_chapter(path)
    chapter["segments"][1]["target"] = "德拉科等待着。"
    segment_state.save_chapter(path, chapter)
    with pytest.raises(verify_book.DeliveryVerificationError):
        book_delivery.write_delivery(book)


def test_write_delivery_can_skip_verification(tmp_path: Path) -> None:
    book = _write_book(tmp_path)
    path = segment_state.chapter_path(book, 1)
    chapter = segment_state.load_chapter(path)
    chapter["segments"][1]["target"] = "德拉科等待着。"
    segment_state.save_chapter(path, chapter)
    result = book_delivery.write_delivery(book, verify=False)
    assert result.markdown.is_file()


def _write_series_book(tmp_path: Path) -> tuple[Path, Path, Path]:
    root = tmp_path / "workspace" / "series"
    book_state.create_series(
        root,
        series_id="delivery-test",
        title="Delivery Test",
        author="Tester",
        books=[
            {"number": 1, "title": "Book 1"},
            {"number": 2, "title": "Book 2"},
        ],
    )
    first = book_state.resolve_book(root, 1)
    second = book_state.resolve_book(root, 2)
    meta = {"title": "Book One", "author": "Test Author", "book_number": 1}
    (first / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    chapter = {
        "chapter": 1,
        "title": "Chapter One",
        "heading_level": 1,
        "segments": [
            _segment(0, "Chapter One", "第一章", kind="heading"),
            _segment(1, "Local term waited.", "本地词等待着。"),
        ],
    }
    segment_state.save_chapter(segment_state.chapter_path(first, 1), chapter)
    return root, first, second


def _term(term_id: str, target: str) -> dict:
    return {
        "id": term_id,
        "source": term_id,
        "target": target,
        "aliases": [],
        "category": "term",
        "gender": "unknown",
        "confidence": "high",
        "frequency": 0,
        "evidence_refs": [],
        "notes": "",
    }


def _glossary(*terms: dict) -> dict:
    return {
        "version": 2,
        "high_frequency_top_n": 20,
        "applied_meta_hashes": {},
        "terms": list(terms),
    }


def test_write_delivery_merges_book_terms_back_and_syncs_series(tmp_path: Path) -> None:
    root, first, second = _write_series_book(tmp_path)
    (root / "glossary.json").write_text(
        json.dumps(_glossary(_term("Existing", "已有")), ensure_ascii=False),
        encoding="utf-8",
    )
    (first / "work_temp" / "glossary.json").write_text(
        json.dumps(
            _glossary(_term("Existing", "已有"), _term("Local Term", "本地词")),
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = book_delivery.write_delivery(first)

    assert result.glossary_merge is not None
    assert result.glossary_merge["merge"]["added"] == 1
    series = json.loads((root / "glossary.json").read_text(encoding="utf-8"))
    assert "Local Term" in {term["id"] for term in series["terms"]}
    synced = json.loads((second / "work_temp" / "glossary.json").read_text(encoding="utf-8"))
    assert "Local Term" in {term["id"] for term in synced["terms"]}


def test_write_delivery_rejects_glossary_conflicts_by_default(tmp_path: Path) -> None:
    root, first, _ = _write_series_book(tmp_path)
    (root / "glossary.json").write_text(
        json.dumps(_glossary(_term("Conflict", "系列译")), ensure_ascii=False),
        encoding="utf-8",
    )
    (first / "work_temp" / "glossary.json").write_text(
        json.dumps(_glossary(_term("Conflict", "书译")), ensure_ascii=False),
        encoding="utf-8",
    )

    with pytest.raises(book_delivery.GlossaryConflictError) as caught:
        book_delivery.write_delivery(first)

    assert caught.value.merge["merge"]["conflicts"] == [
        {"id": "Conflict", "master": "系列译", "book": "书译"}
    ]
    assert not (first / "translation" / "Book One.md").exists()


def test_write_delivery_can_allow_glossary_conflicts(tmp_path: Path) -> None:
    root, first, _ = _write_series_book(tmp_path)
    (root / "glossary.json").write_text(
        json.dumps(_glossary(_term("Conflict", "系列译")), ensure_ascii=False),
        encoding="utf-8",
    )
    (first / "work_temp" / "glossary.json").write_text(
        json.dumps(_glossary(_term("Conflict", "书译")), ensure_ascii=False),
        encoding="utf-8",
    )

    result = book_delivery.write_delivery(first, strict_glossary=False)

    assert result.markdown.is_file()
    assert result.glossary_merge["merge"]["conflicts"]


def test_write_delivery_blocks_series_books_with_uncovered_names(tmp_path: Path) -> None:
    root = tmp_path / "workspace" / "series"
    book_state.create_series(
        root,
        series_id="coverage-test",
        title="Coverage Test",
        author="Tester",
        books=[{"number": 1, "title": "Book 1"}],
    )
    book = book_state.resolve_book(root, 1)
    meta = {"title": "Book One", "author": "Test Author", "book_number": 1}
    (book / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    chapter = {
        "chapter": 1,
        "title": "Chapter One",
        "heading_level": 1,
        "segments": [
            _segment(0, "Chapter One", "第一章", kind="heading"),
            _segment(1, "Alyza waited.", "阿莉莎等待着。"),
            _segment(2, "Alyza smiled.", "阿莉莎笑了。"),
            _segment(3, "Alyza left.", "阿莉莎离开了。"),
        ],
    }
    segment_state.save_chapter(segment_state.chapter_path(book, 1), chapter)
    with pytest.raises(verify_book.DeliveryVerificationError) as exc:
        book_delivery.write_delivery(book)
    assert any(item["kind"] == "glossary_coverage" for item in exc.value.report["errors"])


def test_write_delivery_does_not_apply_series_coverage_gate_to_legacy_work(tmp_path: Path) -> None:
    book = tmp_path / "book"
    meta = {"title": "Book One", "author": "Test Author"}
    (book / "meta.json").parent.mkdir(parents=True, exist_ok=True)
    (book / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    chapter = {
        "chapter": 1,
        "title": "Chapter One",
        "heading_level": 1,
        "segments": [
            _segment(0, "Chapter One", "第一章", kind="heading"),
            _segment(1, "Alyza waited.", "阿莉莎等待着。"),
            _segment(2, "Alyza smiled.", "阿莉莎笑了。"),
            _segment(3, "Alyza left.", "阿莉莎离开了。"),
        ],
    }
    segment_state.save_chapter(segment_state.chapter_path(book, 1), chapter)
    result = book_delivery.write_delivery(book)
    assert result.markdown.is_file()


def test_write_chapter_delivery_writes_only_selected_chapters(tmp_path: Path) -> None:
    book = _write_book(tmp_path)
    path = segment_state.chapter_path(book, 2)
    chapter = segment_state.load_chapter(path)
    chapter["segments"][1]["target"] = ""
    segment_state.save_chapter(path, chapter)

    result = book_delivery.write_chapter_delivery(book, chapters=[1])

    assert result.title == "Book One"
    assert [item.chapter for item in result.chapters] == [1]
    markdown = book / "translation" / "Book One - Ch 01.md"
    html = book / "translation" / "Book One - Ch 01.html"
    assert result.chapters[0].markdown == markdown
    assert result.chapters[0].html == html
    assert markdown.is_file()
    assert html.is_file()
    text = markdown.read_text(encoding="utf-8")
    assert "德拉科妮娅等待着。" in text
    assert "哈利抬起头。" not in text
    assert not (book / "translation" / "Book One.md").exists()
    assert not (book / "translation" / "Book One.html").exists()


def test_write_chapter_delivery_rejects_unknown_chapters(tmp_path: Path) -> None:
    book = _write_book(tmp_path)
    with pytest.raises(ValueError):
        book_delivery.write_chapter_delivery(book, chapters=[9])


def test_book_delivery_main_rejects_an_empty_chapter_selection(tmp_path: Path) -> None:
    book = _write_book(tmp_path)
    with pytest.raises(SystemExit):
        book_delivery.main([str(book), "--chapters", ""])


def _write_partial_book(tmp_path: Path) -> Path:
    book = tmp_path / "book"
    meta = {"title": "Book One", "author": "Test Author"}
    (book / "meta.json").parent.mkdir(parents=True, exist_ok=True)
    (book / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    chapters = [
        {
            "chapter": 1,
            "title": "Chapter One",
            "heading_level": 1,
            "segments": [
                _segment(0, "Chapter One", "第一章", kind="heading"),
                _segment(1, "Source one.", "字" * 30),
            ],
        },
        {
            "chapter": 2,
            "title": "Chapter Two",
            "heading_level": 1,
            "segments": [
                _segment(0, "Chapter Two", "第二章", kind="heading"),
                _segment(1, "Source two.", "字" * 30),
            ],
        },
        {
            "chapter": 3,
            "title": "Chapter Three",
            "heading_level": 1,
            "segments": [
                _segment(0, "Chapter Three", "第三章", kind="heading"),
                _segment(1, "Source three.", None),
            ],
        },
    ]
    for chapter in chapters:
        segment_state.save_chapter(
            segment_state.chapter_path(book, int(chapter["chapter"])), chapter
        )
    return book


def test_write_part_delivery_only_renders_fully_translated_chapters(tmp_path: Path) -> None:
    book = _write_partial_book(tmp_path)

    result = book_delivery.write_part_delivery(book, split_chars=40)

    assert not (book / "translation" / "Book One.md").exists()
    assert not (book / "translation" / "Book One.html").exists()
    assert len(result.parts) == 2
    first = result.parts[0].markdown.read_text(encoding="utf-8")
    second = result.parts[1].markdown.read_text(encoding="utf-8")
    assert "# 第一章" in first
    assert "# 第二章" in second
    assert "Source three." not in first + second
    for item in result.parts:
        assert item.markdown.is_file()
        assert item.html.is_file()
        assert item.html.read_text(encoding="utf-8").count("<html") == 1


def test_write_part_delivery_writes_one_part_under_limit(tmp_path: Path) -> None:
    book = _write_partial_book(tmp_path)

    result = book_delivery.write_part_delivery(book, split_chars=80000)

    assert len(result.parts) == 1
    text = result.parts[0].markdown.read_text(encoding="utf-8")
    assert "# 第一章" in text
    assert "# 第二章" in text
    assert "Source three." not in text


def test_write_part_delivery_keeps_parts_before_the_anchor(tmp_path: Path) -> None:
    book = _write_partial_book(tmp_path)
    meta_path = book / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["part_anchor"] = {"index": 2, "chapter": 2}
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    delivered = book / "translation" / "Book One - Part 1.md"
    delivered.parent.mkdir(parents=True, exist_ok=True)
    delivered.write_text("# 第一章\n\n已交付的旧 Part 1\n", encoding="utf-8")

    result = book_delivery.write_part_delivery(book, split_chars=40)

    assert delivered.read_text(encoding="utf-8") == "# 第一章\n\n已交付的旧 Part 1\n"
    assert [item.part for item in result.parts] == [2]
    text = result.parts[0].markdown.read_text(encoding="utf-8")
    assert "# 第二章" in text
    assert "# 第一章" not in text
