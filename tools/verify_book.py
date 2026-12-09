#!/usr/bin/env python3
"""Deterministic delivery checks for a translated v2 book.

Usage:
    .venv/bin/python tools/verify_book.py works/<series>/books/book-01

Checks completeness, forbidden names, English residue, glossary variant drift and
heading format. Errors block delivery; warnings are reported but do not. The tool
is deterministic and makes no model calls, so it can run on every delivery.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

import align_glossary
import book_lock
import book_state
import profile_rules
import segment_state
import translation_coverage

ENGLISH_RESIDUE = re.compile(r"[A-Za-z]{3,}")
BARE_DRACO = re.compile(r"(?<!妮娅)德拉科(?!妮娅)")
HEADING_DIGIT = re.compile(r"[0-9]")


def _quote_counts(text: str) -> tuple[int, int]:
    """Count double-quote pairs, normalizing straight ASCII quotes to dialogue pairs.

    A straight quote is ambiguous, so an even run contributes ``n // 2`` to both
    sides; that makes ``"Hi,"`` and ``“嗨，”`` compare as the same one pair. An odd
    run keeps the old both-sides contribution so an author's unmatched straight
    quote does not by itself trigger a warning. This is advisory: source punctuation
    may be wrong, so a mismatch is a warning rather than a delivery error.
    """
    straight = text.count('"')
    extra = straight // 2 if straight % 2 == 0 else straight
    return text.count("“") + extra, text.count("”") + extra


class DeliveryVerificationError(RuntimeError):
    """Raised when a book fails a blocking delivery check."""

    def __init__(self, report: dict[str, Any]) -> None:
        self.report = report
        super().__init__(
            f"delivery verification failed: {len(report.get('errors') or [])} error(s)"
        )


def _chapters(book_dir: Path, chapters: list[int | float] | None = None) -> list[dict[str, Any]]:
    chapters_dir = Path(book_dir) / "source" / segment_state.CHAPTERS_DIR

    def sort_key(path: Path) -> float:
        match = re.search(r"(\d+(?:\.\d+)?)$", path.stem)
        return float(match.group(1)) if match else 0.0

    paths = sorted(chapters_dir.glob("ch-*.json"), key=sort_key)
    if chapters is not None:
        wanted = sorted({segment_state.chapter_number(value) for value in chapters})
        if not wanted:
            raise ValueError("chapter selection is empty")
        by_number = {segment_state.chapter_number(path.stem.split("-")[-1]): path for path in paths}
        missing = [value for value in wanted if value not in by_number]
        if missing:
            raise ValueError(f"chapter state not found: {missing}")
        paths = [by_number[value] for value in wanted]
    return [segment_state.load_chapter(path) for path in paths]


def _segment_text(chapters: list[dict[str, Any]]) -> str:
    return "\n".join(
        (segment.get("target") or "")
        for chapter in chapters
        for segment in chapter.get("segments") or []
    )


def verify_book(
    book_dir: Path,
    *,
    chapters: list[int | float] | None = None,
    strict_coverage: bool = False,
    min_coverage_count: int = 2,
    strict_translation_coverage: bool = False,
) -> dict[str, Any]:
    """Run deterministic checks and return a machine-readable report.

    ``chapters`` limits all checks to selected chapter numbers, so a finished
    chapter can be delivered before the rest of the book is translated.
    ``strict_coverage`` turns uncovered source proper nouns into errors. The
    default is false so legacy works and test fixtures without a glossary still
    pass; delivery enables it for series books. ``strict_translation_coverage``
    turns coverage suspects (short targets, fewer sentences, possible missing
    scene tails) into errors; by default they are warnings.
    """
    book = Path(book_dir)
    requested_chapters = chapters
    chapters = _chapters(book, requested_chapters)
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    blob = _segment_text(chapters)
    glossary = book_state.load_glossary_terms(book)
    alignment = align_glossary.scan_alignment(book, glossary, chapters)
    coverage = align_glossary.coverage_report(
        book, glossary, chapters, min_count=min_coverage_count
    )

    missing: list[dict[str, Any]] = []
    heading_count = 0
    for chapter in chapters:
        for segment in chapter.get("segments") or []:
            source = (segment.get("source") or "").strip()
            target = (segment.get("target") or "").strip()
            if segment.get("kind") == "heading":
                heading_count += 1
                display = segment_state.display_chapter_heading(chapter)
                heading_target = display or target
                if heading_target:
                    if HEADING_DIGIT.search(heading_target):
                        warnings.append(
                            {
                                "kind": "heading_digits",
                                "chapter": chapter.get("chapter"),
                                "index": segment.get("index"),
                                "target": heading_target,
                            }
                        )
                    if not (heading_target.startswith("第") and heading_target.endswith("章")):
                        warnings.append(
                            {
                                "kind": "heading_shape",
                                "chapter": chapter.get("chapter"),
                                "index": segment.get("index"),
                                "target": heading_target,
                            }
                        )
                    if "(" in heading_target or "（" in heading_target:
                        warnings.append(
                            {
                                "kind": "heading_parenthetical",
                                "chapter": chapter.get("chapter"),
                                "index": segment.get("index"),
                                "target": heading_target,
                            }
                        )
            if source and not target:
                missing.append(
                    {
                        "chapter": chapter.get("chapter"),
                        "index": segment.get("index"),
                    }
                )
    if missing:
        errors.append({"kind": "missing_targets", "count": len(missing), "items": missing[:20]})

    paragraph_issues: list[dict[str, Any]] = []
    paragraph_repairs: list[dict[str, Any]] = []
    for chapter in chapters:
        for issue in segment_state.paragraph_structure_issues(chapter):
            item = {"chapter": chapter.get("chapter"), **issue}
            if issue.get("repairable"):
                paragraph_repairs.append({"kind": "paragraph_structure_repaired", **item})
            else:
                paragraph_issues.append({"kind": "paragraph_structure", **item})
    warnings.extend(paragraph_repairs)
    quote_warnings: list[dict[str, Any]] = []
    for chapter in chapters:
        for segment in chapter.get("segments") or []:
            if segment.get("kind") != "text":
                continue
            source = (segment.get("source") or "").strip()
            target = (segment.get("target") or "").strip()
            if not source or not target:
                continue
            source_quotes = _quote_counts(source)
            target_quotes = _quote_counts(target)
            source_balanced = source_quotes[0] == source_quotes[1]
            target_balanced = target_quotes[0] == target_quotes[1]
            # Only warn when the target breaks a balanced source, or when both
            # sides are balanced but the quote pair count changed. Source-side
            # imbalances are author punctuation, not polish-induced drift.
            if (source_balanced and not target_balanced) or (
                source_balanced and target_balanced and source_quotes != target_quotes
            ):
                quote_warnings.append(
                    {
                        "kind": "quote_structure",
                        "chapter": chapter.get("chapter"),
                        "index": segment.get("index"),
                        "source_quotes": source_quotes,
                        "target_quotes": target_quotes,
                    }
                )
    warnings.extend(quote_warnings)
    if paragraph_issues:
        errors.append(
            {
                "kind": "paragraph_structure",
                "count": len(paragraph_issues),
                "items": paragraph_issues[:20],
            }
        )

    forbidden = profile_rules.forbidden_names(work_dir=book)
    for name in forbidden:
        if name and name in blob:
            errors.append({"kind": "forbidden_name", "name": name, "count": blob.count(name)})
    if profile_rules.female_draco(work_dir=book) and BARE_DRACO.search(blob):
        matches = BARE_DRACO.findall(blob)
        errors.append({"kind": "bare_draco", "name": "德拉科", "count": len(matches)})

    english_blob = blob
    for phrase in profile_rules.foreign_text_allowlist(work_dir=book):
        english_blob = english_blob.replace(phrase, "")
    english = sorted(set(ENGLISH_RESIDUE.findall(english_blob)))
    if english:
        errors.append({"kind": "english_residue", "words": english[:20]})

    errors.extend(alignment["errors"])
    warnings.extend(alignment["warnings"])
    if strict_coverage:
        errors.extend({"kind": "glossary_coverage", **item} for item in coverage["missing"])

    translation = translation_coverage.coverage_report(book, chapters=requested_chapters)
    errors.extend(translation["errors"])
    warnings.extend(translation["warnings"])
    if strict_translation_coverage:
        errors.extend(translation["warnings"])

    return {
        "book_dir": str(book),
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "quote_warnings": quote_warnings,
        "coverage": coverage,
        "translation_coverage": translation,
        "alignment": {
            "errors": alignment["errors"],
            "warnings": alignment["warnings"],
            "counts": alignment["counts"],
        },
        "counts": {
            "chapters": len(chapters),
            "headings": heading_count,
            "missing": len(missing),
            "paragraph_mismatches": len(paragraph_issues),
            "paragraph_repairs": len(paragraph_repairs),
            "quote_structure_warnings": len(quote_warnings),
            "english_words": len(english),
            "variant_errors": len(alignment["errors"]),
            "canonical_missing": len(alignment["warnings"]),
            "coverage_missing": len(coverage["missing"]),
            "translation_coverage_errors": len(translation["errors"]),
            "translation_coverage_warnings": len(translation["warnings"]),
        },
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("book_dir", type=Path)
    parser.add_argument(
        "--chapters",
        default=None,
        help="comma-separated chapter numbers to verify (default: all)",
    )
    parser.add_argument("--json", action="store_true", help="print the full report")
    parser.add_argument(
        "--strict-coverage",
        action="store_true",
        help="treat uncovered source proper nouns as errors",
    )
    parser.add_argument(
        "--coverage-min-count",
        type=int,
        default=3,
        help="minimum source occurrences for a coverage error (default: 3)",
    )
    parser.add_argument(
        "--strict-translation-coverage",
        action="store_true",
        help="treat short targets, fewer sentences and possible missing scene tails as errors",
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
    try:
        report = book_lock.run_book(
            args.book_dir,
            "verify",
            lambda: verify_book(
                args.book_dir,
                chapters=chapters,
                strict_coverage=args.strict_coverage,
                min_coverage_count=args.coverage_min_count,
                strict_translation_coverage=args.strict_translation_coverage,
            ),
            exclusive=False,
            wait=args.lock_wait,
        )
    except ValueError as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(
            json.dumps(
                {
                    "ok": report["ok"],
                    "errors": len(report["errors"]),
                    "warnings": len(report["warnings"]),
                    "counts": report["counts"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    if not report["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
