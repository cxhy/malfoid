"""Source ingestion, segment state and Markdown rendering (pipeline v2).

A source file becomes chapters of segments. Every heading starts a chapter; blank
lines separate paragraphs; single internal newlines stay inside a paragraph; a
standalone ``---`` line is a hard scene boundary and becomes a separator segment.
Chapter state lives in one JSON document per chapter; Markdown is rendered from
that state.

Text segments larger than the per-segment budget are split first at line boundaries
and then at sentence boundaries, so a chunk never starts or ends mid-dialogue when
the source has line breaks. Each part keeps its own source hash; all parts carry
the logical source hash and logical index, and continuation parts are marked
``cont`` and rendered back into a single paragraph.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

import atomic_io
from token_budget import estimate_tokens

CHAPTERS_DIR = "chapters"
DEFAULT_SEGMENT_TOKEN_BUDGET = 800
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
_WATTPAD_MARKER_RE = re.compile(r"^\s*===\s*(.*?)\s*===\s*$")
_CHAPTER_MARKER_RE = re.compile(
    r"^\s*(?:ch(?:apter)?s?)\s*(\d+(?:\.\d+)?)(.*)$",
    re.IGNORECASE,
)
_MARKER_TITLE_PREFIXES = (":", ".", "-", "–", "—", "+")
_PARENTHETICAL_TITLE_RE = re.compile(r"^\([^)]*\)$")
_CHAPTER_RANGE_RE = re.compile(
    r"(?:ch(?:apter)?s?)\s*(\d+(?:\.\d+)?)(?:\s*[-–—]\s*(\d+(?:\.\d+)?))?",
    re.IGNORECASE,
)
_BOOK_LABEL_RE = re.compile(r"^\s*book\s+\d+\s*$", re.IGNORECASE)
_SCENE_SEPARATOR_RE = re.compile(r"^\s*---\s*$")
_SENTENCE_END_RE = re.compile(r"""[.!?]+["'”’)\]]*(?=\s|$)""")
_WORD_BEFORE_RE = re.compile(r"([A-Za-z]+)$")
_ABBREVIATIONS = frozenset({"mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc"})


def source_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def chapter_number(value: int | float | str) -> int | float:
    """Normalize a chapter number, keeping sub-chapters as decimals (23.5)."""
    number = float(value)
    return int(number) if number.is_integer() else number


def chapter_slug(value: int | float | str) -> str:
    """Filesystem-safe chapter key: ``05`` for integers, ``23.5`` for decimals."""
    number = chapter_number(value)
    if isinstance(number, int):
        return f"{number:02d}"
    return f"{number:g}"


def _parse_heading(line: str) -> tuple[int, str] | None:
    m = _MD_HEADING_RE.match(line)
    if m:
        return len(m.group(1)), m.group(2).strip()
    m = _WATTPAD_MARKER_RE.match(line)
    if m:
        return 1, m.group(1).strip()
    return None


def _parse_chapter_marker(line: str) -> tuple[int | float, str] | None:
    """Recognise serialized markers such as ``Ch 6``, ``Ch 23.5`` or ``Ch 9 (Combination)``.

    A marker is a short chapter label: after the number comes either nothing, a
    title separator (``:``, ``.``, ``-``, ``+``) or a parenthetical tag. Prose
    lines that merely start with ``Ch 30 ...`` are not chapter markers.
    """
    m = _CHAPTER_MARKER_RE.match(line)
    if not m:
        return None
    rest = m.group(2).strip()
    if rest:
        if rest[0] in _MARKER_TITLE_PREFIXES:
            pass
        elif not _PARENTHETICAL_TITLE_RE.match(rest):
            return None
    return chapter_number(m.group(1)), line.strip()


def _chapter_range_start(text: str) -> int | float | None:
    """Return the first chapter number from a serialized segment title."""
    m = _CHAPTER_RANGE_RE.search(text)
    return chapter_number(m.group(1)) if m else None


def _shift_marker_title(title: str, number: int | float) -> str:
    """Renumber a bare chapter marker while leaving custom titles untouched."""
    m = re.fullmatch(r"\s*(Ch|Chapter)\s*\d+(?:\.\d+)?\s*", title, re.IGNORECASE)
    if not m:
        return title
    prefix = m.group(1)
    if prefix.islower():
        prefix = prefix.capitalize()
    return f"{prefix} {number:g}" if isinstance(number, float) else f"{prefix} {number}"


def _is_sentence_end(text: str, match: re.Match[str]) -> bool:
    """Reject common abbreviations and initials as false sentence endings."""
    if match.group(0)[0] != ".":
        return True
    word = _WORD_BEFORE_RE.search(text[: match.start()])
    if word:
        token = word.group(1)
        if token.lower() in _ABBREVIATIONS or (len(token) == 1 and token.isupper()):
            return False
    return True


def _sentence_units(text: str) -> list[str]:
    """Split text into sentence units whose concatenation equals the input."""
    units: list[str] = []
    start = 0
    for match in _SENTENCE_END_RE.finditer(text):
        if not _is_sentence_end(text, match):
            continue
        end = match.end()
        while end < len(text) and text[end].isspace():
            end += 1
        if end == match.end():
            continue
        units.append(text[start:end])
        start = end
    if start < len(text):
        units.append(text[start:])
    return units or [text]


def _text_units(text: str) -> list[str]:
    """Split text at line boundaries, then at sentence boundaries within a line.

    Concatenating the units reproduces the input exactly. A single oversized
    sentence stays whole.
    """
    units: list[str] = []
    for line in text.splitlines(keepends=True):
        units.extend(_sentence_units(line))
    return units or [text]


def _split_text(text: str, max_segment_tokens: int) -> list[str]:
    """Pack line/sentence units greedily; an oversized single sentence stays whole."""
    parts: list[str] = []
    current = ""
    for unit in _text_units(text):
        if current and estimate_tokens(current + unit) > max_segment_tokens:
            parts.append(current)
            current = unit
        else:
            current += unit
    if current:
        parts.append(current)
    return parts or [text]


def split_long_segment(
    segment: dict, max_segment_tokens: int = DEFAULT_SEGMENT_TOKEN_BUDGET
) -> list[dict]:
    """Split one oversized text segment at line, then sentence, boundaries.

    Heading and separator segments, segments within the budget and existing
    continuation parts are returned unchanged. A single sentence longer than the
    budget has no boundary to split at, so it stays whole. Each part has its own
    source hash; all parts carry ``logical_source_hash`` and ``logical_index``,
    and continuation parts are marked ``cont``.
    """
    text = segment.get("source") or ""
    if segment.get("kind") != "text" or segment.get("cont"):
        return [segment]
    if estimate_tokens(text) <= max_segment_tokens:
        return [segment]
    parts_text = _split_text(text, max_segment_tokens)
    if len(parts_text) <= 1:
        return [segment]

    logical_hash = (
        segment.get("logical_source_hash") or segment.get("source_hash") or source_hash(text)
    )
    logical_index = int(segment.get("logical_index", segment.get("index", 0)))
    parts: list[dict] = []
    for number, part_text in enumerate(parts_text):
        part = {
            "index": int(segment.get("index", 0)) + number,
            "kind": "text",
            "source": part_text,
            "source_hash": source_hash(part_text),
            "target": segment.get("target") if number == 0 else None,
            "logical_index": logical_index,
            "logical_source_hash": logical_hash,
            "part_number": number,
        }
        if number > 0:
            part["cont"] = True
        parts.append(part)
    return parts


def split_segments(
    segments: list[dict], max_segment_tokens: int = DEFAULT_SEGMENT_TOKEN_BUDGET
) -> list[dict]:
    """Apply the per-segment budget, preserving unsplit segment shape."""
    result: list[dict] = []
    for segment in segments:
        parts = split_long_segment(segment, max_segment_tokens)
        if len(parts) == 1:
            part = dict(parts[0])
            part["index"] = len(result)
            result.append(part)
            continue
        for part in parts:
            part = dict(part)
            part["index"] = len(result)
            result.append(part)
    return result


def assign_source_offsets(chapter: dict) -> None:
    """Record each segment's span in the normalized chapter source text.

    Offsets are relative to ``chapter_text(chapter)``, not the original file:
    logical blocks are joined with ``\n\n`` and continuation parts are adjacent.
    They let coverage checks and future re-segmentation locate source spans.
    """
    offset = 0
    previous_kind: str | None = None
    for position, segment in enumerate(chapter.get("segments") or []):
        text = segment.get("source") or ""
        if position and not (segment.get("cont") and previous_kind == "text"):
            offset += 2
        segment["source_start"] = offset
        segment["source_end"] = offset + len(text)
        offset += len(text)
        previous_kind = segment.get("kind")


def _segment(index: int, kind: str, text: str, level: int | None = None) -> dict:
    segment = {
        "index": index,
        "kind": kind,
        "source": text,
        "source_hash": source_hash(text),
        "target": None,
    }
    if level is not None:
        segment["level"] = level
    return segment


def _separator_segment(index: int) -> dict:
    return {
        "index": index,
        "kind": "separator",
        "source": "---",
        "source_hash": source_hash("---"),
        "target": "---",
    }


def _new_chapter(title: str, level: int | None, segments: list[dict] | None = None) -> dict:
    return {
        "chapter": 0,
        "title": title,
        "heading_level": level,
        "segments": segments or [],
    }


def parse_source(
    text: str,
    fallback_title: str = "untitled",
    max_segment_tokens: int | None = DEFAULT_SEGMENT_TOKEN_BUDGET,
) -> list[dict]:
    """Parse plain text or Markdown into chapters of segments."""
    lines = text.splitlines()
    first = next((i for i, line in enumerate(lines) if line.strip()), None)
    if first is not None and lines[first].strip() == "---":
        closing = next((i for i in range(first + 1, len(lines)) if lines[i].strip() == "---"), None)
        if closing is not None:
            lines = lines[closing + 1 :]
    while lines and not lines[0].strip():
        lines = lines[1:]
    chapters: list[dict] = []
    current: dict | None = None
    para: list[str] = []

    def flush_para() -> None:
        nonlocal para
        if current is None:
            para = []
            return
        if para:
            body = "\n".join(para).strip()
            if body:
                current["segments"].append(_segment(len(current["segments"]), "text", body))
            para = []

    def append_separator() -> None:
        nonlocal current
        if current is None:
            start_chapter(fallback_title, None)
        flush_para()
        current["segments"].append(_separator_segment(len(current["segments"])))

    def start_chapter(title: str, level: int | None, segments: list[dict] | None = None) -> None:
        nonlocal current
        flush_para()
        current = _new_chapter(title, level, segments)
        current["chapter"] = len(chapters) + 1
        chapters.append(current)

    for line in lines:
        found = _parse_heading(line)
        if found:
            level, title = found
            start_chapter(title, level, [_segment(0, "heading", title, level)])
            continue
        if current is None:
            start_chapter(fallback_title, None)
        if _SCENE_SEPARATOR_RE.match(line):
            append_separator()
            continue
        if line.strip() == "":
            flush_para()
        else:
            para.append(line)
    flush_para()
    if not chapters:
        start_chapter(fallback_title, None)
    if max_segment_tokens is not None:
        for chapter in chapters:
            chapter["segments"] = split_segments(chapter["segments"], max_segment_tokens)
    for chapter in chapters:
        assign_source_offsets(chapter)
    return chapters


def read_source(
    path: Path, max_segment_tokens: int | None = DEFAULT_SEGMENT_TOKEN_BUDGET
) -> list[dict]:
    return parse_source(path.read_text(encoding="utf-8"), path.stem, max_segment_tokens)


def chapter_path(book_dir: Path, number: int | float) -> Path:
    return book_dir / "source" / CHAPTERS_DIR / f"ch-{chapter_slug(number)}.json"


def save_chapter(path: Path, chapter: dict) -> Path:
    atomic_io.write_text(
        path, json.dumps(chapter, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return path


def load_chapter(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _segment_text(segment: dict, translated: bool) -> str:
    if translated:
        target = segment.get("target")
        if isinstance(target, str) and target.strip():
            return target
    return segment.get("source") or ""


def logical_blocks(chapter: dict, translated: bool = False) -> list[dict]:
    """Collapse continuation parts into logical blocks (heading or text).

    Source mode is the default. ``translated=True`` renders targets instead and
    falls back to source text for a segment that has no target yet. Each block
    keeps its source text so rendering can preserve source paragraph boundaries.
    """
    blocks: list[dict] = []
    for segment in chapter.get("segments") or []:
        text = _segment_text(segment, translated)
        source = segment.get("source") or ""
        if segment.get("cont") and blocks and blocks[-1]["kind"] == "text":
            # A split at a source line boundary must stay a line boundary in the
            # target even when the model dropped the trailing newline.
            if blocks[-1]["source"].endswith("\n") and not blocks[-1]["text"].endswith("\n"):
                blocks[-1]["text"] += "\n"
            blocks[-1]["text"] += text
            blocks[-1]["source"] += source
        else:
            blocks.append(
                {
                    "kind": segment.get("kind"),
                    "level": segment.get("level"),
                    "text": text,
                    "source": source,
                }
            )
    return blocks


def _normalize_translated_line_breaks(source: str, target: str) -> str:
    """Turn source line breaks into Markdown paragraph breaks when needed.

    Some sources use one newline per paragraph instead of a blank line. In that
    case a translated target that keeps single newlines would render as one
    giant Markdown paragraph. When the source has several non-empty lines and no
    blank-line paragraph breaks, promote single newlines between target lines to
    blank lines. Sources that already use blank lines are left untouched.
    """
    if "\n\n" in source:
        return target
    source_lines = [line for line in source.splitlines() if line.strip()]
    if len(source_lines) < 2:
        return target
    lines = target.splitlines()
    normalized: list[str] = []
    for index, line in enumerate(lines):
        normalized.append(line)
        if not line.strip():
            continue
        if index + 1 < len(lines) and lines[index + 1].strip():
            normalized.append("")
    return "\n".join(normalized)


def _paragraph_blocks(text: str) -> list[str]:
    return [block for block in re.split(r"\n\s*\n", text) if block.strip()]


_SEPARATOR_RE = re.compile(r"^\s*(?:[—－-]{2,}|—)\s*$")
_SOURCE_SENTENCE_END_RE = re.compile(r"""[.!?…。！？]+["'”’)\]]*\s*$""")


def _is_separator_block(block: str) -> bool:
    return bool(_SEPARATOR_RE.match(block))


def _ends_sentence(line: str) -> bool:
    return bool(_SOURCE_SENTENCE_END_RE.search(line.strip()))


def _starts_continuation(line: str) -> bool:
    first = line.lstrip()[:1]
    return bool(first and first.islower())


def _source_units(text: str) -> list[str]:
    return [text_value for _kind, text_value in _source_units_with_kind(text)]


def source_paragraph_count(text: str) -> int:
    """Count source paragraphs, excluding scene separator lines."""
    return len([unit for unit in _source_units(text) if not _is_separator_block(unit)])


def _target_units(source: str, target: str) -> list[str]:
    return _paragraph_blocks(_normalize_translated_line_breaks(source, target))


def translated_paragraph_count(source: str, target: str) -> int:
    """Count target paragraphs after delivery normalization, excluding separators."""
    return len([unit for unit in _target_units(source, target) if not _is_separator_block(unit)])


def source_separator_count(text: str) -> int:
    return len([unit for unit in _source_units(text) if _is_separator_block(unit)])


def translated_separator_count(source: str, target: str) -> int:
    return len([unit for unit in _target_units(source, target) if _is_separator_block(unit)])


_SOURCE_SENTENCE_RE = re.compile(r"""[.!?…]+["'”’)\]]*(?=\s|$)""")
_TARGET_SENTENCE_RE = re.compile(r"[。！？…]+[”’）]*")
_SOURCE_ELLIPSIS_RE = re.compile(r"(?:\s*\.\s*){3,}")


def _source_sentence_counts(paragraphs: list[str]) -> list[int]:
    counts: list[int] = []
    for paragraph in paragraphs:
        normalized = _SOURCE_ELLIPSIS_RE.sub(". ", paragraph)
        counts.append(len(_SOURCE_SENTENCE_RE.findall(normalized)) or 1)
    return counts


def _target_sentence_counts(paragraphs: list[str]) -> list[int]:
    return [len(_TARGET_SENTENCE_RE.findall(paragraph)) or 1 for paragraph in paragraphs]


def _target_sentence_units(text: str) -> list[str]:
    units: list[str] = []
    start = 0
    for match in _TARGET_SENTENCE_RE.finditer(text):
        end = match.end()
        units.append(text[start:end])
        start = end
    if start < len(text):
        units.append(text[start:])
    return units or [text]


_PARAGRAPH_CHANGE_PENALTY = 1.5
_MAX_PARAGRAPH_BLOCK = 6
_PARAGRAPH_SENTENCE_TOLERANCE = 4


def _allocate_sentence_counts(source_counts: list[int], total: int) -> list[int]:
    count = len(source_counts)
    if total < count:
        raise ValueError(f"need at least {count} target sentences, found {total}")
    source_total = sum(source_counts)
    allocation = [max(1, round(value * total / source_total)) for value in source_counts]
    difference = total - sum(allocation)
    order = sorted(range(count), key=lambda index: allocation[index], reverse=True)
    index = 0
    while difference > 0:
        allocation[order[index % count]] += 1
        difference -= 1
        index += 1
    while difference < 0:
        candidate = order[index % count]
        if allocation[candidate] > 1:
            allocation[candidate] -= 1
            difference += 1
        index += 1
    return allocation


def _align_paragraph_blocks(
    source_paragraphs: list[str], target_paragraphs: list[str]
) -> list[tuple[int, int, int, int]]:
    """Align source paragraphs to target paragraphs as contiguous blocks.

    A block may cover one source paragraph and several target paragraphs (merge),
    or several source paragraphs and one target paragraph (split). Cost uses the
    block's own sentence totals plus a per-extra-paragraph penalty, so an already
    matching 1:1 paragraph is not redistributed by a block-wide sentence deficit.
    """
    source_counts = _source_sentence_counts(source_paragraphs)
    target_counts = _target_sentence_counts(target_paragraphs)
    source_lengths = [len(paragraph) for paragraph in source_paragraphs]
    target_lengths = [len(paragraph) for paragraph in target_paragraphs]
    source_total = len(source_counts)
    target_total = len(target_counts)
    if source_total == 0 or target_total == 0:
        raise ValueError("cannot align empty paragraphs")
    source_prefix = [0]
    for count in source_counts:
        source_prefix.append(source_prefix[-1] + count)
    target_prefix = [0]
    for count in target_counts:
        target_prefix.append(target_prefix[-1] + count)
    source_length_prefix = [0]
    for length in source_lengths:
        source_length_prefix.append(source_length_prefix[-1] + length)
    target_length_prefix = [0]
    for length in target_lengths:
        target_length_prefix.append(target_length_prefix[-1] + length)
    length_scale = sum(target_lengths) / sum(source_lengths) if sum(source_lengths) else 1.0
    infinity = float("inf")
    cost = [[infinity] * (target_total + 1) for _ in range(source_total + 1)]
    previous: list[list[tuple[int, int, int, int] | None]] = [
        [None] * (target_total + 1) for _ in range(source_total + 1)
    ]
    cost[0][0] = 0.0
    for source_end in range(1, source_total + 1):
        for target_end in range(1, target_total + 1):
            for source_size in range(1, min(_MAX_PARAGRAPH_BLOCK, source_end) + 1):
                source_start = source_end - source_size
                for target_size in range(1, min(_MAX_PARAGRAPH_BLOCK, target_end) + 1):
                    target_start = target_end - target_size
                    base = cost[source_start][target_start]
                    if base == infinity:
                        continue
                    source_sentences = source_prefix[source_end] - source_prefix[source_start]
                    target_sentences = target_prefix[target_end] - target_prefix[target_start]
                    source_chars = (
                        source_length_prefix[source_end] - source_length_prefix[source_start]
                    )
                    target_chars = (
                        target_length_prefix[target_end] - target_length_prefix[target_start]
                    )
                    if source_size > target_size and target_sentences < source_size:
                        continue
                    penalty = (
                        _PARAGRAPH_CHANGE_PENALTY
                        * source_sentences
                        * ((source_size - 1) + (target_size - 1))
                    )
                    expected_source_chars = target_chars / length_scale
                    length_cost = (
                        (source_chars - expected_source_chars) / max(20.0, float(source_chars))
                    ) ** 2 * 20.0
                    bonus = (
                        2.0
                        if source_sentences == target_sentences
                        and (source_size != 1 or target_size != 1)
                        else 0.0
                    )
                    candidate = (
                        base
                        + (source_sentences - target_sentences) ** 2
                        + length_cost
                        + penalty
                        - bonus
                    )
                    if candidate < cost[source_end][target_end]:
                        cost[source_end][target_end] = candidate
                        previous[source_end][target_end] = (
                            source_start,
                            target_start,
                            source_size,
                            target_size,
                        )
    if cost[source_total][target_total] == infinity:
        raise ValueError("cannot align source and target paragraphs")
    blocks: list[tuple[int, int, int, int]] = []
    source_end = source_total
    target_end = target_total
    while source_end or target_end:
        step = previous[source_end][target_end]
        if step is None:
            raise ValueError("cannot reconstruct paragraph alignment")
        source_start, target_start, source_size, target_size = step
        blocks.append((source_start, source_end, target_start, target_end))
        source_end, target_end = source_start, target_start
    blocks.reverse()
    return blocks


def _source_chunks(
    units: list[tuple[str, str]],
) -> tuple[list[list[str]], list[str]]:
    chunks: list[list[str]] = []
    separators: list[str] = []
    current: list[str] = []
    for kind, text in units:
        if kind == "separator":
            chunks.append(current)
            current = []
            separators.append(text)
        else:
            current.append(text)
    chunks.append(current)
    return chunks, separators


def _target_chunks(
    lines: list[str],
) -> tuple[list[list[str]], list[str]]:
    chunks: list[list[str]] = []
    separators: list[str] = []
    current: list[str] = []
    for line in lines:
        value = line.strip()
        if _is_separator_block(value):
            chunks.append(current)
            current = []
            separators.append(value)
        else:
            current.append(value)
    chunks.append(current)
    return chunks, separators


def _align_chunk_ranges(
    source_chunks: list[list[str]], target_chunks: list[list[str]]
) -> list[tuple[int, int, int, int]]:
    source_total = len(source_chunks)
    target_total = len(target_chunks)
    if source_total == target_total:
        return [(index, index + 1, index, index + 1) for index in range(source_total)]
    source_sentences = [sum(_source_sentence_counts(chunk)) for chunk in source_chunks]
    target_sentences = [sum(_target_sentence_counts(chunk)) for chunk in target_chunks]
    source_prefix = [0]
    for count in source_sentences:
        source_prefix.append(source_prefix[-1] + count)
    target_prefix = [0]
    for count in target_sentences:
        target_prefix.append(target_prefix[-1] + count)
    infinity = float("inf")
    cost = [[infinity] * (target_total + 1) for _ in range(source_total + 1)]
    previous: list[list[tuple[int, int] | None]] = [
        [None] * (target_total + 1) for _ in range(source_total + 1)
    ]
    cost[0][0] = 0.0
    max_block = 4
    for source_end in range(1, source_total + 1):
        for target_end in range(1, target_total + 1):
            for source_size in range(1, min(max_block, source_end) + 1):
                source_start = source_end - source_size
                for target_size in range(1, min(max_block, target_end) + 1):
                    target_start = target_end - target_size
                    base = cost[source_start][target_start]
                    if base == infinity:
                        continue
                    source_count = source_prefix[source_end] - source_prefix[source_start]
                    target_count = target_prefix[target_end] - target_prefix[target_start]
                    penalty = 3.0 * ((source_size - 1) + (target_size - 1))
                    candidate = base + (source_count - target_count) ** 2 + penalty
                    if candidate < cost[source_end][target_end]:
                        cost[source_end][target_end] = candidate
                        previous[source_end][target_end] = (source_start, target_start)
    if cost[source_total][target_total] == infinity:
        return [(0, source_total, 0, target_total)]
    ranges: list[tuple[int, int, int, int]] = []
    source_end = source_total
    target_end = target_total
    while source_end or target_end:
        step = previous[source_end][target_end]
        if step is None:
            return [(0, source_total, 0, target_total)]
        source_start, target_start = step
        ranges.append((source_start, source_end, target_start, target_end))
        source_end, target_end = source_start, target_start
    ranges.reverse()
    return ranges


def _repair_paragraphs_proportional(
    source_paragraphs: list[str], target_paragraphs: list[str]
) -> tuple[list[str], list[dict], bool]:
    source_counts = _source_sentence_counts(source_paragraphs)
    target_units: list[str] = []
    for paragraph in target_paragraphs:
        target_units.extend(_target_sentence_units(paragraph))
    allocation = _allocate_sentence_counts(source_counts, len(target_units))
    repaired: list[str] = []
    details: list[dict] = []
    position = 0
    for index, count in enumerate(allocation):
        repaired.append("".join(target_units[position : position + count]).strip())
        details.append(
            {
                "source_paragraph": index,
                "source_sentences": source_counts[index],
                "target_sentences": count,
                "expected_sentences": source_counts[index],
            }
        )
        position += count
    return repaired, details, True


def _repair_paragraph_list(
    source_paragraphs: list[str], target_paragraphs: list[str]
) -> tuple[list[str], list[dict], bool]:
    source_counts = _source_sentence_counts(source_paragraphs)
    target_counts = _target_sentence_counts(target_paragraphs)
    blocks = _align_paragraph_blocks(source_paragraphs, target_paragraphs)
    repaired: list[str] = []
    details: list[dict] = []
    changed = False
    for source_start, source_end, target_start, target_end in blocks:
        source_size = source_end - source_start
        target_size = target_end - target_start
        if source_size == target_size:
            repaired.extend(target_paragraphs[target_start:target_end])
            for offset in range(source_size):
                details.append(
                    {
                        "source_paragraph": source_start + offset,
                        "source_sentences": source_counts[source_start + offset],
                        "target_sentences": target_counts[target_start + offset],
                        "expected_sentences": source_counts[source_start + offset],
                    }
                )
            continue
        changed = True
        target_units: list[str] = []
        for index in range(target_start, target_end):
            target_units.extend(_target_sentence_units(target_paragraphs[index]))
        allocation = _allocate_sentence_counts(
            source_counts[source_start:source_end], len(target_units)
        )
        position = 0
        for offset, count in enumerate(allocation):
            repaired.append("".join(target_units[position : position + count]).strip())
            details.append(
                {
                    "source_paragraph": source_start + offset,
                    "source_sentences": source_counts[source_start + offset],
                    "target_sentences": count,
                    "expected_sentences": source_counts[source_start + offset],
                }
            )
            position += count
    return repaired, details, changed


def _repair_block_report(source: str, target: str) -> tuple[str, list[dict], bool]:
    source_units = _source_units_with_kind(source)
    source_chunks, source_separators = _source_chunks(source_units)
    target_lines = [line for line in target.splitlines() if line.strip()]
    target_chunks, target_separators = _target_chunks(target_lines)
    if not source_chunks or not target_chunks:
        return target, [], False
    chunk_ranges = _align_chunk_ranges(source_chunks, target_chunks)
    chunk_repaired: list[list[str]] = [[] for _ in source_chunks]
    details: list[dict] = []
    changed = len(source_separators) != len(target_separators)
    for source_start, source_end, target_start, target_end in chunk_ranges:
        if source_start != target_start or source_end != target_end:
            changed = True
        source_paragraphs = [
            paragraph for chunk in source_chunks[source_start:source_end] for paragraph in chunk
        ]
        target_paragraphs = [
            paragraph for chunk in target_chunks[target_start:target_end] for paragraph in chunk
        ]
        if not source_paragraphs:
            continue
        if not target_paragraphs:
            raise ValueError("source chunk has no target paragraphs")
        if abs(len(source_paragraphs) - len(target_paragraphs)) <= 10:
            try:
                repaired, block_details, block_changed = _repair_paragraph_list(
                    source_paragraphs, target_paragraphs
                )
            except ValueError:
                if len(source_paragraphs) > len(target_paragraphs):
                    # Source line breaks may be <br> continuations that the
                    # translation legitimately joined into one paragraph.
                    return target, [], False
                raise
        else:
            repaired, block_details, block_changed = _repair_paragraphs_proportional(
                source_paragraphs, target_paragraphs
            )
        changed = changed or block_changed
        details.extend(block_details)
        offset = 0
        for chunk_index in range(source_start, source_end):
            chunk_size = len(source_chunks[chunk_index])
            chunk_repaired[chunk_index] = repaired[offset : offset + chunk_size]
            offset += chunk_size
    rebuilt: list[str] = []
    for chunk_index, paragraphs in enumerate(chunk_repaired):
        rebuilt.extend(paragraphs)
        if chunk_index < len(source_separators):
            rebuilt.append(source_separators[chunk_index])
    return "\n\n".join(rebuilt), details, changed


def repair_block_text(source: str, target: str) -> str:
    """Rebuild target paragraph/separator boundaries from the source structure.

    Only line breaks and separators are inserted; the target wording is unchanged.
    Raises ``ValueError`` when the target cannot be aligned to the source.
    """
    repaired, _details, _changed = _repair_block_report(source, target)
    return repaired


def _source_units_with_kind(text: str) -> list[tuple[str, str]]:
    units: list[tuple[str, str]] = []
    if "\n\n" in text:
        for block in _paragraph_blocks(text):
            value = block.strip()
            units.append(("separator" if _is_separator_block(value) else "paragraph", value))
        return units
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    current = ""
    for index, value in enumerate(lines):
        if _is_separator_block(value):
            if current:
                units.append(("paragraph", current.strip()))
                current = ""
            units.append(("separator", value))
            continue
        current = f"{current} {value}".strip() if current else value
        next_value = lines[index + 1] if index + 1 < len(lines) else ""
        if _ends_sentence(value) or not next_value or _is_separator_block(next_value):
            units.append(("paragraph", current.strip()))
            current = ""
    if current:
        units.append(("paragraph", current.strip()))
    return units


def paragraph_structure_issues(chapter: dict) -> list[dict]:
    """Report text blocks whose delivered paragraph boundaries need repair.

    A block is repairable when the source/target paragraph alignment succeeds and
    each repaired paragraph's sentence count stays close to its source paragraph.
    A repair that changes boundaries is reported as a warning; an alignment that
    cannot be repaired is an error.
    """
    issues: list[dict] = []
    for position, block in enumerate(logical_blocks(chapter, translated=True)):
        if block["kind"] != "text":
            continue
        source = block.get("source") or ""
        target = block.get("text") or ""
        if not source.strip() or not target.strip():
            continue
        expected = source_paragraph_count(source)
        actual = translated_paragraph_count(source, target)
        expected_separators = source_separator_count(source)
        actual_separators = translated_separator_count(source, target)
        repairable = False
        repair_error = ""
        changed = False
        try:
            _repaired, details, changed = _repair_block_report(source, target)
            deviated = [
                detail
                for detail in details
                if abs(detail["target_sentences"] - detail["source_sentences"])
                > max(
                    _PARAGRAPH_SENTENCE_TOLERANCE,
                    round(detail["source_sentences"] * 0.75),
                )
            ]
            if deviated:
                detail = deviated[0]
                raise ValueError(
                    "repaired paragraph sentence distribution is misaligned: "
                    f"source {detail['source_sentences']}, "
                    f"target {detail['target_sentences']}"
                )
            repairable = True
        except ValueError as exc:
            repair_error = str(exc)
        if (
            repairable
            and not changed
            and expected == actual
            and expected_separators == actual_separators
        ):
            continue
        issues.append(
            {
                "block": position,
                "source_paragraphs": expected,
                "target_paragraphs": actual,
                "source_separators": expected_separators,
                "target_separators": actual_separators,
                "repairable": repairable,
                "repair_error": repair_error,
            }
        )
    return issues


_CHAPTER_TITLE_RE = re.compile(
    r"^\s*(?:ch(?:apter)?s?)\s*(\d+(?:\.\d+)?(?:\s*[-–—+]\s*\d+(?:\.\d+)?)*)"
    r"\s*(?:\(.*\))?\s*$",
    re.IGNORECASE,
)
# Some serialized titles carry a work prefix, e.g. "Love at Second Sight Chapter 3".
_CHAPTER_TITLE_SUFFIX_RE = re.compile(
    r"\bch(?:apter)?s?\s*(\d+(?:\.\d+)?(?:\s*[-–—+]\s*\d+(?:\.\d+)?)*)"
    r"\s*(?:\(.*\))?\s*$",
    re.IGNORECASE,
)
_INTERLUDE_TITLE_RE = re.compile(r"(?:interlude|间章|插曲)", re.IGNORECASE)
_CHINESE_DIGITS = "零一二三四五六七八九"


def _chinese_integer(number: int) -> str:
    if 0 <= number < 10:
        return _CHINESE_DIGITS[number]
    if 10 <= number < 20:
        return "十" + (_CHINESE_DIGITS[number % 10] if number % 10 else "")
    if 20 <= number < 100:
        return (
            _CHINESE_DIGITS[number // 10]
            + "十"
            + (_CHINESE_DIGITS[number % 10] if number % 10 else "")
        )
    return str(number)


def chinese_number(value: int | float) -> str:
    """Render a chapter number in Chinese, keeping decimals as ``点`` digits."""
    number = float(value)
    if number.is_integer():
        return _chinese_integer(int(number))
    whole, _, fraction = f"{number:g}".partition(".")
    return (
        _chinese_integer(int(whole))
        + "点"
        + "".join(_CHINESE_DIGITS[int(digit)] for digit in fraction)
    )


def chapter_marker_numbers(title: str) -> list[int | float]:
    """Return the chapter numbers explicitly named in a serialized marker."""
    text = str(title or "").strip()
    match = _CHAPTER_TITLE_RE.match(text) or _CHAPTER_TITLE_SUFFIX_RE.search(text)
    if not match:
        return []
    return [chapter_number(value) for value in re.findall(r"\d+(?:\.\d+)?", match.group(1))]


def display_chapter_heading(chapter: dict) -> str | None:
    """Derive a deterministic heading from recorded or serialized chapter numbers.

    Returns ``None`` for custom titles that are not chapter markers, so callers
    keep the translated heading. Interludes keep their own title (``插曲：…``)
    rather than a decimal chapter number. Ranges collapse to first–last
    (``Ch18-19-20`` becomes ``第十八至二十章``).
    """
    title = str(chapter.get("title") or "")
    if _INTERLUDE_TITLE_RE.search(title):
        return None
    numbers: list[int | float] = []
    covered = chapter.get("covered_chapters")
    if isinstance(covered, list):
        for value in covered:
            try:
                numbers.append(chapter_number(value))
            except (TypeError, ValueError):
                continue
    if not numbers:
        numbers = chapter_marker_numbers(str(chapter.get("title") or ""))
    if not numbers:
        return None
    if len(numbers) == 1:
        return f"第{chinese_number(numbers[0])}章"
    return f"第{chinese_number(numbers[0])}至{chinese_number(numbers[-1])}章"


def render_markdown(
    chapter: dict, translated: bool = False, heading_text: str | None = None
) -> str:
    """Render logical blocks, merging continuation parts into one paragraph.

    ``heading_text`` replaces the first heading block only, so delivery can use a
    deterministic chapter heading instead of the model's heading translation.
    """
    parts: list[str] = []
    heading_used = False
    for block in logical_blocks(chapter, translated=translated):
        if block["kind"] == "heading":
            level = int(block.get("level") or chapter.get("heading_level") or 1)
            text = block["text"]
            if heading_text is not None and not heading_used:
                text = heading_text
                heading_used = True
            parts.append(f"{'#' * level} {text}")
        else:
            text = block["text"]
            if translated and block["kind"] == "text":
                source = block.get("source") or ""
                text = repair_block_text(source, text)
                text = _normalize_translated_line_breaks(source, text)
            parts.append(text)
    return "\n\n".join(parts)


def chapter_text(chapter: dict) -> str:
    """Join logical blocks into plain text for digests, hashes and meta records."""
    return "\n\n".join(block["text"] for block in logical_blocks(chapter))


def verify_round_trip(
    chapter: dict, max_segment_tokens: int | None = DEFAULT_SEGMENT_TOKEN_BUDGET
) -> bool:
    """Render one chapter and parse it back; compare logical structure and text."""
    rendered = render_markdown(chapter)
    parsed = parse_source(rendered, chapter.get("title") or "untitled", max_segment_tokens)
    if len(parsed) != 1:
        return False
    got = parsed[0]
    if got.get("title") != chapter.get("title"):
        return False
    left = [(b["kind"], b["level"], b["text"]) for b in logical_blocks(chapter)]
    right = [(b["kind"], b["level"], b["text"]) for b in logical_blocks(got)]
    return left == right


def carry_targets(old_chapter: dict, new_chapter: dict) -> int:
    """Copy targets for segments whose source text is byte-for-byte unchanged.

    Source hashes are content-addressed, so an author revision only loses the
    targets of paragraphs that actually changed. Duplicate paragraphs are matched
    in order and never reused twice.
    """
    buckets: dict[str, list[dict]] = {}
    for segment in old_chapter.get("segments") or []:
        target = segment.get("target")
        if not isinstance(target, str) or not target.strip():
            continue
        key = segment.get("source_hash")
        if key:
            buckets.setdefault(key, []).append(segment)

    carried = 0
    for segment in new_chapter.get("segments") or []:
        candidates = buckets.get(segment.get("source_hash"))
        if not candidates:
            continue
        for position, old in enumerate(candidates):
            if old.get("source") == segment.get("source") and old.get("kind") == segment.get(
                "kind"
            ):
                segment["target"] = old["target"]
                candidates.pop(position)
                carried += 1
                break
    return carried


def _archive_chapter(book_dir: Path, timestamp: str, path: Path) -> None:
    archive = book_dir / "archive" / timestamp / CHAPTERS_DIR
    archive.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, archive / path.name)


def _chapter_sort_key(path: Path) -> float:
    m = re.search(r"(\d+(?:\.\d+)?)$", path.stem)
    return float(m.group(1)) if m else 0.0


def resolve_chapter_paths(book_dir: Path, chapters: list[int | float] | None = None) -> list[Path]:
    """Return chapter state paths for a selection, or all when ``chapters`` is None.

    An explicitly empty selection and unknown chapter numbers raise ``ValueError``
    so a typo or empty shell variable cannot silently become "no work" or "whole
    book". ``chapters=None`` keeps the whole-book behavior.
    """
    chapters_dir = Path(book_dir) / "source" / CHAPTERS_DIR
    paths = sorted(chapters_dir.glob("ch-*.json"), key=_chapter_sort_key)
    if chapters is None:
        return paths
    wanted = sorted({chapter_number(value) for value in chapters})
    if not wanted:
        raise ValueError("chapter selection is empty")
    by_number = {chapter_number(path.stem.split("-")[-1]): path for path in paths}
    missing = [value for value in wanted if value not in by_number]
    if missing:
        raise ValueError(f"chapter state not found: {missing}")
    return [by_number[value] for value in wanted]


def render_book(
    book_dir: Path,
    translated: bool = False,
    chapters: list[int | float] | None = None,
) -> str:
    """Render a book in source mode, or targets with ``translated=True``.

    ``chapters`` limits the render to the selected chapter numbers, so callers
    can deliver one chapter without waiting for the rest of the book. Translated
    delivery derives chapter headings deterministically from the chapter marker
    (number and range), so model heading drift cannot reach the reader-facing
    file. Custom non-marker titles keep their translated heading.
    """
    chapters_dir = book_dir / "source" / CHAPTERS_DIR
    paths = sorted(chapters_dir.glob("ch-*.json"), key=_chapter_sort_key)
    if chapters is not None:
        wanted = {chapter_number(value) for value in chapters}
        paths = [path for path in paths if chapter_number(path.stem.split("-")[-1]) in wanted]
    chapters = [load_chapter(path) for path in paths]
    parts = []
    for chapter in chapters:
        heading_text = display_chapter_heading(chapter) if translated else None
        parts.append(render_markdown(chapter, translated=translated, heading_text=heading_text))
    return "\n\n".join(parts)


def _chapter_record(chapter: dict) -> dict:
    text = chapter_text(chapter)
    blocks = logical_blocks(chapter)
    index = chapter_number(chapter.get("chapter") or 0)
    covered = chapter.get("covered_chapters")
    if not isinstance(covered, list) or not covered:
        covered = chapter_marker_numbers(str(chapter.get("title") or "")) or [index]
    return {
        "index": index,
        "title": chapter.get("title") or "",
        "covered_chapters": [chapter_number(value) for value in covered],
        "source_hash": source_hash(text),
        "paragraph_count": sum(1 for block in blocks if block["kind"] == "text"),
        "segment_count": len(chapter.get("segments") or []),
        "words": len(re.findall(r"[A-Za-z']+", text)),
        "chars": len(text),
    }


def _parse_serialized_source(
    text: str,
    fallback_title: str,
    max_segment_tokens: int | None,
    chapter_offset: int,
    chapter_start: int,
) -> list[dict]:
    """Parse a source that may contain several serialized chapter markers."""
    lines = text.splitlines()
    markers = [
        (index, marker)
        for index, line in enumerate(lines)
        if (marker := _parse_chapter_marker(line)) is not None
    ]
    if not markers:
        chapters = parse_source(text, fallback_title, max_segment_tokens)
        for position, chapter in enumerate(chapters):
            chapter["chapter"] = chapter_start + position
        return chapters

    segment_title = ""
    for line in lines[: markers[0][0]]:
        m = _WATTPAD_MARKER_RE.match(line)
        if m:
            segment_title = m.group(1).strip()
            break
    range_start = _chapter_range_start(segment_title)
    first_marker = markers[0][1][0]
    if range_start is not None:
        inferred_start = range_start + chapter_offset
    else:
        inferred_start = max(first_marker - 1 + chapter_offset, chapter_start)

    chapters: list[dict] = []
    current: dict | None = None
    para: list[str] = []

    def flush_para() -> None:
        nonlocal para
        if current is None:
            para = []
            return
        if para:
            body = "\n".join(para).strip()
            if body:
                current["segments"].append(_segment(len(current["segments"]), "text", body))
            para = []

    def append_separator() -> None:
        if current is None:
            return
        flush_para()
        current["segments"].append(_separator_segment(len(current["segments"])))

    def start_chapter(number: int | float, title: str) -> None:
        nonlocal current
        flush_para()
        current = _new_chapter(title, 1, [_segment(0, "heading", title, 1)])
        current["chapter"] = number
        covered = chapter_marker_numbers(title)
        current["covered_chapters"] = covered or [number]
        chapters.append(current)

    for line in lines:
        marker = _parse_chapter_marker(line)
        if marker is not None:
            number, title = marker
            shifted = number + chapter_offset
            start_chapter(shifted, _shift_marker_title(title, shifted))
            continue
        if _WATTPAD_MARKER_RE.match(line):
            flush_para()
            continue
        if _SCENE_SEPARATOR_RE.match(line):
            append_separator()
            continue
        if current is None:
            if line.strip() == "":
                continue
            # A bare "Book 2" line before the first chapter marker is a book
            # label, not the opening paragraph of an inferred chapter.
            if _BOOK_LABEL_RE.match(line):
                continue
            inferred_label = (
                f"Ch {inferred_start:g}"
                if isinstance(inferred_start, float)
                else f"Ch {inferred_start}"
            )
            start_chapter(inferred_start, inferred_label)
        if line.strip() == "":
            flush_para()
        else:
            para.append(line)
    flush_para()

    if max_segment_tokens is not None:
        for chapter in chapters:
            chapter["segments"] = split_segments(chapter["segments"], max_segment_tokens)
    for chapter in chapters:
        assign_source_offsets(chapter)
    return chapters


def ingest_sources(
    book_dir: Path,
    source_paths: list[Path],
    chapter_offset: int = 0,
    max_segment_tokens: int | None = DEFAULT_SEGMENT_TOKEN_BUDGET,
    complete: bool = False,
) -> list[Path]:
    """Ingest several serialized source files into one continuous book.

    Chapter markers in the source are authoritative and ``chapter_offset`` shifts
    them into the book's numbering. Sources without markers continue from the last
    ingested chapter. The completed book is marked with ``source_complete`` so a
    whole-book prescan can run.
    """
    paths = [Path(path) for path in source_paths]
    if not paths:
        raise ValueError("at least one source file is required")

    chapters: list[dict] = []
    next_start = int(chapter_offset) + 1
    for source_path in paths:
        text = source_path.read_text(encoding="utf-8")
        parsed = _parse_serialized_source(
            text,
            source_path.stem,
            max_segment_tokens,
            int(chapter_offset),
            next_start,
        )
        chapters.extend(parsed)
        if parsed:
            next_start = int(max(chapter_number(chapter["chapter"]) for chapter in parsed)) + 1

    numbers = [chapter_number(chapter["chapter"]) for chapter in chapters]
    if len(set(numbers)) != len(numbers):
        raise ValueError("duplicate chapter numbers across source files")
    chapters.sort(key=lambda chapter: chapter_number(chapter["chapter"]))

    chapters_dir = book_dir / "source" / CHAPTERS_DIR
    chapters_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    archived = False
    paths_out: list[Path] = []
    for chapter in chapters:
        path = chapter_path(book_dir, chapter_number(chapter["chapter"]))
        if path.is_file():
            old_chapter = load_chapter(path)
            carry_targets(old_chapter, chapter)
            if chapter_text(old_chapter) != chapter_text(chapter):
                _archive_chapter(book_dir, timestamp, path)
                archived = True
        save_chapter(path, chapter)
        paths_out.append(path)

    stale = [path for path in chapters_dir.glob("ch-*.json") if path not in paths_out]
    if stale:
        archive = book_dir / "archive" / timestamp / CHAPTERS_DIR
        archive.mkdir(parents=True, exist_ok=True)
        for path in stale:
            path.replace(archive / path.name)
        archived = True

    source_dir = book_dir / "source"
    source_dir.mkdir(parents=True, exist_ok=True)
    if archived:
        archive_root = book_dir / "archive" / timestamp
        for name in ("meta.json",):
            old = book_dir / name
            if old.is_file():
                shutil.copy2(old, archive_root / name)
        old_work = source_dir / "work.md"
        if old_work.is_file():
            shutil.copy2(old_work, archive_root / "work.md")
    _write_book_state(book_dir, paths, complete=complete, replace_source_files=True)
    return paths_out


def _write_book_state(
    book_dir: Path,
    source_paths: list[Path],
    *,
    complete: bool | None = None,
    replace_source_files: bool = False,
) -> None:
    """Rewrite work.md and meta.json from the chapter files on disk.

    Ingest replaces ``source_files`` with the files it just read; append adds its
    files to the existing list. ``source_complete`` changes only when ``complete``
    is explicitly provided.
    """
    chapters_dir = book_dir / "source" / CHAPTERS_DIR
    all_paths = sorted(chapters_dir.glob("ch-*.json"), key=_chapter_sort_key)
    work_md = "\n\n".join(render_markdown(load_chapter(path)) for path in all_paths) + "\n"
    (book_dir / "source" / "work.md").write_text(work_md, encoding="utf-8")

    meta_path = book_dir / "meta.json"
    if not meta_path.is_file():
        return
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    records = [_chapter_record(load_chapter(path)) for path in all_paths]
    meta["chapters"] = records
    meta["chapter_count"] = len(records)
    meta["word_count"] = sum(record["words"] for record in records)
    if replace_source_files:
        meta["source_files"] = [str(path) for path in source_paths]
        if source_paths:
            meta.setdefault("source_file", str(source_paths[0]))
    else:
        source_files = list(meta.get("source_files") or [])
        for path in source_paths:
            name = str(path)
            if name not in source_files:
                source_files.append(name)
        meta["source_files"] = source_files
        if source_paths:
            meta.setdefault("source_file", str(source_paths[0]))
    if complete is not None:
        meta["source_complete"] = bool(complete)
    atomic_io.write_json(meta_path, meta)


def _has_chapter_boundary(text: str) -> bool:
    """Return True when the source starts with a chapter marker or heading.

    A heading in the middle of a prose chapter is a scene heading, not a chapter
    boundary, so only the leading lines count.
    """
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return False
    candidates = [lines[0]]
    if _BOOK_LABEL_RE.match(lines[0]) and len(lines) > 1:
        candidates.append(lines[1])
    for line in candidates:
        if _parse_chapter_marker(line) is not None or _parse_heading(line) is not None:
            return True
    return False


def append_sources(
    book_dir: Path,
    source_paths: list[Path],
    max_segment_tokens: int | None = DEFAULT_SEGMENT_TOKEN_BUDGET,
    complete: bool | None = None,
) -> list[Path]:
    """Append newly published chapters without touching existing chapter state.

    Existing chapters are never archived or rewritten. Sources without a chapter
    marker get a synthesized ``Chapter N`` heading and continue from the last
    existing chapter. Sources with markers keep their own numbering; a number
    that collides with an existing chapter is rejected. ``complete`` only changes
    ``source_complete`` when explicitly provided.
    """
    paths = [Path(path) for path in source_paths]
    if not paths:
        raise ValueError("at least one source file is required")

    chapters_dir = book_dir / "source" / CHAPTERS_DIR
    existing_paths = sorted(chapters_dir.glob("ch-*.json"), key=_chapter_sort_key)
    existing_numbers = [chapter_number(path.stem.split("-")[-1]) for path in existing_paths]
    next_start = (max(existing_numbers) + 1) if existing_numbers else 1

    new_chapters: list[dict] = []
    for source_path in paths:
        text = source_path.read_text(encoding="utf-8")
        fallback = f"Chapter {next_start:g}"
        if not _has_chapter_boundary(text):
            text = f"# {fallback}\n\n{text}"
        parsed = _parse_serialized_source(
            text,
            fallback,
            max_segment_tokens,
            0,
            next_start,
        )
        new_chapters.extend(parsed)
        if parsed:
            next_start = int(max(chapter_number(chapter["chapter"]) for chapter in parsed)) + 1

    numbers = [chapter_number(chapter["chapter"]) for chapter in new_chapters]
    if len(set(numbers)) != len(numbers):
        raise ValueError("duplicate chapter numbers across appended source files")
    collisions = sorted(set(numbers) & set(existing_numbers))
    if collisions:
        raise ValueError(f"appended chapters collide with existing chapters: {collisions}")

    chapters_dir.mkdir(parents=True, exist_ok=True)
    paths_out: list[Path] = []
    for chapter in sorted(new_chapters, key=lambda item: chapter_number(item["chapter"])):
        path = chapter_path(book_dir, chapter_number(chapter["chapter"]))
        save_chapter(path, chapter)
        paths_out.append(path)

    _write_book_state(book_dir, paths, complete=complete, replace_source_files=False)
    return paths_out


def ingest_source(
    book_dir: Path,
    source_path: Path,
    max_segment_tokens: int | None = DEFAULT_SEGMENT_TOKEN_BUDGET,
) -> list[Path]:
    """Write chapter state, regenerate source/work.md, and refresh book metadata."""
    chapters = read_source(source_path, max_segment_tokens)
    chapters_dir = book_dir / "source" / CHAPTERS_DIR
    chapters_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for chapter in chapters:
        path = chapter_path(book_dir, chapter_number(chapter["chapter"]))
        save_chapter(path, chapter)
        paths.append(path)

    work_md = "\n\n".join(render_markdown(chapter) for chapter in chapters) + "\n"
    (book_dir / "source" / "work.md").write_text(work_md, encoding="utf-8")

    meta_path = book_dir / "meta.json"
    if meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["chapters"] = [_chapter_record(chapter) for chapter in chapters]
        meta["chapter_count"] = len(chapters)
        meta["word_count"] = sum(record["words"] for record in meta["chapters"])
        source_files = list(meta.get("source_files") or [])
        name = str(source_path)
        if name not in source_files:
            source_files.append(name)
        meta["source_files"] = source_files
        meta.setdefault("source_file", name)
        atomic_io.write_json(meta_path, meta)
    return paths
