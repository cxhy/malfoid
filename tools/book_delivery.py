#!/usr/bin/env python3
"""Generic v2 book delivery.

Render translated segment state to ``translation/<title>.md`` and then build the
reader-facing HTML through ``build_html.build_from`` and the bundled web template.
The delivery layer never edits segment state; it only reads it and writes files.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import atomic_io
import book_lock
import book_state
import build_html
import segment_state
import verify_book


class GlossaryConflictError(RuntimeError):
    """Raised when book-local terms conflict with the series or global glossary."""

    def __init__(self, merge: dict[str, Any]) -> None:
        self.merge = merge
        super().__init__("glossary merge conflicts")


@dataclass(frozen=True)
class DeliveryResult:
    """Paths written by one book delivery run."""

    title: str
    markdown: Path
    html: Path
    markdown_parts: list[Path]
    glossary_merge: dict[str, Any] | None = None
    verification: dict[str, Any] | None = None


@dataclass(frozen=True)
class ChapterDelivery:
    """Markdown and HTML paths for one chapter-level delivery."""

    chapter: int | float
    markdown: Path
    html: Path


@dataclass(frozen=True)
class ChapterDeliveryResult:
    """Paths written by one chapter-level delivery run."""

    title: str
    chapters: list[ChapterDelivery]
    glossary_merge: dict[str, Any] | None = None
    verification: dict[str, Any] | None = None


@dataclass(frozen=True)
class PartDelivery:
    """Markdown and HTML paths for one incremental Part."""

    part: int
    markdown: Path
    html: Path


@dataclass(frozen=True)
class PartDeliveryResult:
    """Paths written by one incremental Part delivery run."""

    title: str
    parts: list[PartDelivery]
    glossary_merge: dict[str, Any] | None = None
    verification: dict[str, Any] | None = None


def _read_meta(book_dir: Path) -> dict[str, Any]:
    path = Path(book_dir) / "meta.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _book_number(book_dir: Path) -> int | None:
    meta = _read_meta(book_dir)
    number = meta.get("book_number")
    if isinstance(number, int):
        return number
    name = Path(book_dir).name
    if name.startswith("book-") and name[5:].isdigit():
        return int(name[5:])
    return None


def _sync_series_glossary(root: Path) -> int:
    series = book_state.load_series(root)
    synced = 0
    for entry in series.get("books") or []:
        number = entry.get("number")
        if not isinstance(number, int):
            continue
        try:
            book = book_state.resolve_book(root, number)
        except FileNotFoundError:
            continue
        book_state.sync_glossary(book)
        synced += 1
    return synced


def _merge_glossary(book_dir: Path) -> dict[str, Any] | None:
    """Merge book-local terms into the series master, then sync all books.

    Returns ``None`` for legacy flat works. The global table is never edited.
    """
    book = Path(book_dir)
    root = book.parent.parent
    if not book_state.is_series_root(root):
        return None
    number = _book_number(book)
    if number is None:
        return {"error": "cannot determine book number"}
    try:
        merge = book_state.merge_glossary_back(root, number)
    except FileNotFoundError as exc:
        return {"error": str(exc)}
    synced = _sync_series_glossary(root)
    return {"merge": merge, "synced_books": synced}


def _run_locked(book_dir: Path, command: str, action, wait):
    """Serialize delivery against writers of this book and its series."""
    book = Path(book_dir)
    root = book.parent.parent
    if book_state.is_series_root(root):
        series = book_state.load_series(root)
        books: list[Path] = []
        for entry in series.get("books") or []:
            number = entry.get("number")
            if not isinstance(number, int):
                continue
            try:
                books.append(book_state.resolve_book(root, number))
            except FileNotFoundError:
                continue
        return book_lock.run_series_books(root, books, command, action, wait=wait)
    return book_lock.run_book(book, command, action, wait=wait)


def _ensure_meta(book_dir: Path, title: str, author: str) -> None:
    meta = _read_meta(book_dir)
    meta["title"] = title
    meta["author"] = author
    atomic_io.write_json(Path(book_dir) / "meta.json", meta)


def safe_title(title: str) -> str:
    """Make a title usable as a delivery filename on common platforms."""
    cleaned = re.sub(r"[/\\:*?\"<>|]+", "-", title).strip().strip(".")
    return cleaned or "book"


def delivery_paths(book_dir: Path, title: str) -> tuple[Path, Path]:
    """Return the Markdown and HTML delivery paths for a title."""
    output_dir = Path(book_dir) / "translation"
    name = safe_title(title)
    return output_dir / f"{name}.md", output_dir / f"{name}.html"


def chapter_delivery_paths(
    book_dir: Path, title: str, chapter: int | float, part: int = 0
) -> tuple[Path, Path]:
    """Return the Markdown and HTML delivery paths for one chapter.

    ``part`` is the zero-based continuation index used when a single chapter
    exceeds the part limit and must be split inside the chapter.
    """
    output_dir = Path(book_dir) / "translation"
    name = safe_title(title)
    label = segment_state.chapter_slug(chapter)
    suffix = "" if part == 0 else f" - Part {part + 1}"
    return (
        output_dir / f"{name} - Ch {label}{suffix}.md",
        output_dir / f"{name} - Ch {label}{suffix}.html",
    )


def _chapter_numbers(book_dir: Path, chapters: list[int | float]) -> list[int | float]:
    """Validate selected chapter numbers and return them in numeric order."""
    if not chapters:
        raise ValueError("at least one chapter is required")
    available = {
        segment_state.chapter_number(path.stem.split("-")[-1])
        for path in (Path(book_dir) / "source" / segment_state.CHAPTERS_DIR).glob("ch-*.json")
    }
    wanted = sorted({segment_state.chapter_number(value) for value in chapters})
    missing = [value for value in wanted if value not in available]
    if missing:
        raise ValueError(f"chapter state not found: {missing}")
    return wanted


def render_markdown(book_dir: Path) -> str:
    """Render translated segment state to Markdown."""
    return segment_state.render_book(Path(book_dir), translated=True)


def _chapter_blocks(markdown: str) -> list[str]:
    blocks = [block for block in re.split(r"(?m)^(?=# )", markdown) if block.strip()]
    return blocks or [markdown]


def _split_oversized_chapter(block: str, limit: int) -> list[str]:
    """Split one chapter that alone exceeds ``limit`` at paragraph boundaries.

    Splitting inside a chapter is allowed only when the chapter itself is larger
    than the limit; every other chapter stays intact.
    """
    if len(block) <= limit:
        return [block]
    paragraphs = [paragraph for paragraph in re.split(r"\n\s*\n", block) if paragraph.strip()]
    if any(len(paragraph) > limit for paragraph in paragraphs):
        raise ValueError("a paragraph exceeds the Markdown part limit")
    chunks: list[str] = []
    current = ""
    for paragraph in paragraphs:
        addition = len(paragraph) + (2 if current else 0)
        if current and len(current) + addition > limit:
            chunks.append(current)
            current = paragraph
        else:
            current = f"{current}\n\n{paragraph}" if current else paragraph
    if current:
        chunks.append(current)
    return chunks


def _expand_oversized_chapters(blocks: list[str], limit: int) -> list[str]:
    expanded: list[str] = []
    for block in blocks:
        expanded.extend(_split_oversized_chapter(block, limit))
    return expanded


def _assign_chapter_blocks(
    texts: list[str], numbers: list[int | float]
) -> list[tuple[int | float, int, str]]:
    """Map per-chapter blocks to chapter numbers and continuation indexes."""
    assigned: list[tuple[int | float, int, str]] = []
    chapter_index = 0
    continuation = 0
    for text in texts:
        if text.lstrip().startswith("# "):
            if chapter_index >= len(numbers):
                raise ValueError("per-chapter split count does not match chapter state")
            number = numbers[chapter_index]
            chapter_index += 1
            continuation = 0
        else:
            if chapter_index == 0:
                raise ValueError("per-chapter split has no chapter heading")
            number = numbers[chapter_index - 1]
            continuation += 1
        assigned.append((number, continuation, text))
    if chapter_index != len(numbers):
        raise ValueError("per-chapter split count does not match chapter state")
    return assigned


def _greedy_partition(sizes: list[int], limit: int) -> list[tuple[int, int]]:
    """Pack consecutive chapters into each Part until the limit is reached.

    Parts are filled in chapter order: a Part keeps taking the next chapter
    until adding it would exceed ``limit``, then a new Part starts. Boundaries
    depend only on the chapters before them, so adding later chapters never
    moves an earlier Part's boundary and every Part keeps its stable maximum
    size.
    """
    if any(size > limit for size in sizes):
        raise ValueError("a chapter block exceeds the Markdown part limit")
    if sum(sizes) <= limit:
        return []
    ranges: list[tuple[int, int]] = []
    start = 0
    current = 0
    for index, size in enumerate(sizes):
        # Blocks are joined with a blank line, so count that separator too.
        addition = size + (2 if index > start else 0)
        if current and current + addition > limit:
            ranges.append((start, index))
            start = index
            current = size
        else:
            current += addition
    ranges.append((start, len(sizes)))
    return ranges


def split_markdown(markdown: str, limit: int) -> list[str]:
    """Split Markdown at chapter boundaries, filling each Part up to ``limit``."""
    if limit <= 0:
        raise ValueError("Markdown part limit must be positive")
    blocks = _expand_oversized_chapters(_chapter_blocks(markdown), limit)
    sizes = [len(block) for block in blocks]
    ranges = _greedy_partition(sizes, limit)
    return [
        "\n\n".join(block.strip("\n") for block in blocks[start:end]).rstrip() + "\n"
        for start, end in ranges
    ]


def split_markdown_per_chapter(markdown: str, limit: int) -> list[str]:
    """Write one Part per chapter block, keeping each chapter intact.

    This is a book-specific delivery mode: when the Markdown exceeds ``limit``,
    every chapter becomes its own Part instead of packing several chapters into
    each Part. A chapter that alone exceeds the limit is split inside at
    paragraph boundaries, which is the only case where a chapter is split.
    """
    if limit <= 0:
        raise ValueError("Markdown part limit must be positive")
    blocks = _expand_oversized_chapters(_chapter_blocks(markdown), limit)
    sizes = [len(block) for block in blocks]
    if sum(sizes) <= limit:
        return []
    return [block.strip("\n").rstrip() + "\n" for block in blocks]


def part_paths(book_dir: Path, title: str, count: int) -> list[Path]:
    """Return the Markdown part paths for a title."""
    output_dir = Path(book_dir) / "translation"
    name = safe_title(title)
    return [output_dir / f"{name} - Part {index}.md" for index in range(1, count + 1)]


def _chapter_numbers_for_split(book_dir: Path) -> list[int | float]:
    """Return chapter numbers in rendered order for per-chapter split files."""
    chapters_dir = Path(book_dir) / "source" / segment_state.CHAPTERS_DIR
    numbers: list[int | float] = []
    for path in sorted(chapters_dir.glob("ch-*.json"), key=lambda item: item.name):
        match = re.search(r"(\d+(?:\.\d+)?)$", path.stem)
        if match:
            numbers.append(segment_state.chapter_number(match.group(1)))
    return numbers


SPLIT_MODES = ("greedy", "per-chapter")
SPLIT_MODE_ALIASES = {"balanced": "greedy"}


def _resolve_split_mode(mode: str | None) -> str:
    if mode is None:
        return "greedy"
    return SPLIT_MODE_ALIASES.get(mode, mode)


def _meta_split_mode(book_dir: Path) -> str:
    """Read a per-book split mode from ``meta.json``; default to greedy packing."""
    mode = _read_meta(book_dir).get("split_mode")
    return _resolve_split_mode(mode if isinstance(mode, str) else None)


def _part_anchor(book_dir: Path) -> tuple[int, float] | None:
    """Read a fixed Part anchor from ``meta.json``, if one is recorded.

    ``part_anchor`` marks the first Part that the incremental delivery is
    allowed to rewrite: ``index`` is its Part number and ``chapter`` is the
    first chapter it may include. Parts below ``index`` are already delivered
    and stay untouched, so their chapter sets never move.
    """
    anchor = _read_meta(book_dir).get("part_anchor")
    if not isinstance(anchor, dict):
        return None
    index = anchor.get("index")
    chapter = anchor.get("chapter")
    if isinstance(index, int) and index > 0 and isinstance(chapter, (int, float)):
        return index, float(chapter)
    return None


def _stale_part_files(output_dir: Path, name: str, keep_before: int) -> list[Path]:
    """Return Part files at or above ``keep_before``; earlier Parts are kept."""
    stale: list[Path] = []
    for pattern in (f"{name} - Part *.md", f"{name} - Part *.html"):
        for path in output_dir.glob(pattern):
            try:
                index = int(path.stem.rsplit("Part ", 1)[1])
            except (IndexError, ValueError):
                continue
            if index >= keep_before:
                stale.append(path)
    return stale


def write_chapter_delivery(
    book_dir: Path,
    *,
    chapters: list[int | float],
    title: str | None = None,
    author: str | None = None,
    verify: bool = True,
    merge_glossary: bool = True,
    strict_glossary: bool = True,
    strict_coverage: bool | None = None,
    min_coverage_count: int = 3,
    strict_translation_coverage: bool = False,
) -> ChapterDeliveryResult:
    """Render selected chapters as separate Markdown and HTML files.

    Each selected chapter becomes ``<title> - Ch NN.md`` plus a matching HTML
    file. The full-book Markdown and HTML are not written, so a partially
    translated book never looks like a finished book. Verification and glossary
    checks cover only the selected chapters.
    """
    book = Path(book_dir)
    numbers = _chapter_numbers(book, chapters)
    glossary_merge = None
    if merge_glossary:
        glossary_merge = _merge_glossary(book)
        conflicts = (glossary_merge or {}).get("merge", {}).get("conflicts") or []
        if conflicts and strict_glossary:
            raise GlossaryConflictError(glossary_merge)
    verification = None
    if verify:
        if strict_coverage is None:
            strict_coverage = book_state.is_series_root(book.parent.parent)
        report = verify_book.verify_book(
            book,
            chapters=numbers,
            strict_coverage=strict_coverage,
            min_coverage_count=min_coverage_count,
            strict_translation_coverage=strict_translation_coverage,
        )
        verification = report
        if not report["ok"]:
            raise verify_book.DeliveryVerificationError(report)
    meta = _read_meta(book)
    resolved_title = title or str(meta.get("title") or book.name)
    resolved_author = author if author is not None else str(meta.get("author") or "")
    _ensure_meta(book, resolved_title, resolved_author)

    deliveries: list[ChapterDelivery] = []
    for number in numbers:
        markdown_path, html_path = chapter_delivery_paths(book, resolved_title, number)
        markdown_path.parent.mkdir(parents=True, exist_ok=True)
        markdown = segment_state.render_book(book, translated=True, chapters=[number])
        markdown_path.write_text(markdown, encoding="utf-8")
        chapter_title = f"{resolved_title} - Ch {segment_state.chapter_slug(number)}"
        build_html.build_from(book, markdown_path, html_path, chapter_title)
        deliveries.append(ChapterDelivery(chapter=number, markdown=markdown_path, html=html_path))
    return ChapterDeliveryResult(
        title=resolved_title,
        chapters=deliveries,
        glossary_merge=glossary_merge,
        verification=verification,
    )


def write_delivery(
    book_dir: Path,
    *,
    title: str | None = None,
    author: str | None = None,
    split_chars: int | None = 90000,
    split_mode: str | None = None,
    verify: bool = True,
    merge_glossary: bool = True,
    strict_glossary: bool = True,
    strict_coverage: bool | None = None,
    min_coverage_count: int = 3,
    strict_translation_coverage: bool = False,
) -> DeliveryResult:
    """Render Markdown and template HTML under ``translation/<title>``.

    The full Markdown and single HTML are always kept. When ``split_chars`` is
    given and the Markdown exceeds it, chapter-boundary parts are written as
    ``<title> - Part N.md``. ``split_mode`` selects the packing policy:
    ``greedy`` (the default) fills each Part with consecutive chapters up to the
    limit without averaging the total length, while
    ``per-chapter`` writes one ``<title> - Ch NN`` file per chapter instead of
    Part files, so readers confirm a chapter by its own number. A book can
    override the default with ``"split_mode": "per-chapter"`` in ``meta.json``.
    The limit counts translated Chinese characters, not source characters. A
    chapter that alone exceeds the limit is split at paragraph boundaries; that
    is the only case where a chapter is split inside.
    """
    book = Path(book_dir)
    resolved_mode = _resolve_split_mode(split_mode) if split_mode else _meta_split_mode(book)
    if resolved_mode not in SPLIT_MODES:
        raise ValueError(f"unknown split mode: {resolved_mode}")
    glossary_merge = None
    if merge_glossary:
        glossary_merge = _merge_glossary(book)
        conflicts = (glossary_merge or {}).get("merge", {}).get("conflicts") or []
        if conflicts and strict_glossary:
            raise GlossaryConflictError(glossary_merge)
    verification = None
    if verify:
        if strict_coverage is None:
            strict_coverage = book_state.is_series_root(book.parent.parent)
        report = verify_book.verify_book(
            book,
            strict_coverage=strict_coverage,
            min_coverage_count=min_coverage_count,
            strict_translation_coverage=strict_translation_coverage,
        )
        verification = report
        if not report["ok"]:
            raise verify_book.DeliveryVerificationError(report)
    meta = _read_meta(book)
    resolved_title = title or str(meta.get("title") or book.name)
    resolved_author = author if author is not None else str(meta.get("author") or "")
    _ensure_meta(book, resolved_title, resolved_author)

    markdown_path, html_path = delivery_paths(book, resolved_title)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    markdown = render_markdown(book)
    markdown_path.write_text(markdown, encoding="utf-8")
    build_html.build_from(book, markdown_path, html_path, resolved_title)

    parts: list[Path] = []
    output_dir = markdown_path.parent
    name = safe_title(resolved_title)
    for stale in output_dir.glob(f"{name} - Part *.md"):
        stale.unlink()
    for stale in output_dir.glob(f"{name} - Part *.html"):
        stale.unlink()
    if resolved_mode == "per-chapter":
        for stale in output_dir.glob(f"{name} - Ch *.md"):
            stale.unlink()
        for stale in output_dir.glob(f"{name} - Ch *.html"):
            stale.unlink()
    if split_chars is not None:
        if resolved_mode == "per-chapter":
            texts = split_markdown_per_chapter(markdown, split_chars)
            numbers = _chapter_numbers_for_split(book)
            for number, continuation, text in _assign_chapter_blocks(texts, numbers):
                markdown_part, html_part = chapter_delivery_paths(
                    book, resolved_title, number, continuation
                )
                markdown_part.write_text(text, encoding="utf-8")
                suffix = "" if continuation == 0 else f" - Part {continuation + 1}"
                build_html.build_from(
                    book,
                    markdown_part,
                    html_part,
                    f"{resolved_title} - Ch {segment_state.chapter_slug(number)}{suffix}",
                )
                parts.append(markdown_part)
        else:
            texts = split_markdown(markdown, split_chars)
            parts = part_paths(book, resolved_title, len(texts))
            for path, text in zip(parts, texts):
                path.write_text(text, encoding="utf-8")
    return DeliveryResult(
        title=resolved_title,
        markdown=markdown_path,
        html=html_path,
        markdown_parts=parts,
        glossary_merge=glossary_merge,
        verification=verification,
    )


def fully_translated_chapters(book_dir: Path) -> list[int | float]:
    """Return chapters whose prose segments all carry a target.

    Incremental Part delivery renders only these chapters, so untranslated
    chapters never leak source text into a reader-facing Part.
    """
    numbers: list[int | float] = []
    chapters_dir = Path(book_dir) / "source" / segment_state.CHAPTERS_DIR
    for path in sorted(chapters_dir.glob("ch-*.json"), key=lambda item: item.name):
        try:
            chapter = segment_state.load_chapter(path)
        except (OSError, json.JSONDecodeError):
            continue
        prose = [
            segment
            for segment in chapter.get("segments") or []
            if segment.get("kind") == "text" and str(segment.get("source") or "").strip()
        ]
        if prose and all(str(segment.get("target") or "").strip() for segment in prose):
            numbers.append(segment_state.chapter_number(chapter.get("chapter") or 0))
    return sorted(numbers)


def write_part_delivery(
    book_dir: Path,
    *,
    title: str | None = None,
    author: str | None = None,
    split_chars: int | None = 90000,
    split_mode: str | None = None,
    verify: bool = True,
    merge_glossary: bool = True,
    strict_glossary: bool = True,
    strict_coverage: bool | None = None,
    min_coverage_count: int = 3,
    strict_translation_coverage: bool = False,
) -> PartDeliveryResult:
    """Render every fully translated chapter into incremental Part files.

    This mode is for a book that is still being translated. It writes
    ``<title> - Part N.md`` plus matching HTML for the chapters that are fully
    translated, and never writes the full-book Markdown or HTML, so a partial
    book cannot look finished. Part packing follows the same chapter-boundary
    rules as full delivery. If ``meta.json`` records ``part_anchor``, packing
    starts at that chapter and Part number; earlier Parts are left untouched.
    """
    book = Path(book_dir)
    numbers = fully_translated_chapters(book)
    if not numbers:
        raise ValueError("book has no fully translated chapters")
    anchor = _part_anchor(book)
    start_index = 1
    if anchor is not None:
        start_index, start_chapter = anchor
        numbers = [number for number in numbers if float(number) >= start_chapter]
        if not numbers:
            raise ValueError("no fully translated chapters at or after the Part anchor")
    glossary_merge = None
    if merge_glossary:
        glossary_merge = _merge_glossary(book)
        conflicts = (glossary_merge or {}).get("merge", {}).get("conflicts") or []
        if conflicts and strict_glossary:
            raise GlossaryConflictError(glossary_merge)
    verification = None
    if verify:
        if strict_coverage is None:
            strict_coverage = book_state.is_series_root(book.parent.parent)
        report = verify_book.verify_book(
            book,
            chapters=numbers,
            strict_coverage=strict_coverage,
            min_coverage_count=min_coverage_count,
            strict_translation_coverage=strict_translation_coverage,
        )
        verification = report
        if not report["ok"]:
            raise verify_book.DeliveryVerificationError(report)
    meta = _read_meta(book)
    resolved_title = title or str(meta.get("title") or book.name)
    resolved_author = author if author is not None else str(meta.get("author") or "")
    _ensure_meta(book, resolved_title, resolved_author)

    if split_chars is None or split_chars <= 0:
        raise ValueError("Part delivery requires a positive part limit")
    resolved_mode = _resolve_split_mode(split_mode) if split_mode else _meta_split_mode(book)
    if resolved_mode not in SPLIT_MODES:
        raise ValueError(f"unknown split mode: {resolved_mode}")
    markdown = segment_state.render_book(book, translated=True, chapters=numbers)
    if resolved_mode == "per-chapter":
        texts = split_markdown_per_chapter(markdown, split_chars)
    else:
        texts = split_markdown(markdown, split_chars)
    if not texts:
        texts = [markdown.rstrip() + "\n"]

    output_dir = book / "translation"
    output_dir.mkdir(parents=True, exist_ok=True)
    name = safe_title(resolved_title)
    for stale in _stale_part_files(output_dir, name, start_index):
        stale.unlink()
    deliveries: list[PartDelivery] = []
    for index, text in enumerate(texts, start=start_index):
        markdown_path = output_dir / f"{name} - Part {index}.md"
        html_path = output_dir / f"{name} - Part {index}.html"
        markdown_path.write_text(text, encoding="utf-8")
        build_html.build_from(book, markdown_path, html_path, f"{resolved_title} - Part {index}")
        deliveries.append(PartDelivery(index, markdown_path, html_path))
    return PartDeliveryResult(
        title=resolved_title,
        parts=deliveries,
        glossary_merge=glossary_merge,
        verification=verification,
    )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("book_dir", type=Path)
    parser.add_argument("--title")
    parser.add_argument("--author")
    parser.add_argument(
        "--chapters",
        default=None,
        help="comma-separated chapter numbers to deliver as separate files (default: whole book)",
    )
    parser.add_argument("--split-md-chars", type=int, default=90000)
    parser.add_argument(
        "--split-mode",
        choices=SPLIT_MODES,
        default=None,
        help="Part packing policy; default reads meta.json split_mode or greedy",
    )
    parser.add_argument("--no-split-md", action="store_true")
    parser.add_argument(
        "--parts",
        action="store_true",
        help=(
            "write incremental Part files for all fully translated chapters; "
            "never writes the full-book Markdown or HTML (cannot be combined "
            "with --chapters)"
        ),
    )
    parser.add_argument("--skip-verify", action="store_true")
    parser.add_argument(
        "--skip-glossary-merge",
        action="store_true",
        help="do not merge book-local terms into the series master before delivery",
    )
    parser.add_argument(
        "--allow-glossary-conflicts",
        action="store_true",
        help="deliver even when book-local terms conflict with the series/global glossary",
    )
    parser.add_argument(
        "--allow-coverage-gaps",
        action="store_true",
        help="do not block delivery on uncovered source proper nouns",
    )
    parser.add_argument(
        "--strict-translation-coverage",
        action="store_true",
        help="fail delivery on short targets, fewer sentences or possible missing scene tails",
    )
    parser.add_argument(
        "--coverage-min-count",
        type=int,
        default=3,
        help="minimum source occurrences for a coverage error (default: 3)",
    )
    book_lock.add_lock_wait_argument(parser)
    args = parser.parse_args(argv)
    chapters = None
    if args.chapters is not None:
        chapters = [
            segment_state.chapter_number(value.strip())
            for value in args.chapters.split(",")
            if value.strip()
        ]
        if not chapters:
            parser.error("--chapters requires at least one chapter number")
    if args.parts and chapters:
        parser.error("--parts cannot be combined with --chapters")
    if args.parts:
        try:
            part_result = _run_locked(
                args.book_dir,
                "delivery",
                lambda: write_part_delivery(
                    args.book_dir,
                    title=args.title,
                    author=args.author,
                    split_chars=args.split_md_chars,
                    split_mode=args.split_mode,
                    verify=not args.skip_verify,
                    merge_glossary=not args.skip_glossary_merge,
                    strict_glossary=not args.allow_glossary_conflicts,
                    strict_coverage=False if args.allow_coverage_gaps else None,
                    min_coverage_count=args.coverage_min_count,
                    strict_translation_coverage=args.strict_translation_coverage,
                ),
                args.lock_wait,
            )
        except GlossaryConflictError as exc:
            print(json.dumps(exc.merge, ensure_ascii=False, indent=2))
            raise SystemExit(1)
        except verify_book.DeliveryVerificationError as exc:
            print(json.dumps(exc.report, ensure_ascii=False, indent=2))
            raise SystemExit(1)
        except ValueError as exc:
            parser.error(str(exc))
        if part_result.glossary_merge is not None:
            print("glossary merge: " + json.dumps(part_result.glossary_merge, ensure_ascii=False))
        for item in part_result.parts:
            print(f"part: {item.markdown}")
            print(f"part html: {item.html}")
        return

    if chapters:
        try:
            chapter_result = _run_locked(
                args.book_dir,
                "delivery",
                lambda: write_chapter_delivery(
                    args.book_dir,
                    chapters=chapters,
                    title=args.title,
                    author=args.author,
                    verify=not args.skip_verify,
                    merge_glossary=not args.skip_glossary_merge,
                    strict_glossary=not args.allow_glossary_conflicts,
                    strict_coverage=False if args.allow_coverage_gaps else None,
                    min_coverage_count=args.coverage_min_count,
                    strict_translation_coverage=args.strict_translation_coverage,
                ),
                args.lock_wait,
            )
        except GlossaryConflictError as exc:
            print(json.dumps(exc.merge, ensure_ascii=False, indent=2))
            raise SystemExit(1)
        except verify_book.DeliveryVerificationError as exc:
            print(json.dumps(exc.report, ensure_ascii=False, indent=2))
            raise SystemExit(1)
        except ValueError as exc:
            parser.error(str(exc))
        if chapter_result.glossary_merge is not None:
            print(
                "glossary merge: " + json.dumps(chapter_result.glossary_merge, ensure_ascii=False)
            )
        for item in chapter_result.chapters:
            print(f"markdown: {item.markdown}")
            print(f"html: {item.html}")
        return

    split_chars = None if args.no_split_md else args.split_md_chars
    try:
        result = _run_locked(
            args.book_dir,
            "delivery",
            lambda: write_delivery(
                args.book_dir,
                title=args.title,
                author=args.author,
                split_chars=split_chars,
                split_mode=args.split_mode,
                verify=not args.skip_verify,
                merge_glossary=not args.skip_glossary_merge,
                strict_glossary=not args.allow_glossary_conflicts,
                strict_coverage=False if args.allow_coverage_gaps else None,
                min_coverage_count=args.coverage_min_count,
                strict_translation_coverage=args.strict_translation_coverage,
            ),
            args.lock_wait,
        )
    except GlossaryConflictError as exc:
        print(json.dumps(exc.merge, ensure_ascii=False, indent=2))
        raise SystemExit(1)
    except verify_book.DeliveryVerificationError as exc:
        print(json.dumps(exc.report, ensure_ascii=False, indent=2))
        raise SystemExit(1)
    if result.glossary_merge is not None:
        print("glossary merge: " + json.dumps(result.glossary_merge, ensure_ascii=False))
    print(f"markdown: {result.markdown}")
    print(f"html: {result.html}")
    for path in result.markdown_parts:
        print(f"part: {path}")
    if result.verification:
        counts = result.verification.get("counts") or {}
        warnings = counts.get("translation_coverage_warnings", 0)
        if warnings:
            print(f"translation coverage warnings: {warnings}")
        quote_warnings = counts.get("quote_structure_warnings", 0)
        if quote_warnings:
            print(f"quote structure warnings: {quote_warnings}")


if __name__ == "__main__":
    main()
