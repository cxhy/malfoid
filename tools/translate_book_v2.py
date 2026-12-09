#!/usr/bin/env python3
"""Translate a whole v2 book from chapter/segment state.

Usage:
    .venv/bin/python tools/translate_book_v2.py works/<series>/books/book-01
    .venv/bin/python tools/translate_book_v2.py works/<series>/books/book-01 --no-polish

The book must already have chapter state under ``source/chapters``. Pending
segments are translated through the equal-length batch protocol, then polished
through the same contract. Existing targets are left alone, so reruns continue
where the previous run stopped. Review and delivery are separate commands.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import align_glossary
import batch_translate
import book_lock
import book_state
import glossary_align_ai
import polish_batch
import segment_state
from profile_rules import section, section_with_skill


class TimeBudgetExceeded(RuntimeError):
    """Raised between saved batches when a translate run reaches its time budget."""


class GlossaryCoverageError(RuntimeError):
    """Raised when a series book still has uncovered proper nouns."""


def load_glossary_terms(book_dir: Path) -> list[dict[str, Any]]:
    """Load the merged series + book glossary for translation."""
    return book_state.load_glossary_terms(book_dir)


def _chapter_paths(book_dir: Path, chapters: list[int | float] | None = None) -> list[Path]:
    return segment_state.resolve_chapter_paths(book_dir, chapters)


def _pending(segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        segment
        for segment in segments
        if (segment.get("source") or "").strip() and not (segment.get("target") or "").strip()
    ]


def _is_series_book(book_dir: Path) -> bool:
    return book_state.is_series_root(book_dir.parent.parent)


def _append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def _chapter_tail(chapter: dict[str, Any]) -> str:
    texts = [
        block["text"]
        for block in segment_state.logical_blocks(chapter)
        if block["kind"] == "text" and block["text"].strip()
    ]
    return "\n\n".join(texts[-2:])[:800]


def translate_book(
    book_dir: Path,
    client: Any,
    *,
    budget: int = batch_translate.DEFAULT_BATCH_BUDGET,
    max_retries: int = batch_translate.MAX_PROTOCOL_RETRIES,
    polish: bool = True,
    chapters: list[int | float] | None = None,
    progress_path: Path | None = None,
    max_seconds: float | None = None,
    alignment_client: Any | None = None,
    auto_align_glossary: bool = True,
) -> dict[str, Any]:
    """Translate pending segments and optionally polish them; return a summary.

    Progress is saved after every batch, so an interrupted run keeps all completed
    batches. ``max_seconds`` stops between batches and returns ``stopped=True``;
    rerunning the same command continues from the saved state.
    """
    paths = _chapter_paths(book_dir, chapters)
    book_state.sync_glossary(book_dir)
    terms = load_glossary_terms(book_dir)
    coverage = align_glossary.coverage_report(book_dir, terms, min_count=3)
    alignment: dict[str, Any] | None = None
    if coverage["missing"] and auto_align_glossary and _is_series_book(book_dir):
        alignment = glossary_align_ai.align_book(book_dir, alignment_client or client, min_count=3)
        terms = load_glossary_terms(book_dir)
        coverage = align_glossary.coverage_report(book_dir, terms, min_count=3)
        if coverage["missing"]:
            names = ", ".join(item["candidate"] for item in coverage["missing"][:20])
            raise GlossaryCoverageError(
                "series book still has uncovered proper nouns after AI alignment: " + names
            )
    translation_rules = section("translation", work_dir=book_dir)
    polish_rules = section_with_skill("polish", mode="轻改", work_dir=book_dir)
    translated = polished = 0
    failures: list[dict[str, Any]] = []
    polish_warnings: list[dict[str, Any]] = []
    context = ""
    stopped = False
    started = time.time()
    progress_path = progress_path or book_dir / "work_temp" / "progress.jsonl"

    def check_deadline() -> None:
        if max_seconds is not None and max_seconds > 0 and time.time() - started >= max_seconds:
            raise TimeBudgetExceeded()

    def report(message: str) -> None:
        print(f"[translate] {message}", file=sys.stderr, flush=True)

    for path in paths:
        chapter_started = time.time()
        chapter = segment_state.load_chapter(path)
        pending = _pending(chapter.get("segments") or [])
        by_index = {int(segment.get("index", 0)): segment for segment in chapter["segments"]}
        chapter_translated = chapter_polished = chapter_failures = 0
        chapter_polish_warnings = 0
        if pending:

            def handle_batch(batch_results: list[dict[str, Any]]) -> None:
                nonlocal \
                    translated, \
                    polished, \
                    chapter_translated, \
                    chapter_polished, \
                    chapter_failures, \
                    chapter_polish_warnings
                stats = batch_translate.apply_targets(chapter, batch_results)
                translated += stats["applied"]
                chapter_translated += stats["applied"]
                batch_errors = [result for result in batch_results if result.get("error")]
                chapter_failures += len(batch_errors)
                failures.extend(
                    {"chapter": chapter.get("chapter"), **result} for result in batch_errors
                )
                if polish:
                    to_polish = []
                    for result in batch_results:
                        segment = by_index.get(int(result.get("index", -1)))
                        if segment is not None and (segment.get("target") or "").strip():
                            to_polish.append(segment)
                    if to_polish:

                        def save_polish_progress(results: list[dict[str, Any]]) -> None:
                            polish_batch.apply_polished(chapter, results)
                            segment_state.save_chapter(path, chapter)

                        try:
                            polished_results = polish_batch.polish_batch(
                                client,
                                to_polish,
                                budget=budget,
                                max_retries=max_retries,
                                rules=polish_rules,
                                glossary_terms=terms,
                                on_batch=save_polish_progress,
                                check_deadline=check_deadline,
                                on_event=report,
                            )
                        except TimeBudgetExceeded:
                            segment_state.save_chapter(path, chapter)
                            raise
                        polished_stats = polish_batch.apply_polished(chapter, polished_results)
                        polished += polished_stats["applied"]
                        chapter_polished += polished_stats["applied"]
                        polish_errors = [
                            result for result in polished_results if result.get("error")
                        ]
                        chapter_failures += len(polish_errors)
                        failures.extend(
                            {"chapter": chapter.get("chapter"), **result}
                            for result in polish_errors
                        )
                        warned = [
                            result
                            for result in polished_results
                            if result.get("structure_warnings")
                        ]
                        chapter_polish_warnings += len(warned)
                        polish_warnings.extend(
                            {"chapter": chapter.get("chapter"), **result} for result in warned
                        )
                segment_state.save_chapter(path, chapter)
                if max_seconds is not None and time.time() - started >= max_seconds:
                    raise TimeBudgetExceeded()

            try:
                batch_translate.translate_batch(
                    client,
                    pending,
                    budget=budget,
                    max_retries=max_retries,
                    glossary_terms=terms,
                    context=context,
                    rules=translation_rules,
                    on_batch=handle_batch,
                    check_deadline=check_deadline,
                    on_event=report,
                )
            except TimeBudgetExceeded:
                stopped = True
        _append_jsonl(
            progress_path,
            {
                "ts": time.time(),
                "chapter": chapter.get("chapter"),
                "pending": len(pending),
                "translated": chapter_translated,
                "polished": chapter_polished,
                "failures": chapter_failures,
                "polish_quote_warnings": chapter_polish_warnings,
                "elapsed": round(time.time() - chapter_started, 2),
            },
        )
        if stopped:
            break
        context = _chapter_tail(chapter)
    return {
        "book_dir": str(book_dir),
        "translated": translated,
        "polished": polished,
        "failures": failures,
        "polish_warnings": polish_warnings,
        "polish": polish,
        "stopped": stopped,
        "elapsed": round(time.time() - started, 1),
        "glossary_coverage_missing": coverage["missing"],
        "glossary_alignment": alignment,
    }


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("book_dir", type=Path)
    ap.add_argument(
        "--model",
        default=os.environ.get("MALFOID_MODEL", "DeepSeek-V4.1-Flash-1017-TensorFold-Zig"),
    )
    ap.add_argument("--effort", default="low")
    ap.add_argument("--max-tokens", type=int, default=32768)
    ap.add_argument("--budget", type=int, default=batch_translate.DEFAULT_BATCH_BUDGET)
    ap.add_argument(
        "--max-seconds",
        type=float,
        default=0,
        help="stop gracefully between batches after N seconds (0 = no limit)",
    )
    ap.add_argument("--no-polish", action="store_true")
    ap.add_argument(
        "--skip-glossary-alignment",
        action="store_true",
        help="skip AI glossary alignment (debug only; coverage gaps still warn)",
    )
    ap.add_argument(
        "--glossary-alignment-effort", default="low", help="effort for AI glossary alignment"
    )
    ap.add_argument(
        "--glossary-alignment-max-tokens",
        type=int,
        default=8192,
        help="max tokens for AI glossary alignment",
    )
    ap.add_argument(
        "--chapters",
        default=None,
        help="comma-separated chapter numbers to translate (default: all)",
    )
    book_lock.add_lock_wait_argument(ap)
    args = ap.parse_args(argv)
    chapters = None
    if args.chapters is not None:
        chapters = [
            segment_state.chapter_number(value.strip())
            for value in args.chapters.split(",")
            if value.strip()
        ]
        if not chapters:
            ap.error("--chapters requires at least one chapter number")

    if not args.book_dir.is_dir():
        raise SystemExit(f"book dir not found: {args.book_dir}")
    try:
        segment_state.resolve_chapter_paths(args.book_dir, chapters)
    except ValueError as exc:
        ap.error(str(exc))
    from model_api import make_client

    client = make_client(
        args.model,
        args.effort,
        args.max_tokens,
        usage_log=args.book_dir / "work_temp" / "usage.jsonl",
        event_log=args.book_dir / "work_temp" / "retry.jsonl",
    )
    alignment_client = None
    if not args.skip_glossary_alignment:
        alignment_client = make_client(
            args.model,
            args.glossary_alignment_effort,
            args.glossary_alignment_max_tokens,
            usage_log=args.book_dir / "work_temp" / "glossary_alignment_usage.jsonl",
            system=glossary_align_ai.SYSTEM,
            event_log=args.book_dir / "work_temp" / "retry.jsonl",
        )
    summary = book_lock.run_book(
        args.book_dir,
        "translate",
        lambda: translate_book(
            args.book_dir,
            client,
            budget=args.budget,
            polish=not args.no_polish,
            chapters=chapters,
            max_seconds=args.max_seconds or None,
            alignment_client=alignment_client,
            auto_align_glossary=not args.skip_glossary_alignment,
        ),
        wait=args.lock_wait,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if summary.get("glossary_coverage_missing"):
        print(
            "WARNING: source proper nouns not covered by the glossary: "
            + ", ".join(item["candidate"] for item in summary["glossary_coverage_missing"][:20])
            + "\nRun tools/align_glossary.py --strict-coverage --min-count 3 for details."
        )
    if summary["failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
