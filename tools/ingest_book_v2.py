#!/usr/bin/env python3
"""Create a series/book and ingest source files into v2 chapter state.

Usage:
    .venv/bin/python tools/ingest_book_v2.py \
        --series-root works/hp-tsundere-1667660966 \
        --series-id hp-tsundere-1667660966 \
        --title "Harry Potter and the Sorcerer's Tsundere" \
        --author GuardBro \
        --book 1 --title-book "Book 1" \
        --source "…/001 Book 1: Chapter 5-7.txt" "…/002 Book 1: Chapters 8-12.txt" \
        --complete

The command creates the series root if missing, creates the book sub-work if
missing, and ingests all listed sources into one continuous chapter set. With
``--snapshot`` it ingests the snapshot's complete derived file list after checking
the chapter map against existing state. It does not translate; run
translate_book_v2.py next.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import atomic_io
import book_lock
import book_state
import segment_state
import source_snapshot


class SnapshotMismatch(RuntimeError):
    """Raised when a snapshot would drop or renumber existing chapters."""


def _ensure_book(
    series_root: Path,
    *,
    series_id: str,
    title: str,
    author: str,
    book_number: int,
    book_title: str,
    source_url: str,
) -> Path:
    if not book_state.is_series_root(series_root):
        book_state.create_series(
            series_root,
            series_id=series_id,
            title=title,
            author=author,
            source_url=source_url,
            books=[{"number": book_number, "title": book_title}],
        )
    return book_state.create_book(series_root, book_number, title=book_title)


def ingest_book(
    series_root: Path,
    *,
    series_id: str,
    title: str,
    author: str,
    book_number: int,
    sources: list[Path],
    book_title: str = "",
    source_url: str = "",
    chapter_offset: int = 0,
    complete: bool = True,
) -> dict:
    book = _ensure_book(
        series_root,
        series_id=series_id,
        title=title,
        author=author,
        book_number=book_number,
        book_title=book_title,
        source_url=source_url,
    )
    paths = segment_state.ingest_sources(
        book,
        sources,
        chapter_offset=chapter_offset,
        complete=complete,
    )
    meta = json.loads((book / "meta.json").read_text(encoding="utf-8"))
    return {
        "series_root": str(series_root),
        "book_dir": str(book),
        "chapter_files": [str(path) for path in paths],
        "chapter_count": meta.get("chapter_count", 0),
        "source_complete": meta.get("source_complete", False),
    }


def append_book(
    series_root: Path,
    *,
    series_id: str,
    title: str,
    author: str,
    book_number: int,
    sources: list[Path],
    book_title: str = "",
    source_url: str = "",
    complete: bool | None = None,
) -> dict:
    book = _ensure_book(
        series_root,
        series_id=series_id,
        title=title,
        author=author,
        book_number=book_number,
        book_title=book_title,
        source_url=source_url,
    )
    paths = segment_state.append_sources(book, sources, complete=complete)
    meta = json.loads((book / "meta.json").read_text(encoding="utf-8"))
    return {
        "series_root": str(series_root),
        "book_dir": str(book),
        "chapter_files": [str(path) for path in paths],
        "chapter_count": meta.get("chapter_count", 0),
        "source_complete": meta.get("source_complete", False),
    }


def ingest_snapshot(
    series_root: Path,
    snapshot: Path,
    *,
    series_id: str,
    title: str,
    author: str,
    book_number: int,
    book_title: str = "",
    source_url: str = "",
    complete: bool = False,
    allow_renumber: bool = False,
    wait: float | None = None,
) -> dict:
    """Ingest a full snapshot after checking its chapter map against the book."""
    book = _ensure_book(
        series_root,
        series_id=series_id,
        title=title,
        author=author,
        book_number=book_number,
        book_title=book_title,
        source_url=source_url,
    )
    manifest = source_snapshot.read_manifest(snapshot)
    plan = source_snapshot.chapter_plan(book, manifest)
    if plan["missing"] and not allow_renumber:
        missing = ", ".join(str(number) for number in plan["missing"])
        raise SnapshotMismatch(
            f"snapshot is missing existing chapters: {missing}; "
            "use --allow-renumber only after checking the chapter map"
        )
    paths = source_snapshot.derived_paths(snapshot, manifest)
    paths_out = segment_state.ingest_sources(book, paths, complete=complete)

    chapters = manifest.get("chapters") or []
    through = max(
        (segment_state.chapter_number(record.get("index") or 0) for record in chapters),
        default=0,
    )
    meta_path = book / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["source_snapshot"] = manifest.get("snapshot")
    meta["ingested_through"] = through
    meta["source_complete"] = complete
    atomic_io.write_json(meta_path, meta)
    download_root = Path(snapshot).resolve().parent.parent
    with book_lock.hold(source_snapshot.lock_path(download_root), "ingest-snapshot", wait=wait):
        source_snapshot.record_ingest(
            download_root,
            str(manifest.get("snapshot") or Path(snapshot).name),
            through=through,
            source_complete=complete,
        )

    update = {
        "snapshot": manifest.get("snapshot"),
        "ingested_at": source_snapshot._now(),
        "added": plan["added"],
        "changed": plan["changed"],
        "unchanged": plan["unchanged"],
        "missing": plan["missing"],
        "source_complete": complete,
    }
    atomic_io.write_json(book / "work_temp" / "source_update.json", update)
    return {
        "series_root": str(series_root),
        "book_dir": str(book),
        "snapshot": str(snapshot),
        "chapter_files": [str(path) for path in paths_out],
        "chapter_count": len(paths_out),
        "source_complete": complete,
        "plan": plan,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--series-root", type=Path, required=True)
    ap.add_argument("--series-id", required=True)
    ap.add_argument("--title", required=True)
    ap.add_argument("--author", required=True)
    ap.add_argument("--source-url", default="")
    ap.add_argument("--book", type=int, required=True)
    ap.add_argument("--title-book", default="")
    source_group = ap.add_mutually_exclusive_group(required=True)
    source_group.add_argument("--source", type=Path, nargs="+")
    source_group.add_argument("--snapshot", type=Path, help="downloads/<series>/snapshots/<id>")
    ap.add_argument("--chapter-offset", type=int, default=0)
    ap.add_argument("--incomplete", action="store_true")
    ap.add_argument(
        "--append", action="store_true", help="append new chapters without rewriting existing ones"
    )
    ap.add_argument("--complete", action="store_true", help="mark a snapshot as complete")
    ap.add_argument("--allow-renumber", action="store_true")
    book_lock.add_lock_wait_argument(ap)
    args = ap.parse_args()

    if args.append and args.snapshot:
        ap.error("--append only applies to --source")
    if args.append and args.chapter_offset:
        ap.error("--chapter-offset does not apply to --append")
    if args.append and args.allow_renumber:
        ap.error("--allow-renumber only applies to --snapshot")

    if args.snapshot:

        def action() -> dict:
            return ingest_snapshot(
                args.series_root,
                args.snapshot,
                series_id=args.series_id,
                title=args.title,
                author=args.author,
                book_number=args.book,
                book_title=args.title_book,
                source_url=args.source_url,
                complete=args.complete,
                allow_renumber=args.allow_renumber,
                wait=args.lock_wait,
            )

    else:

        def action() -> dict:
            if args.append:
                return append_book(
                    args.series_root,
                    series_id=args.series_id,
                    title=args.title,
                    author=args.author,
                    book_number=args.book,
                    sources=args.source,
                    book_title=args.title_book,
                    source_url=args.source_url,
                    complete=True if args.complete else (False if args.incomplete else None),
                )
            return ingest_book(
                args.series_root,
                series_id=args.series_id,
                title=args.title,
                author=args.author,
                book_number=args.book,
                sources=args.source,
                book_title=args.title_book,
                source_url=args.source_url,
                chapter_offset=args.chapter_offset,
                complete=not args.incomplete,
            )

    summary = book_lock.run_series(args.series_root, "ingest", action, wait=args.lock_wait)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
