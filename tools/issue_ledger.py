#!/usr/bin/env python3
"""Cross-round issue lifecycle ledger (review audit trail).

Every review observation and fix outcome is recorded against a stable issue slot:
chapter, segment index and the segment's source hash. The slot is stable when the
message is paraphrased or the target changes, and becomes a new slot only when the
source paragraph itself changes.

Statuses are explicit: ``confirmed``, ``unresolved``, ``not_rereported`` (a later
full-scope review did not report it), ``dismissed`` (evidence rejected it),
``fixed`` (a guarded fix was applied), ``still_failing`` (a fix failed or produced
no change) and ``manual_edit`` (the target changed outside the fixer). The ledger
is advisory and never edits chapter text.

Usage:
    .venv/bin/python tools/issue_ledger.py works/<series>/books/book-01
    .venv/bin/python tools/issue_ledger.py works/<series>/books/book-01 --json
    .venv/bin/python tools/issue_ledger.py works/<series>/books/book-01 --status still_failing
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import atomic_io
import book_lock
import segment_state

LEDGER_VERSION = 1
LEDGER_FILE = "issue_ledger.json"
LOCK_FILE = ".ledger.lock"


def ledger_path(book_dir: Path) -> Path:
    return Path(book_dir) / "translation" / "review" / LEDGER_FILE


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _number(value: Any, default: int | float = 0) -> int | float:
    if value is None:
        return default
    try:
        return segment_state.chapter_number(value)
    except (TypeError, ValueError):
        return default


def issue_id(chapter: int | float, segment_index: int, source_hash: str) -> str:
    payload = [str(chapter), int(segment_index), source_hash]
    encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return "iss-" + hashlib.sha256(encoded).hexdigest()[:12]


def _segment_hash(chapters: list[dict[str, Any]], chapter: int | float, index: int) -> str:
    for candidate in chapters:
        number = candidate.get("chapter")
        if number is None:
            continue
        number = segment_state.chapter_number(number)
        if number != chapter:
            continue
        for segment in candidate.get("segments") or []:
            if int(segment.get("index", 0)) != index:
                continue
            source = segment.get("source") or ""
            return segment.get("source_hash") or segment_state.source_hash(source)
    return ""


def _anchor_hash(record: dict[str, Any], chapters: list[dict[str, Any]]) -> str:
    candidate = record.get("candidate") or {}
    chapter = _number(candidate.get("chapter"))
    index = int(candidate.get("segment_index") or 0)
    for ref in record.get("evidence") or []:
        if ref.get("chapter") is None or ref.get("segment_index") is None:
            continue
        if _number(ref.get("chapter")) != chapter:
            continue
        if int(ref.get("segment_index")) != index:
            continue
        source = ref.get("source")
        if isinstance(source, str) and source:
            return segment_state.source_hash(source)
    return _segment_hash(chapters, chapter, index)


def _load(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"version": LEDGER_VERSION, "issues": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": LEDGER_VERSION, "issues": {}}
    if not isinstance(data, dict):
        return {"version": LEDGER_VERSION, "issues": {}}
    data.setdefault("version", LEDGER_VERSION)
    issues = data.get("issues")
    if not isinstance(issues, dict):
        data["issues"] = {}
    return data


def _entry(
    ledger: dict[str, Any],
    chapter: int | float,
    index: int,
    source_hash: str,
    round_label: str,
) -> dict[str, Any]:
    key = issue_id(chapter, index, source_hash)
    entry = ledger["issues"].get(key)
    if entry is None:
        entry = {
            "id": key,
            "chapter": chapter,
            "segment_index": index,
            "source_hash": source_hash,
            "status": "confirmed",
            "first_seen_round": round_label,
            "first_seen_at": _now(),
            "last_seen_round": round_label,
            "last_seen_at": _now(),
            "observations": [],
            "fixes": [],
        }
        ledger["issues"][key] = entry
    return entry


def _observe(
    entry: dict[str, Any],
    round_label: str,
    status: str,
    *,
    category: str = "",
    severity: str = "",
    message: str = "",
    proposal: str = "",
    reason: str = "",
    evidence_refs: list[str] | None = None,
) -> None:
    entry["observations"].append(
        {
            "round": round_label,
            "ts": _now(),
            "status": status,
            "category": category,
            "severity": severity,
            "message": message[:500],
            "proposal": proposal[:500],
            "reason": reason[:500],
            "evidence_refs": list(evidence_refs or [])[:40],
        }
    )
    entry["status"] = status
    entry["last_seen_round"] = round_label
    entry["last_seen_at"] = _now()


def _update(book_dir: Path, mutate) -> dict[str, Any]:
    path = ledger_path(book_dir)
    lock_path = path.parent / LOCK_FILE
    with book_lock.hold(lock_path, "issue_ledger"):
        ledger = _load(path)
        mutate(ledger)
        ledger["version"] = LEDGER_VERSION
        ledger["updated_at"] = _now()
        atomic_io.write_text(
            path,
            json.dumps(ledger, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return ledger


def ingest_review(
    book_dir: Path,
    chapters: list[dict[str, Any]],
    verified: list[dict[str, Any]],
    *,
    scope_chapters: list[int | float],
    round_label: str,
    full_scope: bool = True,
) -> dict[str, Any]:
    """Record one review round and mark out-of-round issues ``not_rereported``.

    ``full_scope`` must be true only when the round covers every selected chapter;
    smoke or block-limited runs still add observations but do not close issues.
    """
    scope = {segment_state.chapter_number(value) for value in scope_chapters}
    seen: set[str] = set()
    rejected: set[str] = set()

    def mutate(ledger: dict[str, Any]) -> None:
        for record in verified:
            candidate = record.get("candidate") or {}
            chapter = _number(candidate.get("chapter"))
            index = int(candidate.get("segment_index") or 0)
            source_hash = _anchor_hash(record, chapters)
            if not source_hash:
                source_hash = segment_state.source_hash(candidate.get("message") or "")
            entry = _entry(ledger, chapter, index, source_hash, round_label)
            status = str(record.get("status") or "")
            refs = [
                str(ref.get("ref") or "")
                for ref in record.get("evidence") or []
                if isinstance(ref, dict)
            ]
            if status == "confirmed":
                seen.add(entry["id"])
                _observe(
                    entry,
                    round_label,
                    "confirmed",
                    category=str(candidate.get("category") or ""),
                    severity=str(candidate.get("severity") or ""),
                    message=str(candidate.get("message") or ""),
                    proposal=str(candidate.get("proposal") or ""),
                    reason=str(record.get("reason") or ""),
                    evidence_refs=refs,
                )
            elif status == "unresolved":
                seen.add(entry["id"])
                _observe(
                    entry,
                    round_label,
                    "unresolved",
                    category=str(candidate.get("category") or ""),
                    severity=str(candidate.get("severity") or ""),
                    message=str(candidate.get("message") or ""),
                    proposal=str(candidate.get("proposal") or ""),
                    reason=str(record.get("reason") or record.get("error") or ""),
                    evidence_refs=refs,
                )
            elif status == "rejected":
                key = issue_id(chapter, index, source_hash)
                existing = ledger["issues"].get(key)
                if existing is None:
                    continue
                rejected.add(existing["id"])
                _observe(
                    existing,
                    round_label,
                    "dismissed",
                    category=str(candidate.get("category") or ""),
                    severity=str(candidate.get("severity") or ""),
                    message=str(candidate.get("message") or ""),
                    proposal=str(candidate.get("proposal") or ""),
                    reason=str(record.get("reason") or ""),
                )

        if full_scope:
            for entry in ledger["issues"].values():
                if entry["chapter"] not in scope:
                    continue
                if entry["id"] in seen or entry["id"] in rejected:
                    continue
                if entry["status"] in {"confirmed", "unresolved"}:
                    _observe(
                        entry,
                        round_label,
                        "not_rereported",
                        reason="absent from full-scope round",
                    )

    return _update(book_dir, mutate)


def ingest_fix(
    book_dir: Path,
    records: list[dict[str, Any]],
    *,
    round_label: str,
) -> dict[str, Any]:
    """Record fix outcomes; only non-dry-run records should be passed."""
    chapters = []
    for path in sorted((Path(book_dir) / "source" / "chapters").glob("ch-*.json")):
        chapters.append(segment_state.load_chapter(path))

    def mutate(ledger: dict[str, Any]) -> None:
        for record in records:
            status = str(record.get("status") or "")
            if status not in {
                "applied",
                "already_applied",
                "failed",
                "unchanged",
                "changed_since_review",
                "missing",
            }:
                continue
            chapter = _number(record.get("chapter"))
            index = int(record.get("index") or 0)
            source_hash = _segment_hash(chapters, chapter, index)
            entry = _entry(ledger, chapter, index, source_hash, round_label)
            if status in {"applied", "already_applied"}:
                final_status = "fixed"
            elif status == "changed_since_review":
                final_status = "manual_edit"
            else:
                final_status = "still_failing"
            entry["fixes"].append(
                {
                    "round": round_label,
                    "ts": _now(),
                    "status": final_status,
                    "raw_status": status,
                    "before": record.get("before"),
                    "after": record.get("after"),
                    "target": record.get("target"),
                    "issues": [
                        {
                            "message": str(issue.get("message") or "")[:500],
                            "proposal": str(issue.get("proposal") or "")[:500],
                        }
                        for issue in record.get("issues") or []
                    ],
                }
            )
            entry["status"] = final_status
            entry["last_seen_round"] = round_label
            entry["last_seen_at"] = _now()

    return _update(book_dir, mutate)


def summary(book_dir: Path) -> dict[str, Any]:
    ledger = _load(ledger_path(book_dir))
    counts: dict[str, int] = {}
    for entry in ledger["issues"].values():
        status = str(entry.get("status") or "unknown")
        counts[status] = counts.get(status, 0) + 1
    return {
        "version": ledger.get("version", LEDGER_VERSION),
        "updated_at": ledger.get("updated_at"),
        "issues": len(ledger["issues"]),
        "by_status": counts,
    }


def load(book_dir: Path) -> dict[str, Any]:
    return _load(ledger_path(book_dir))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("book_dir", type=Path)
    parser.add_argument("--json", action="store_true", help="print the full ledger")
    parser.add_argument("--status", default=None, help="filter by lifecycle status")
    book_lock.add_lock_wait_argument(parser)
    args = parser.parse_args()
    if not args.book_dir.is_dir():
        raise SystemExit(f"book dir not found: {args.book_dir}")

    def read():
        if args.json or args.status:
            ledger = load(args.book_dir)
            if args.status:
                ledger["issues"] = {
                    key: entry
                    for key, entry in ledger["issues"].items()
                    if entry.get("status") == args.status
                }
            return ledger
        return summary(args.book_dir)

    payload = book_lock.run_book(
        args.book_dir,
        "issue_ledger",
        read,
        exclusive=False,
        wait=args.lock_wait,
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
