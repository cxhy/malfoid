#!/usr/bin/env python3
"""Source-aware readability edit pass for translated chapter state.

This is the edit-phase companion to ``readability_calibrate.py``. Detection is
target-only; only flagged windows go to the source-aware edit phase. Proposed
edits are applied only when they stay inside one segment target, preserve the
hard paragraph/separator structure, and pass a source-vs-target fidelity check.
Quote-boundary changes are accepted with a ``quote_boundary_changed`` warning.
Chapter state is backed up under ``archive/readability-<timestamp>/source/chapters/``
before the first write.

Usage:
    .venv/bin/python tools/readability_pass.py works/<series>/books/book-02 \
        --chapters 9 --apply --effort medium
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import atomic_io
import batch_translate
import book_lock
import book_state
import model_api
import polish_batch
import readability_calibrate as rc
import segment_state
from model_client import call_client

DEFAULT_MAX_TOKENS = 8192
DEFAULT_MODEL = os.environ.get("MALFOID_MODEL", "DeepSeek-V4.1-Flash-1017-TensorFold-Zig")
MAX_PROTOCOL_RETRIES = 2
MAX_LENGTH_GROWTH = 0.2
MIN_LENGTH_SLACK = 20

EDIT_SYSTEM = "你是一位中文小说润色编辑。你只做最小表达修改，不改故事事实、人物、术语或段落结构。"
FIDELITY_SYSTEM = "你是一位双语忠实度检查员。你只检查译文是否忠实于英文原文，不评价文风。"

_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)


class EditProtocolError(ValueError):
    """Raised when an edit or fidelity response is unusable."""


def _parse_json(text: str) -> Any:
    stripped = text.strip()
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass
    match = _JSON_OBJECT_RE.search(stripped)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass
    import json_repair

    return json_repair.repair_json(stripped, return_objects=True, skip_json_loads=True)


def _window_target(window: dict[str, Any]) -> str:
    return "\n\n".join(paragraph["text"] for paragraph in window["paragraphs"])


def _window_segments(chapter: dict[str, Any], window: dict[str, Any]) -> list[dict[str, Any]]:
    indices = {
        paragraph["segment_index"]
        for paragraph in window["paragraphs"]
        + window.get("context_before", [])
        + window.get("context_after", [])
    }
    return [
        segment
        for segment in chapter.get("segments") or []
        if int(segment.get("index", -1)) in indices and segment.get("kind") == "text"
    ]


def _window_source(chapter: dict[str, Any], window: dict[str, Any]) -> str:
    parts: list[str] = []
    for segment in _window_segments(chapter, window):
        source = segment.get("source") or ""
        if source.strip():
            parts.append(source.strip())
    return "\n\n".join(parts)


def _numbered(items: list[dict[str, Any]]) -> list[str]:
    return [f"[{number}] {item['text']}" for number, item in enumerate(items, 1)]


def build_edit_prompt(window: dict[str, Any], source: str, issues: list[dict[str, Any]]) -> str:
    lines = [
        "SOURCE 是英文原文，只作事实参考；TARGET WINDOW 是当前中文译文。",
        "ISSUES 是读者通顺检测发现的问题。只修 ISSUES 指出的表达问题，做最小改动。",
        "保留事实、数字、专名、术语、说话人、否定、AU 设定和段落顺序。",
        "不要重译，不要新增原文没有的动作、感官或心理，不要把 AU 改回原著。",
        "只改 TARGET WINDOW 里的句子；不要合并或拆分段落。尽量保持引号归属；"
        "可规范标点或补原作者未闭合的引号，但不要把边界引号跨段移动。",
        "",
        "SOURCE:",
        source,
        "",
        "TARGET WINDOW:",
        *_numbered(window.get("paragraphs") or []),
        "",
        "ISSUES:",
        json.dumps(issues, ensure_ascii=False, indent=2),
        "",
        "只输出 JSON，不要写其他内容：",
        '{"edits": [{"before": "TARGET 中逐字出现的片段", "after": "替换后的片段", "reason": "..."}]}',
        "before 必须是一个连续片段，必须逐字出现在 TARGET WINDOW 中且唯一；",
        "不要跨段，不要改段落顺序；引号可规范标点，但不要跨段移动。没有可改的地方时返回空数组。",
    ]
    return "\n".join(lines)


def parse_edits(text: str) -> list[dict[str, str]]:
    payload = _parse_json(text)
    if not isinstance(payload, dict):
        raise EditProtocolError("edit output is not a JSON object")
    edits = payload.get("edits")
    if not isinstance(edits, list):
        raise EditProtocolError("edits must be an array")
    normalized: list[dict[str, str]] = []
    for edit in edits:
        if not isinstance(edit, dict):
            raise EditProtocolError("each edit must be an object")
        before = edit.get("before")
        after = edit.get("after")
        reason = edit.get("reason")
        if not isinstance(before, str) or not before.strip():
            raise EditProtocolError("edit before must be a non-empty string")
        if not isinstance(after, str) or not after.strip():
            raise EditProtocolError("edit after must be a non-empty string")
        if not isinstance(reason, str) or not reason.strip():
            raise EditProtocolError("edit reason must be a non-empty string")
        normalized.append({"before": before, "after": after, "reason": reason.strip()})
    return normalized


def edit_window(
    client: Any,
    window: dict[str, Any],
    source: str,
    issues: list[dict[str, Any]],
    *,
    retries: int = MAX_PROTOCOL_RETRIES,
) -> dict[str, Any]:
    prompt = build_edit_prompt(window, source, issues)
    last_error = ""
    trace = ""
    for _attempt in range(retries + 1):
        try:
            trace = str(call_client(client, prompt)).strip()
            edits = parse_edits(trace)
            return {"window_id": window["id"], "edits": edits, "error": None}
        except (EditProtocolError, ValueError, TypeError) as exc:
            last_error = str(exc)
    return {
        "window_id": window["id"],
        "edits": [],
        "error": last_error,
        "trace": trace,
    }


def _glossary_text(source: str, glossary_terms: list[Any] | None) -> str:
    terms = batch_translate.relevant_glossary_terms([{"source": source}], glossary_terms)
    lines: list[str] = []
    for term in terms:
        if not isinstance(term, dict):
            continue
        term_source = str(term.get("source") or "").strip()
        term_target = str(term.get("target") or "").strip()
        if not term_source and not term_target:
            continue
        line = f"- {term_source}"
        if term_target:
            line += f" => {term_target}"
        aliases = [str(alias).strip() for alias in term.get("aliases") or [] if str(alias).strip()]
        if aliases:
            line += f" (aliases: {', '.join(aliases)})"
        lines.append(line)
    return "\n".join(lines)


def build_fidelity_prompt(source: str, target: str, glossary: str | None = None) -> str:
    lines = [
        "Compare SOURCE and TARGET. Check only fidelity.",
        "Look for added or removed facts, numbers, names, speakers, negation, semantic reversal, and AU setting changes.",
        "Do not judge style, wording, fluency or literary quality.",
        "Canonical glossary targets are not name changes; do not flag them.",
    ]
    if isinstance(glossary, str) and glossary.strip():
        lines.extend(["GLOSSARY (canonical targets):", glossary.strip()])
    lines.extend(
        [
            "",
            "SOURCE:",
            source,
            "",
            "TARGET:",
            target,
            "",
            "只输出 JSON，不要写其他内容：",
            '{"faithful": true 或 false, "issues": [{"excerpt": "...", "problem": "..."}]}',
            "faithful=false 必须至少有一条 issue；faithful=true 的 issues 必须为空数组。",
        ]
    )
    return "\n".join(lines)


def parse_fidelity(text: str) -> dict[str, Any]:
    payload = _parse_json(text)
    if not isinstance(payload, dict):
        raise EditProtocolError("fidelity output is not a JSON object")
    faithful = payload.get("faithful")
    if not isinstance(faithful, bool):
        raise EditProtocolError("faithful must be true or false")
    issues = payload.get("issues")
    if not isinstance(issues, list):
        raise EditProtocolError("issues must be an array")
    if faithful and issues:
        raise EditProtocolError("faithful=true must have no issues")
    if not faithful and not issues:
        raise EditProtocolError("faithful=false must have at least one issue")
    normalized: list[dict[str, str]] = []
    for issue in issues:
        if not isinstance(issue, dict):
            raise EditProtocolError("each fidelity issue must be an object")
        excerpt = issue.get("excerpt")
        problem = issue.get("problem")
        if not isinstance(excerpt, str) or not excerpt.strip():
            raise EditProtocolError("fidelity issue excerpt must be non-empty")
        if not isinstance(problem, str) or not problem.strip():
            raise EditProtocolError("fidelity issue problem must be non-empty")
        normalized.append({"excerpt": excerpt.strip(), "problem": problem.strip()})
    return {"faithful": faithful, "issues": normalized}


def check_fidelity(
    client: Any,
    source: str,
    target: str,
    *,
    glossary: str | None = None,
    retries: int = MAX_PROTOCOL_RETRIES,
) -> dict[str, Any]:
    prompt = build_fidelity_prompt(source, target, glossary=glossary)
    last_error = ""
    trace = ""
    for _attempt in range(retries + 1):
        try:
            trace = str(call_client(client, prompt)).strip()
            payload = parse_fidelity(trace)
            return {
                "faithful": payload["faithful"],
                "issues": payload["issues"],
                "error": None,
            }
        except (EditProtocolError, ValueError, TypeError) as exc:
            last_error = str(exc)
    return {
        "faithful": False,
        "issues": [],
        "error": last_error,
        "trace": trace,
    }


def _paragraph_for_edit(window: dict[str, Any], before: str) -> dict[str, Any] | None:
    matches = [paragraph for paragraph in window["paragraphs"] if before in paragraph["text"]]
    if len(matches) != 1:
        return None
    return matches[0]


def _length_ok(original: str, edited: str) -> bool:
    limit = max(MIN_LENGTH_SLACK, int(len(original) * MAX_LENGTH_GROWTH))
    return abs(len(edited) - len(original)) <= limit


def _apply_window_edits(
    chapter: dict[str, Any], window: dict[str, Any], edits: list[dict[str, str]]
) -> dict[str, Any]:
    """Apply edits in memory; return changed targets or a failure record."""
    before_targets: dict[int, str] = {}
    failures: list[str] = []
    changed_segments: list[dict[str, Any]] = []
    quote_warnings: list[dict[str, Any]] = []
    for edit in edits:
        paragraph = _paragraph_for_edit(window, edit["before"])
        if paragraph is None:
            failures.append(f"before not uniquely located in window: {edit['before']}")
            continue
        segment_index = int(paragraph["segment_index"])
        segment = next(
            (
                item
                for item in chapter.get("segments") or []
                if int(item.get("index", -1)) == segment_index
            ),
            None,
        )
        if segment is None or segment.get("kind") != "text":
            failures.append(f"segment not found: {segment_index}")
            continue
        target = segment.get("target") or ""
        if target.count(edit["before"]) != 1:
            failures.append(f"before not unique in segment {segment_index}: {edit['before']}")
            continue
        original = target
        edited = target.replace(edit["before"], edit["after"], 1)
        if original.count("\n") != edited.count("\n") or not polish_batch._preserves_structure(
            original, edited, segment.get("source")
        ):
            failures.append(f"structure changed in segment {segment_index}")
            continue
        if not _length_ok(original, edited):
            failures.append(f"length changed too much in segment {segment_index}")
            continue
        if polish_batch._quote_structure_changed(original, edited, segment.get("source")):
            quote_warnings.append(
                {"segment_index": segment_index, "warning": "quote_boundary_changed"}
            )
        before_targets.setdefault(segment_index, original)
        segment["target"] = edited
        changed_segments.append(segment)
    if failures:
        for index, target in before_targets.items():
            for segment in chapter.get("segments") or []:
                if int(segment.get("index", -1)) == index:
                    segment["target"] = target
        return {
            "applied": False,
            "changed_segments": [],
            "failures": failures,
            "before_targets": {},
            "quote_warnings": [],
        }
    return {
        "applied": bool(changed_segments),
        "changed_segments": changed_segments,
        "failures": [],
        "before_targets": before_targets,
        "quote_warnings": quote_warnings,
    }


def _render_chapter(chapter: dict[str, Any]) -> str:
    return segment_state.render_markdown(chapter, translated=True)


def _diff(before: str, after: str) -> str:
    return "\n".join(
        difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            fromfile="chapter-before.md",
            tofile="chapter-after.md",
            lineterm="",
        )
    )


def _write_json(path: Path, payload: Any) -> None:
    atomic_io.write_json(path, payload)


def _append_jsonl(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def run_chapter(
    book_dir: Path,
    chapter_path: Path,
    detection_client: Any,
    edit_client: Any,
    fidelity_client: Any,
    *,
    apply: bool,
    effort: str,
    model: str,
    output_dir: Path,
    window_ids: set[int] | None = None,
) -> dict[str, Any]:
    chapter = segment_state.load_chapter(chapter_path)
    chapter_number = chapter.get("chapter")
    items = rc.build_paragraph_items(chapter)
    windows = rc.build_windows(items)
    for window in windows:
        window["chapter"] = chapter_number
    before_text = _render_chapter(chapter)
    glossary_terms = book_state.load_glossary_terms(book_dir)
    backup_dir = (
        book_dir
        / "archive"
        / f"readability-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
        / "source"
        / segment_state.CHAPTERS_DIR
    )
    backed_up = False
    detections: list[dict[str, Any]] = []
    edit_records: list[dict[str, Any]] = []
    fidelity_records: list[dict[str, Any]] = []
    applied_count = reverted_count = quote_warning_count = 0
    progress_path = output_dir / "progress.jsonl"

    for window in windows:
        if window_ids is not None and window["id"] not in window_ids:
            continue
        # Reload before each window so a previous save cannot be overwritten by
        # a stale in-memory chapter object.
        chapter = segment_state.load_chapter(chapter_path)
        detection = rc.detect_window(detection_client, window)
        print(f"window {window['id']}: detection {detection.get('verdict') or 'error'}")
        detections.append(detection)
        if detection.get("error"):
            continue
        if detection["verdict"] == "fluent":
            continue
        source = _window_source(chapter, window)
        if not source.strip():
            edit_records.append({"window_id": window["id"], "error": "empty source", "edits": []})
            continue
        edit_result = edit_window(edit_client, window, source, detection["issues"])
        edit_records.append(edit_result)
        if edit_result.get("error") or not edit_result.get("edits"):
            print(f"window {window['id']}: no usable edits")
            _append_jsonl(
                progress_path,
                {"window_id": window["id"], "detection": detection, "edit": edit_result},
            )
            continue
        if not apply:
            continue
        applied = _apply_window_edits(chapter, window, edit_result["edits"])
        if not applied["applied"]:
            edit_records[-1]["apply_failures"] = applied["failures"]
            print(f"window {window['id']}: apply failed")
            _append_jsonl(
                progress_path,
                {
                    "window_id": window["id"],
                    "detection": detection,
                    "edit": edit_result,
                    "apply": applied,
                },
            )
            continue
        faithful = True
        for segment in applied["changed_segments"]:
            result = check_fidelity(
                fidelity_client,
                segment.get("source") or "",
                segment.get("target") or "",
                glossary=_glossary_text(segment.get("source") or "", glossary_terms),
            )
            fidelity_records.append(
                {
                    "window_id": window["id"],
                    "segment_index": segment.get("index"),
                    **result,
                }
            )
            if result.get("error") or not result["faithful"]:
                faithful = False
                break
        if not faithful:
            for index, target in applied["before_targets"].items():
                for segment in chapter.get("segments") or []:
                    if int(segment.get("index", -1)) == index:
                        segment["target"] = target
            reverted_count += 1
            edit_records[-1]["reverted"] = True
            print(f"window {window['id']}: fidelity failed, reverted")
            _append_jsonl(
                progress_path,
                {
                    "window_id": window["id"],
                    "detection": detection,
                    "edit": edit_result,
                    "reverted": True,
                },
            )
            continue
        if not backed_up:
            backup_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(chapter_path, backup_dir / chapter_path.name)
            backed_up = True
        segment_state.save_chapter(chapter_path, chapter)
        applied_count += 1
        edit_records[-1]["applied"] = True
        if applied.get("quote_warnings"):
            quote_warning_count += len(applied["quote_warnings"])
            edit_records[-1]["quote_warnings"] = applied["quote_warnings"]
            print(f"window {window['id']}: quote boundary warning")
        print(f"window {window['id']}: applied")
        _append_jsonl(
            progress_path,
            {
                "window_id": window["id"],
                "detection": detection,
                "edit": edit_result,
                "applied": True,
            },
        )

    after_text = _render_chapter(chapter)
    _write_json(output_dir / "windows.json", {"chapter": chapter_number, "windows": windows})
    _write_json(output_dir / "detection.json", {"chapter": chapter_number, "results": detections})
    _write_json(output_dir / "edits.json", {"chapter": chapter_number, "results": edit_records})
    _write_json(
        output_dir / "fidelity.json", {"chapter": chapter_number, "results": fidelity_records}
    )
    (output_dir / "chapter-before.md").write_text(before_text, encoding="utf-8")
    (output_dir / "chapter-after.md").write_text(after_text, encoding="utf-8")
    (output_dir / "diff.md").write_text(_diff(before_text, after_text), encoding="utf-8")

    summary = [
        "# Readability edit pass",
        "",
        f"- chapter: {chapter_number}",
        f"- apply: {apply}",
        f"- effort: {effort}",
        f"- windows: {len(windows)}",
        f"- not fluent: {sum(1 for item in detections if item.get('verdict') == 'not_fluent')}",
        f"- windows applied: {applied_count}",
        f"- windows reverted by fidelity: {reverted_count}",
        f"- quote-boundary warnings: {quote_warning_count}",
        f"- backup: {backup_dir if backed_up else 'none'}",
        "",
        "| window | detection | edits | applied | reverted |",
        "| ---: | --- | ---: | :---: | :---: |",
    ]
    edits_by_window = {item["window_id"]: item for item in edit_records}
    for detection in detections:
        record = edits_by_window.get(detection["window_id"], {})
        summary.append(
            f"| {detection['window_id']} | {detection.get('verdict') or 'error'} | "
            f"{len(record.get('edits') or [])} | "
            f"{'yes' if record.get('applied') else 'no'} | "
            f"{'yes' if record.get('reverted') else 'no'} |"
        )
    (output_dir / "summary.md").write_text("\n".join(summary) + "\n", encoding="utf-8")
    return {
        "chapter": chapter_number,
        "windows": len(windows),
        "not_fluent": sum(1 for item in detections if item.get("verdict") == "not_fluent"),
        "applied": applied_count,
        "reverted": reverted_count,
        "quote_warnings": quote_warning_count,
        "backup_dir": str(backup_dir) if backed_up else None,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("book_dir", type=Path)
    parser.add_argument("--chapters", default="9")
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    parser.add_argument("--apply", action="store_true", help="write validated edits")
    parser.add_argument(
        "--window-ids",
        default=None,
        help="comma-separated window ids to run (default: all)",
    )
    parser.add_argument("--output-dir", type=Path, default=None)
    book_lock.add_lock_wait_argument(parser)
    args = parser.parse_args(argv)

    book_dir = args.book_dir
    if not book_dir.is_dir():
        raise SystemExit(f"book dir not found: {book_dir}")
    chapters = [
        segment_state.chapter_number(item.strip())
        for item in args.chapters.split(",")
        if item.strip()
    ]
    paths = segment_state.resolve_chapter_paths(book_dir, chapters)
    detection_client = model_api.make_client(
        args.model,
        args.effort,
        args.max_tokens,
        system=rc.SYSTEM,
        usage_log=book_dir / "work_temp" / "readability_usage.jsonl",
        event_log=book_dir / "work_temp" / "retry.jsonl",
    )
    client = model_api.make_client(
        args.model,
        args.effort,
        args.max_tokens,
        system=EDIT_SYSTEM,
        usage_log=book_dir / "work_temp" / "readability_usage.jsonl",
        event_log=book_dir / "work_temp" / "retry.jsonl",
    )
    fidelity_client = model_api.make_client(
        args.model,
        args.effort,
        args.max_tokens,
        system=FIDELITY_SYSTEM,
        usage_log=book_dir / "work_temp" / "readability_usage.jsonl",
        event_log=book_dir / "work_temp" / "retry.jsonl",
    )
    window_ids = None
    if args.window_ids:
        window_ids = {int(item.strip()) for item in args.window_ids.split(",") if item.strip()}
    output_dir = args.output_dir or (book_dir / "work_temp" / "readability" / "pass")
    output_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for path in paths:
        chapter = segment_state.load_chapter(path)
        chapter_dir = output_dir / f"ch-{segment_state.chapter_slug(chapter.get('chapter'))}"
        result = book_lock.run_book(
            book_dir,
            "readability",
            lambda: run_chapter(
                book_dir,
                path,
                detection_client,
                client,
                fidelity_client,
                apply=args.apply,
                effort=args.effort,
                model=args.model,
                output_dir=chapter_dir,
                window_ids=window_ids,
            ),
            exclusive=args.apply,
            wait=args.lock_wait,
        )
        results.append(result)
        print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
