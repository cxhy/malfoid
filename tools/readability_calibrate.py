#!/usr/bin/env python3
"""Read-only readability calibration for the final pre-delivery pass.

This tool builds reader-facing paragraph windows from translated chapter state,
runs a target-only fluency detection over selected windows, and writes reports
under ``work_temp/readability/calibration``. It never edits chapter state.

Usage:
    .venv/bin/python tools/readability_calibrate.py works/<series>/books/book-02 \
        --chapters 9 --list-only
    .venv/bin/python tools/readability_calibrate.py works/<series>/books/book-02 \
        --chapters 9 --known-phrase "我的家已经变成一场阴谋" --controls 7 \
        --effort medium
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import Any

import book_lock
import json_repair
import model_api
import segment_state
from model_client import call_client

TARGET_CHARS = 600
HARD_MAX_CHARS = 1000
DIALOGUE_TARGET_CHARS = 800
DIALOGUE_HARD_MAX_CHARS = 1200
NORMAL_MAX_PARAGRAPHS = 12
DIALOGUE_MAX_PARAGRAPHS = 15
CONTEXT_BEFORE = 1
CONTEXT_AFTER = 1
DIALOGUE_CONTEXT_BEFORE = 2
DIALOGUE_CONTEXT_AFTER = 1
MAX_PROTOCOL_RETRIES = 2
DEFAULT_MAX_TOKENS = 8192
DEFAULT_MODEL = os.environ.get("MALFOID_MODEL", "DeepSeek-V4.1-Flash-1017-TensorFold-Zig")

SYSTEM = "你是一位只读中文小说的读者。你只判断中文是否通顺，不改写、不翻译、不解释设定。"

_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)
_CHINESE_SENTENCE_RE = re.compile(r"[^。！？…]*[。！？…]+[”’]?")


class DetectionProtocolError(ValueError):
    """Raised when a readability detection response is unusable."""


def _split_paragraphs(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]


def _paragraph_from_group(group: list[dict[str, Any]], paragraph: str) -> dict[str, Any]:
    """Locate a rendered paragraph in one segment target when possible.

    A repaired paragraph may merge several source lines that still live in the
    same segment target. Exact matching is tried first; then non-empty lines and Chinese sentence units
    is located so a merged paragraph can still report its owning segment.
    """
    for segment in group:
        target = segment.get("target") or ""
        start = target.find(paragraph)
        if start >= 0:
            return {
                "text": paragraph,
                "segment_index": int(segment.get("index", -1)),
                "segment_start": start,
                "segment_end": start + len(paragraph),
                "cross_segment": False,
            }
    unit_candidates = [
        [line for line in paragraph.splitlines() if line.strip()],
        [unit for unit in _CHINESE_SENTENCE_RE.findall(paragraph) if unit.strip()],
    ]
    for units in unit_candidates:
        if len(units) <= 1:
            continue
        locations: list[tuple[dict[str, Any], int]] = []
        for unit in units:
            located = None
            for segment in group:
                target = segment.get("target") or ""
                position = target.find(unit)
                if position >= 0:
                    located = (segment, position)
                    break
            if located is None:
                locations = []
                break
            locations.append(located)
        if locations and len({id(segment) for segment, _ in locations}) == 1:
            segment = locations[0][0]
            start = min(position for _, position in locations)
            end = max(position + len(unit) for unit, (_, position) in zip(units, locations))
            return {
                "text": paragraph,
                "segment_index": int(segment.get("index", -1)),
                "segment_start": start,
                "segment_end": end,
                "cross_segment": False,
            }
    first = group[0]
    return {
        "text": paragraph,
        "segment_index": int(first.get("index", -1)),
        "segment_start": None,
        "segment_end": None,
        "cross_segment": True,
    }


def _flush_group(group: list[dict[str, Any]], items: list[dict[str, Any]]) -> None:
    if not group:
        return
    text = ""
    source = ""
    for segment in group:
        target = segment.get("target") or ""
        segment_source = segment.get("source") or ""
        if text and source.endswith("\n") and not text.endswith("\n"):
            text += "\n"
        text += target
        source += segment_source

    # Match render_markdown's repair and line-break normalization for text blocks.
    try:
        text = segment_state.repair_block_text(source, text)
    except ValueError:
        pass
    text = segment_state._normalize_translated_line_breaks(source, text)
    for paragraph in _split_paragraphs(text):
        items.append({"kind": "paragraph", **_paragraph_from_group(group, paragraph)})


def build_paragraph_items(chapter: dict[str, Any]) -> list[dict[str, Any]]:
    """Return a chapter's reader-facing paragraph stream plus hard boundaries."""
    items: list[dict[str, Any]] = []
    group: list[dict[str, Any]] = []
    for segment in chapter.get("segments") or []:
        kind = segment.get("kind")
        if kind == "text":
            if segment.get("cont") and group:
                group.append(segment)
            else:
                _flush_group(group, items)
                group = [segment]
            continue
        _flush_group(group, items)
        group = []
        if kind in ("heading", "separator"):
            items.append({"kind": "boundary", "boundary": kind, "segment": segment})
    _flush_group(group, items)
    return items


def _quoted(text: str) -> bool:
    return "“" in text or "”" in text


def _dialogue(texts: list[str]) -> bool:
    if not texts:
        return False
    quoted = sum(1 for text in texts if _quoted(text))
    return texts[0].lstrip().startswith("“") or quoted * 2 >= len(texts)


def _window_context(
    items: list[dict[str, Any]], start: int, end: int, before: int, after: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    prior: list[dict[str, Any]] = []
    position = start - 1
    while position >= 0 and len(prior) < before:
        item = items[position]
        if item.get("kind") != "paragraph":
            break
        prior.append(item)
        position -= 1
    following: list[dict[str, Any]] = []
    position = end + 1
    while position < len(items) and len(following) < after:
        item = items[position]
        if item.get("kind") != "paragraph":
            break
        following.append(item)
        position += 1
    return list(reversed(prior)), following


def build_windows(
    items: list[dict[str, Any]],
    *,
    target_chars: int = TARGET_CHARS,
    hard_max_chars: int = HARD_MAX_CHARS,
    dialogue_target_chars: int = DIALOGUE_TARGET_CHARS,
    dialogue_hard_max_chars: int = DIALOGUE_HARD_MAX_CHARS,
    normal_max_paragraphs: int = NORMAL_MAX_PARAGRAPHS,
    dialogue_max_paragraphs: int = DIALOGUE_MAX_PARAGRAPHS,
) -> list[dict[str, Any]]:
    """Pack paragraph items into non-overlapping reader windows.

    A separator or heading is a hard boundary. Dialogue-heavy windows use a
    larger character and paragraph budget so an exchange is not cut in half.
    """
    windows: list[dict[str, Any]] = []
    current: list[dict[str, Any]] = []
    start_index = 0

    def flush() -> None:
        nonlocal current, start_index
        if not current:
            return
        texts = [item["text"] for item in current]
        dialogue = _dialogue(texts)
        before = DIALOGUE_CONTEXT_BEFORE if dialogue else CONTEXT_BEFORE
        after = DIALOGUE_CONTEXT_AFTER if dialogue else CONTEXT_AFTER
        context_before, context_after = _window_context(
            items, start_index, start_index + len(current) - 1, before, after
        )
        windows.append(
            {
                "id": len(windows) + 1,
                "dialogue": dialogue,
                "chars": sum(len(text) for text in texts),
                "paragraphs": current,
                "context_before": context_before,
                "context_after": context_after,
                "start_item": start_index,
                "end_item": start_index + len(current) - 1,
            }
        )
        current = []

    for position, item in enumerate(items):
        if item.get("kind") != "paragraph":
            flush()
            continue
        if not current:
            current = [item]
            start_index = position
            continue
        texts = [entry["text"] for entry in current]
        candidate_texts = texts + [item["text"]]
        dialogue = _dialogue(candidate_texts)
        target = dialogue_target_chars if dialogue else target_chars
        hard_max = dialogue_hard_max_chars if dialogue else hard_max_chars
        max_paragraphs = dialogue_max_paragraphs if dialogue else normal_max_paragraphs
        used = sum(len(text) for text in texts)
        new_used = used + len(item["text"])
        quote_continuation = texts[-1].rstrip().endswith("“") or item["text"].lstrip().startswith(
            "”"
        )
        keep_short = used < target and new_used <= hard_max
        keep_dialogue = (
            dialogue
            and _dialogue(texts)
            and _quoted(item["text"])
            and len(current) < max_paragraphs
            and new_used <= hard_max
        )
        if len(current) < max_paragraphs and (keep_short or keep_dialogue or quote_continuation):
            current.append(item)
        else:
            flush()
            current = [item]
            start_index = position
    flush()
    return windows


def _numbered_paragraphs(items: list[dict[str, Any]]) -> list[str]:
    return [f"[{number}] {item['text']}" for number, item in enumerate(items, 1)]


def build_detection_prompt(window: dict[str, Any]) -> str:
    """Build a target-only fluency prompt; no English source is supplied."""
    lines = [
        "你是一位第一次阅读这段中文小说的挑剔读者，没有看过英文原文。",
        "只判断 WINDOW 里的中文是否通顺。不要评价文采、风格、是否优美，也不要改写。",
        "只有出现以下情况才判为 not_fluent：读者会把意思理解成另一个东西；"
        "读者必须回读才能确定谁做了什么；句子在中文里明显不成立，"
        "需要脑补一个词才能读下去。只是不够漂亮的措辞，判为 fluent。",
        "只认这些症状：搭配不成立、指代不明、句法断裂、语域明显不符、"
        "词义过泛导致误解、英文式隐喻直译。",
        "特别注意主谓/动宾搭配和英文式隐喻直译；能猜到意思不等于通顺，"
        "但不要因为措辞可以更自然就判为 not_fluent。",
        "不要因为你知道原文意思就判为通顺。",
        "",
        "CONTEXT BEFORE（只读，不判断）:",
        *_numbered_paragraphs(window.get("context_before") or []),
        "",
        "WINDOW:",
        *_numbered_paragraphs(window.get("paragraphs") or []),
        "",
        "CONTEXT AFTER（只读，不判断）:",
        *_numbered_paragraphs(window.get("context_after") or []),
        "",
        "只输出 JSON，不要写其他内容：",
        '{"verdict": "fluent" 或 "not_fluent", "issues": [{"paragraph": 1, "symptom": "...", "excerpt": "...", "explanation": "..."}]}',
        "not_fluent 必须至少有一条 issue；fluent 的 issues 必须为空数组。",
    ]
    return "\n".join(lines)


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
    return json_repair.repair_json(stripped, return_objects=True, skip_json_loads=True)


def parse_detection(text: str) -> dict[str, Any]:
    payload = _parse_json(text)
    if not isinstance(payload, dict):
        raise DetectionProtocolError("detection output is not a JSON object")
    verdict = payload.get("verdict")
    if verdict not in ("fluent", "not_fluent"):
        raise DetectionProtocolError('verdict must be "fluent" or "not_fluent"')
    issues = payload.get("issues")
    if not isinstance(issues, list):
        raise DetectionProtocolError("issues must be an array")
    if verdict == "fluent" and issues:
        raise DetectionProtocolError("fluent response must have no issues")
    if verdict == "not_fluent" and not issues:
        raise DetectionProtocolError("not_fluent response must have at least one issue")
    normalized: list[dict[str, Any]] = []
    for issue in issues:
        if not isinstance(issue, dict):
            raise DetectionProtocolError("each issue must be an object")
        paragraph = issue.get("paragraph")
        if not isinstance(paragraph, int) or paragraph < 1:
            raise DetectionProtocolError("issue paragraph must be a positive integer")
        symptom = issue.get("symptom")
        excerpt = issue.get("excerpt")
        explanation = issue.get("explanation")
        if not isinstance(symptom, str) or not symptom.strip():
            raise DetectionProtocolError("issue symptom must be a non-empty string")
        if not isinstance(excerpt, str) or not excerpt.strip():
            raise DetectionProtocolError("issue excerpt must be a non-empty string")
        if not isinstance(explanation, str) or not explanation.strip():
            raise DetectionProtocolError("issue explanation must be a non-empty string")
        normalized.append(
            {
                "paragraph": paragraph,
                "symptom": symptom.strip(),
                "excerpt": excerpt.strip(),
                "explanation": explanation.strip(),
            }
        )
    return {"verdict": verdict, "issues": normalized}


def detect_window(
    client: Any,
    window: dict[str, Any],
    *,
    retries: int = MAX_PROTOCOL_RETRIES,
) -> dict[str, Any]:
    prompt = build_detection_prompt(window)
    last_error = ""
    trace = ""
    for _attempt in range(retries + 1):
        try:
            trace = str(call_client(client, prompt)).strip()
            payload = parse_detection(trace)
            return {
                "window_id": window["id"],
                "verdict": payload["verdict"],
                "issues": payload["issues"],
                "error": None,
            }
        except (DetectionProtocolError, ValueError, TypeError) as exc:
            last_error = str(exc)
    return {
        "window_id": window["id"],
        "verdict": None,
        "issues": [],
        "error": last_error,
        "trace": trace,
    }


def _selected_windows(
    windows: list[dict[str, Any]],
    *,
    window_ids: list[int] | None = None,
    known_phrase: str | None = None,
    controls: int = 0,
) -> list[dict[str, Any]]:
    if window_ids:
        wanted = set(window_ids)
        return [window for window in windows if window["id"] in wanted]
    if not known_phrase:
        return windows
    selected = [
        window
        for window in windows
        if any(known_phrase in paragraph["text"] for paragraph in window["paragraphs"])
    ]
    if controls <= 0:
        return selected
    selected_ids = {window["id"] for window in selected}
    remaining = [window for window in windows if window["id"] not in selected_ids]
    if not remaining:
        return selected
    controls = min(controls, len(remaining))
    step = max(1, len(remaining) // controls)
    for number in range(controls):
        selected.append(remaining[min(number * step, len(remaining) - 1)])
    # Keep window order and remove duplicates.
    seen: set[int] = set()
    ordered: list[dict[str, Any]] = []
    for window in windows:
        if window["id"] in selected_ids or window in selected:
            if window["id"] not in seen:
                seen.add(window["id"])
                ordered.append(window)
    return ordered


def _window_for_report(window: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": window["id"],
        "dialogue": window["dialogue"],
        "chars": window["chars"],
        "start_item": window["start_item"],
        "end_item": window["end_item"],
        "paragraphs": window["paragraphs"],
        "context_before": window["context_before"],
        "context_after": window["context_after"],
    }


def _summary_markdown(results: list[dict[str, Any]], windows: dict[int, dict[str, Any]]) -> str:
    lines = [
        "# Readability calibration",
        "",
        f"- windows checked: {len(results)}",
        f"- fluent: {sum(1 for result in results if result.get('verdict') == 'fluent')}",
        f"- not fluent: {sum(1 for result in results if result.get('verdict') == 'not_fluent')}",
        f"- protocol failures: {sum(1 for result in results if result.get('error'))}",
        "",
        "| window | chars | dialogue | verdict | issues |",
        "| ---: | ---: | :---: | --- | --- |",
    ]
    for result in results:
        window = windows.get(result["window_id"], {})
        issues = "; ".join(
            f"{issue['symptom']}: {issue['excerpt']}" for issue in result.get("issues") or []
        )
        verdict = result.get("verdict") or f"error: {result.get('error')}"
        lines.append(
            f"| {result['window_id']} | {window.get('chars', 0)} | "
            f"{'yes' if window.get('dialogue') else 'no'} | {verdict} | {issues} |"
        )
    return "\n".join(lines) + "\n"


def _parse_chapters(value: str | None) -> list[int | float] | None:
    if not value:
        return None
    chapters = [
        segment_state.chapter_number(item.strip()) for item in value.split(",") if item.strip()
    ]
    if not chapters:
        raise argparse.ArgumentTypeError("chapter selection is empty")
    return chapters


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("book_dir", type=Path)
    parser.add_argument("--chapters", default="9", help="comma-separated chapter numbers")
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    parser.add_argument("--window-ids", default=None, help="comma-separated window ids")
    parser.add_argument("--known-phrase", default=None)
    parser.add_argument("--controls", type=int, default=0)
    parser.add_argument("--list-only", action="store_true")
    parser.add_argument("--target-chars", type=int, default=TARGET_CHARS)
    parser.add_argument("--hard-max-chars", type=int, default=HARD_MAX_CHARS)
    parser.add_argument("--dialogue-target-chars", type=int, default=DIALOGUE_TARGET_CHARS)
    parser.add_argument("--dialogue-hard-max-chars", type=int, default=DIALOGUE_HARD_MAX_CHARS)
    parser.add_argument("--output-dir", type=Path, default=None)
    book_lock.add_lock_wait_argument(parser)
    args = parser.parse_args(argv)

    book_dir = args.book_dir
    if not book_dir.is_dir():
        raise SystemExit(f"book dir not found: {book_dir}")
    chapters = _parse_chapters(args.chapters)
    try:
        paths = segment_state.resolve_chapter_paths(book_dir, chapters)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc

    output_dir = args.output_dir or (book_dir / "work_temp" / "readability" / "calibration")
    output_dir.mkdir(parents=True, exist_ok=True)

    windows: list[dict[str, Any]] = []
    for path in paths:
        chapter = segment_state.load_chapter(path)
        items = build_paragraph_items(chapter)
        chapter_windows = build_windows(
            items,
            target_chars=args.target_chars,
            hard_max_chars=args.hard_max_chars,
            dialogue_target_chars=args.dialogue_target_chars,
            dialogue_hard_max_chars=args.dialogue_hard_max_chars,
        )
        for window in chapter_windows:
            window["chapter"] = chapter.get("chapter")
            window["id"] = len(windows) + 1
            windows.append(window)

    windows_path = output_dir / "windows.json"
    windows_path.write_text(
        json.dumps(
            {
                "book_dir": str(book_dir),
                "chapters": [window["chapter"] for window in windows],
                "window_count": len(windows),
                "windows": [_window_for_report(window) for window in windows],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"windows: {len(windows)} -> {windows_path}")
    if args.list_only:
        return

    window_ids = None
    if args.window_ids:
        window_ids = [int(item.strip()) for item in args.window_ids.split(",") if item.strip()]
    selected = _selected_windows(
        windows,
        window_ids=window_ids,
        known_phrase=args.known_phrase,
        controls=args.controls,
    )
    if not selected:
        raise SystemExit("no windows selected")
    print(f"selected: {len(selected)} windows")

    client = model_api.make_client(
        args.model,
        args.effort,
        args.max_tokens,
        usage_log=output_dir / "usage.jsonl",
        system=SYSTEM,
        event_log=output_dir / "retry.jsonl",
    )
    results: list[dict[str, Any]] = []
    for number, window in enumerate(selected, 1):
        print(f"[{number}/{len(selected)}] window {window['id']} ({window['chars']} chars)")
        result = book_lock.run_book(
            args.book_dir,
            "readability_calibrate",
            lambda: detect_window(client, window),
            exclusive=False,
            wait=args.lock_wait,
        )
        results.append(result)
        if result.get("error"):
            trace_dir = output_dir / "traces"
            trace_dir.mkdir(parents=True, exist_ok=True)
            trace_path = trace_dir / f"window-{window['id']}.txt"
            trace_path.write_text(result.get("trace") or "", encoding="utf-8")
            print(f"  error: {result['error']} -> {trace_path}")
        else:
            print(f"  {result['verdict']} ({len(result['issues'])} issues)")

    results_path = output_dir / "results.json"
    results_path.write_text(
        json.dumps(
            {
                "book_dir": str(book_dir),
                "effort": args.effort,
                "model": args.model,
                "selected_window_ids": [window["id"] for window in selected],
                "results": results,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    by_id = {window["id"]: window for window in windows}
    summary_path = output_dir / "summary.md"
    summary_path.write_text(_summary_markdown(results, by_id), encoding="utf-8")
    print(f"results: {results_path}")
    print(f"summary: {summary_path}")


if __name__ == "__main__":
    main()
