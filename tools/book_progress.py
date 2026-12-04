#!/usr/bin/env python3
"""Derive per-chapter translation progress for one book.

Chapter state is the truth: a chapter is translated when every prose segment has
a non-empty target. Review and delivery are derived from their artifacts. The
output is disposable and can be rebuilt at any time; it never changes chapter
state.

Usage:
    .venv/bin/python tools/book_progress.py works/<series>/books/book-02
    .venv/bin/python tools/book_progress.py works/<series>/books/book-02 --write
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

import atomic_io
import book_lock
import segment_state

REVIEW_LABEL = re.compile(r"^ch-(\d+(?:\.\d+)?)(?:-ch-(\d+(?:\.\d+)?))?$")
DELIVERY_LABEL = re.compile(r" - Ch (\d+(?:\.\d+)?)\.md$")


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _chapter_numbers(book_dir: Path) -> list[int | float]:
    numbers: list[int | float] = []
    for path in (book_dir / "source" / segment_state.CHAPTERS_DIR).glob("ch-*.json"):
        try:
            chapter = segment_state.load_chapter(path)
        except (OSError, json.JSONDecodeError):
            continue
        numbers.append(segment_state.chapter_number(chapter.get("chapter") or 0))
    return sorted(numbers)


def _translated(segments: list[dict[str, Any]]) -> tuple[bool, int, int, int, int]:
    prose = [
        segment
        for segment in segments
        if segment.get("kind") == "text" and str(segment.get("source") or "").strip()
    ]
    missing = [segment for segment in prose if not str(segment.get("target") or "").strip()]
    done = len(prose) - len(missing)
    missing_chars = sum(len(str(segment.get("source") or "")) for segment in missing)
    missing_words = sum(
        len(re.findall(r"[A-Za-z']+", str(segment.get("source") or ""))) for segment in missing
    )
    return bool(prose) and not missing, done, len(prose), missing_chars, missing_words


def _polished(
    book_dir: Path, chapter: int | float, translated_count: int, prose_count: int
) -> bool | None:
    path = book_dir / "work_temp" / "progress.jsonl"
    if not path.is_file():
        return None
    last: dict[str, Any] | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        if segment_state.chapter_number(row.get("chapter") or 0) == chapter:
            last = row
    if last is None:
        return None
    translated = last.get("translated")
    return (
        translated is not None
        and translated > 0
        and last.get("pending") == translated == last.get("polished")
        and last.get("failures") == 0
    )


def _review_status(book_dir: Path) -> dict[int | float, str]:
    reviewed: dict[int | float, str] = {}
    root = book_dir / "translation" / "review"
    if not root.is_dir():
        return reviewed
    for summary in root.glob("ch-*/summary.json"):
        label = summary.parent.name
        match = REVIEW_LABEL.match(label)
        if not match:
            continue
        first = segment_state.chapter_number(match.group(1))
        last = segment_state.chapter_number(match.group(2)) if match.group(2) else first
        try:
            data = _read_json(summary)
        except (OSError, json.JSONDecodeError):
            continue
        verdict = str(data.get("verdict") or "UNKNOWN")
        numbers = [first]
        if isinstance(first, int) and isinstance(last, int) and last > first:
            numbers = list(range(first, last + 1))
        elif last != first:
            numbers.append(last)
        for number in numbers:
            reviewed[number] = verdict
    return reviewed


def _delivered(book_dir: Path) -> tuple[dict[int | float, list[str]], list[str]]:
    delivered: dict[int | float, list[str]] = {}
    full_books: list[str] = []
    translation = book_dir / "translation"
    if not translation.is_dir():
        return delivered, full_books
    for path in sorted(translation.glob("*.md")):
        match = DELIVERY_LABEL.search(path.name)
        if match:
            number = segment_state.chapter_number(match.group(1))
            delivered.setdefault(number, []).append(path.name)
            continue
        if " - Part " in path.name:
            continue
        full_books.append(path.name)
    return delivered, full_books


def build_progress(book_dir: Path) -> dict[str, Any]:
    book_dir = Path(book_dir)
    meta = _read_json(book_dir / "meta.json")
    reviewed = _review_status(book_dir)
    delivered, full_books = _delivered(book_dir)
    chapters: list[dict[str, Any]] = []
    for number in _chapter_numbers(book_dir):
        path = segment_state.chapter_path(book_dir, number)
        chapter = segment_state.load_chapter(path)
        segments = chapter.get("segments") or []
        translated, done, prose, missing_chars, missing_words = _translated(segments)
        files = delivered.get(number, [])
        if full_books:
            files = files + full_books
        chapters.append(
            {
                "chapter": number,
                "title": chapter.get("title") or "",
                "source_hash": segment_state.source_hash(segment_state.chapter_text(chapter)),
                "text_segments": prose,
                "translated_segments": done,
                "missing_segments": prose - done,
                "missing_source_chars": missing_chars,
                "missing_source_words": missing_words,
                "translated": translated,
                "polished": _polished(book_dir, number, done, prose) if translated else False,
                "reviewed": number in reviewed,
                "review_verdict": reviewed.get(number),
                "delivered": bool(files),
                "delivery_files": files,
            }
        )
    pending = [item["chapter"] for item in chapters if not item["translated"]]
    return {
        "book_dir": str(book_dir),
        "series_id": meta.get("series_id"),
        "book_number": meta.get("book_number"),
        "source_snapshot": meta.get("source_snapshot"),
        "source_complete": bool(meta.get("source_complete", False)),
        "ingested_through": meta.get("ingested_through"),
        "chapters": chapters,
        "summary": {
            "chapters": len(chapters),
            "translated": sum(1 for item in chapters if item["translated"]),
            "text_segments": sum(item["text_segments"] for item in chapters),
            "translated_segments": sum(item["translated_segments"] for item in chapters),
            "missing_segments": sum(item["missing_segments"] for item in chapters),
            "missing_source_words": sum(item["missing_source_words"] for item in chapters),
            "reviewed": sum(1 for item in chapters if item["reviewed"]),
            "delivered": sum(1 for item in chapters if item["delivered"]),
            "pending": pending,
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("book_dir", type=Path)
    ap.add_argument("--write", action="store_true", help="write work_temp/progress.json")
    book_lock.add_lock_wait_argument(ap)
    args = ap.parse_args()

    def action() -> dict:
        progress = build_progress(args.book_dir)
        if args.write:
            atomic_io.write_json(args.book_dir / "work_temp" / "progress.json", progress)
        return progress

    progress = book_lock.run_book(
        args.book_dir,
        "progress",
        action,
        exclusive=args.write,
        wait=args.lock_wait,
    )
    print(json.dumps(progress, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
