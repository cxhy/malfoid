#!/usr/bin/env python3
"""Update the series glossary from confirmed terminology review issues.

Usage:
    .venv/bin/python tools/glossary_from_review.py works/<series>/books/book-01 \
        --review-dir works/<series>/books/book-01/translation/review/ch-01
    .venv/bin/python tools/glossary_from_review.py works/<series>/books/book-01 \
        --review-dir works/<series>/books/book-01/translation/review/ch-01 --dry-run

Review terminology candidates are not written back by ``review_book_v2.py`` or
``fix_review_issues.py``.  This tool reads confirmed terminology issues from a
review report, asks a low-effort model to classify each one, validates the
decisions deterministically, and writes only the series master and book copies.
The global glossary is never modified.  Unresolved decisions are reported and
leave the glossary untouched unless ``--allow-unresolved`` is used.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import atomic_io
import book_lock
import book_state
import segment_state
from model_client import call_client

DECISION_ATTEMPTS = 2
DECISION_BATCH_SIZE = 15
DEFAULT_MAX_TOKENS = 8192
REVIEW_BLOCK_GLOB = "block-*.json"


class GlossaryReviewError(RuntimeError):
    """Raised when review decisions cannot be validated."""


SYSTEM = (
    "你是术语表维护助手。你只输出 JSON，不写解释。"
    "你的任务是根据审查发现的术语问题，决定更新系列术语表。"
)

INSTRUCTIONS = """Return JSON only:
{"decisions":[
 {"issue_id":"...", "action":"alias|new|variant|ignore|unresolved",
  "term_id":"existing term id (alias/variant only)",
  "candidate":"source or alias form (alias only)",
  "source":"...", "target":"...", "aliases":["..."],
  "canonical_forms":["..."], "forbidden_targets":["..."],
  "category":"person|place|object|creature|concept|term|spell|plant",
  "reason":"short reason"}
]}

Rules:
- Use variant when an existing term's canonical target is correct but the
  reviewed target contains a wrong Chinese form. Set term_id and
  forbidden_targets; do not change the canonical target.
- Use alias when the source or candidate is another spelling/partial name of an
  existing term. Set term_id and candidate.
- Use new only for a genuinely new series term. source and target are required;
  target must be Chinese and must not contain English letters.
- Use ignore for source typos, style issues, or a correct translation that needs
  no glossary change.
- Use unresolved when the evidence is insufficient or two terms conflict.
- Every issue_id must have exactly one decision.
"""


def _issue_id(chapter: Any, index: Any, message: str) -> str:
    digest = hashlib.sha256(message.encode("utf-8")).hexdigest()[:12]
    return f"ch-{chapter}:{index}:{digest}"


def _review_issues(book: Path, review_dir: Path) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    seen: set[str] = set()
    chapters: dict[Any, dict[str, Any]] = {}
    for path in sorted(review_dir.glob(REVIEW_BLOCK_GLOB)):
        data = json.loads(path.read_text(encoding="utf-8"))
        for issue in data.get("issues") or []:
            if issue.get("category") != "terminology":
                continue
            message = str(issue.get("message") or "")
            issue_id = _issue_id(issue.get("chapter"), issue.get("segment_index"), message)
            if issue_id in seen:
                continue
            seen.add(issue_id)
            chapter_number = issue.get("chapter")
            if chapter_number not in chapters:
                chapter_path = segment_state.chapter_path(book, chapter_number)
                chapters[chapter_number] = segment_state.load_chapter(chapter_path)
            chapter = chapters[chapter_number]
            segment = next(
                (
                    item
                    for item in chapter.get("segments") or []
                    if item.get("index") == issue.get("segment_index")
                ),
                None,
            )
            if segment is None:
                continue
            issues.append(
                {
                    "issue_id": issue_id,
                    "chapter": chapter_number,
                    "segment_index": issue.get("segment_index"),
                    "message": message,
                    "proposal": issue.get("proposal") or "",
                    "source": segment.get("source") or "",
                    "target": segment.get("target") or "",
                    "severity": issue.get("severity") or "",
                }
            )
    return issues


def _related_terms(terms: list[dict[str, Any]], issue: dict[str, Any]) -> list[dict[str, Any]]:
    source = str(issue.get("source") or "").casefold()
    target = str(issue.get("target") or "")
    selected: list[dict[str, Any]] = []
    for term in terms:
        needles = [str(term.get("source") or ""), *(term.get("aliases") or [])]
        if any(needle and needle.casefold() in source for needle in needles):
            selected.append(term)
            continue
        forms = [str(term.get("target") or ""), *(term.get("canonical_forms") or [])]
        if any(form and form in target for form in forms):
            selected.append(term)
    return selected


def _term_line(term: dict[str, Any]) -> str:
    fields = {
        key: term[key]
        for key in (
            "id",
            "source",
            "target",
            "aliases",
            "canonical_forms",
            "forbidden_targets",
            "category",
        )
        if term.get(key)
    }
    return json.dumps(fields, ensure_ascii=False)


def _prompt(issues: list[dict[str, Any]], terms: list[dict[str, Any]]) -> str:
    lines = [SYSTEM, INSTRUCTIONS, "REVIEW ISSUES:"]
    for issue in issues:
        lines.append(json.dumps(issue, ensure_ascii=False))
        related = _related_terms(terms, issue)
        if related:
            lines.append("RELATED TERMS:")
            lines.extend(_term_line(term) for term in related)
    lines.append("")
    lines.append("Return the JSON object now.")
    return "\n".join(lines)


def _parse_json(text: str) -> dict[str, Any]:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    payload = json.loads(stripped)
    if not isinstance(payload, dict):
        raise ValueError("model output is not a JSON object")
    return payload


def _decisions(
    client: Any, issues: list[dict[str, Any]], terms: list[dict[str, Any]]
) -> list[dict]:
    decisions: list[dict] = []
    for start in range(0, len(issues), DECISION_BATCH_SIZE):
        batch = issues[start : start + DECISION_BATCH_SIZE]
        prompt = _prompt(batch, terms)
        last_error: Exception | None = None
        for _ in range(DECISION_ATTEMPTS):
            try:
                decisions.extend(
                    list(_parse_json(call_client(client, prompt)).get("decisions") or [])
                )
                break
            except (ValueError, json.JSONDecodeError) as exc:
                last_error = exc
        else:
            raise GlossaryReviewError(f"review glossary decisions are not valid JSON: {last_error}")
    return decisions


def _validate(
    issues: list[dict[str, Any]], decisions: list[dict[str, Any]], terms: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    expected = {issue["issue_id"]: issue for issue in issues}
    seen: dict[str, dict[str, Any]] = {}
    for decision in decisions:
        issue_id = str(decision.get("issue_id") or "").strip()
        if issue_id not in expected:
            raise GlossaryReviewError(f"unknown issue_id in model output: {issue_id!r}")
        if issue_id in seen:
            raise GlossaryReviewError(f"duplicate decision for issue_id: {issue_id!r}")
        seen[issue_id] = decision

    unresolved = [issue_id for issue_id in expected if issue_id not in seen]
    aliases: list[dict[str, Any]] = []
    variants: list[dict[str, Any]] = []
    new_terms: list[dict[str, Any]] = []
    by_id = {str(term.get("id") or ""): term for term in terms}
    existing_ids = set(by_id)

    for issue_id, decision in seen.items():
        action = str(decision.get("action") or "").strip()
        if action == "unresolved":
            unresolved.append(issue_id)
            continue
        if action == "ignore":
            continue
        if action in {"alias", "variant"}:
            term_id = str(decision.get("term_id") or "").strip()
            term = by_id.get(term_id)
            if term is None:
                raise GlossaryReviewError(
                    f"{action} decision names unknown term id: {term_id!r} ({issue_id})"
                )
            if action == "alias":
                candidate = str(decision.get("candidate") or decision.get("source") or "").strip()
                if not candidate:
                    raise GlossaryReviewError(f"alias decision has no candidate: {issue_id}")
                names = list(term.get("aliases") or [])
                if candidate != term.get("source") and candidate not in names:
                    names.append(candidate)
                if names:
                    term["aliases"] = names
                aliases.append({"term_id": term_id, "candidate": candidate})
            else:
                forbidden = [
                    str(value).strip()
                    for value in decision.get("forbidden_targets") or []
                    if str(value).strip()
                ]
                if not forbidden:
                    raise GlossaryReviewError(
                        f"variant decision has no forbidden_targets: {issue_id}"
                    )
                canonical = set(term.get("canonical_forms") or []) | {term.get("target") or ""}
                current = list(term.get("forbidden_targets") or [])
                accepted: list[str] = []
                for value in forbidden:
                    if value in canonical:
                        # A canonical spelling cannot be forbidden; the model
                        # sometimes proposes it for alias-only nickname issues.
                        continue
                    if value not in current:
                        current.append(value)
                    accepted.append(value)
                if accepted:
                    term["forbidden_targets"] = current
                    variants.append({"term_id": term_id, "forbidden_targets": accepted})
            continue
        if action == "new":
            source = str(decision.get("source") or "").strip()
            target = str(decision.get("target") or "").strip()
            if not source:
                raise GlossaryReviewError(f"new term has no source: {issue_id}")
            if not target or not re.search(r"[\u4e00-\u9fff]", target):
                raise GlossaryReviewError(f"new term target must be Chinese: {issue_id}")
            if re.search(r"[A-Za-z]", target):
                raise GlossaryReviewError(f"new term target must not contain English: {issue_id}")
            if source in existing_ids:
                raise GlossaryReviewError(
                    f"new term id already exists; use alias: {source!r} ({issue_id})"
                )
            canonical = [
                str(value).strip()
                for value in decision.get("canonical_forms") or []
                if str(value).strip()
            ]
            if target not in canonical:
                canonical.insert(0, target)
            aliases_out = [
                str(value).strip() for value in decision.get("aliases") or [] if str(value).strip()
            ]
            term = {
                "id": source,
                "source": source,
                "target": target,
                "aliases": aliases_out,
                "canonical_forms": canonical,
                "category": str(decision.get("category") or "term"),
                "confidence": "high",
                "evidence_refs": [],
                "frequency": 0,
                "notes": str(decision.get("reason") or ""),
            }
            new_terms.append(term)
            existing_ids.add(source)
            by_id[source] = term
            continue
        raise GlossaryReviewError(f"unknown action for {issue_id}: {action!r}")

    return aliases, variants, new_terms, sorted(set(unresolved))


def _apply(
    book: Path,
    aliases: list[dict[str, Any]],
    variants: list[dict[str, Any]],
    new_terms: list[dict[str, Any]],
    dry_run: bool,
) -> dict[str, Any]:
    series = book.parent.parent
    master_path = series / book_state.SERIES_GLOSSARY
    if not master_path.is_file():
        raise GlossaryReviewError(f"series glossary not found: {master_path}")
    data = json.loads(master_path.read_text(encoding="utf-8"))
    terms = list(data.get("terms") or [])
    by_id = {str(term.get("id") or ""): term for term in terms}
    merged_by_id = {
        str(term.get("id") or ""): term for term in book_state.load_glossary_terms(book)
    }

    def series_term(term_id: str) -> dict[str, Any]:
        term = by_id.get(term_id)
        if term is not None:
            return term
        base = merged_by_id.get(term_id)
        if base is None:
            raise GlossaryReviewError(f"decision names unknown term id: {term_id!r}")
        term = dict(base)
        terms.append(term)
        by_id[term_id] = term
        return term

    for term in new_terms:
        if term["id"] in by_id:
            raise GlossaryReviewError(f"duplicate term id: {term['id']!r}")
        terms.append(term)
        by_id[term["id"]] = term
    for item in aliases:
        term = series_term(item["term_id"])
        names = list(term.get("aliases") or [])
        if item["candidate"] not in names and item["candidate"] != term.get("source"):
            names.append(item["candidate"])
        if names:
            term["aliases"] = names
    for item in variants:
        term = series_term(item["term_id"])
        current = list(term.get("forbidden_targets") or [])
        for value in item["forbidden_targets"]:
            if value not in current:
                current.append(value)
        term["forbidden_targets"] = current
    data["terms"] = terms
    if dry_run:
        return {"applied": False, "aliases": aliases, "variants": variants, "new_terms": new_terms}
    atomic_io.write_json(master_path, data)
    synced = []
    for path in sorted((series / book_state.BOOKS_DIR).glob("book-*")):
        if (path / "meta.json").is_file():
            book_state.sync_glossary(path)
            synced.append(str(path))
    return {
        "applied": True,
        "aliases": aliases,
        "variants": variants,
        "new_terms": new_terms,
        "synced_books": synced,
    }


def align_review_glossary(
    book: Path,
    review_dir: Path,
    client: Any,
    *,
    dry_run: bool = False,
    allow_unresolved: bool = False,
) -> dict[str, Any]:
    """Read terminology review issues and update the series glossary."""
    book = Path(book)
    review_dir = Path(review_dir)
    if not book_state.is_series_root(book.parent.parent):
        raise GlossaryReviewError(f"not a series book: {book}")
    if not review_dir.is_dir():
        raise GlossaryReviewError(f"review dir not found: {review_dir}")
    issues = _review_issues(book, review_dir)
    if not issues:
        return {
            "applied": False,
            "issues": 0,
            "aliases": [],
            "variants": [],
            "new_terms": [],
            "unresolved": [],
            "dry_run": dry_run,
        }
    terms = book_state.load_glossary_terms(book)
    decisions = _decisions(client, issues, terms)
    aliases, variants, new_terms, unresolved = _validate(issues, decisions, terms)
    if unresolved and not allow_unresolved:
        raise GlossaryReviewError("unresolved review terminology issues: " + ", ".join(unresolved))
    result = _apply(book, aliases, variants, new_terms, dry_run)
    result.update(
        {
            "issues": len(issues),
            "unresolved": unresolved,
            "dry_run": dry_run,
        }
    )
    return result


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("book_dir", type=Path)
    parser.add_argument("--review-dir", type=Path, required=True)
    parser.add_argument("--model", default="DeepSeek-V4.1-Flash-1017-TensorFold-Zig")
    parser.add_argument("--effort", default="low")
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--allow-unresolved",
        action="store_true",
        help="write validated decisions even when some issues are unresolved",
    )
    book_lock.add_lock_wait_argument(parser)
    args = parser.parse_args(argv)

    if not args.book_dir.is_dir():
        raise SystemExit(f"book dir not found: {args.book_dir}")
    from model_api import make_client

    client = make_client(
        args.model,
        args.effort,
        args.max_tokens,
        usage_log=args.book_dir / "work_temp" / "glossary_review_usage.jsonl",
        system=SYSTEM,
        event_log=args.book_dir / "work_temp" / "retry.jsonl",
    )
    root = args.book_dir.parent.parent

    def action():
        return align_review_glossary(
            args.book_dir,
            args.review_dir,
            client,
            dry_run=args.dry_run,
            allow_unresolved=args.allow_unresolved,
        )

    if book_state.is_series_root(root):
        result = book_lock.run_book_series(
            args.book_dir, root, "glossary_review", action, wait=args.lock_wait
        )
    else:
        result = book_lock.run_book(args.book_dir, "glossary_review", action, wait=args.lock_wait)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
