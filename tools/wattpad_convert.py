#!/usr/bin/env python3
"""Fetch Wattpad parts into chapter-aligned Markdown, with a local cache.

This is a deliberate, manual fetch step: it reads the public story API once,
fetches only the selected part pages, waits between network requests, and reuses
cached HTML on later runs. It does not crawl the story repeatedly.

Usage:
    .venv/bin/python tools/wattpad_convert.py \
        --story-id 418450817 \
        --book 5 --after-chapter 18 \
        --base "downloads/hp-tsundere/derived/by-book/Book 5 - AO3 (Ch .5-18).md" \
        --output "downloads/hp-tsundere/derived/by-book/Book 5 - full.md" \
        --cache-dir downloads/hp-tsundere/cache/418450817 \
        --delay 1.5
"""

from __future__ import annotations

import argparse
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import atomic_io
from bs4 import BeautifulSoup

USER_AGENT = "malfoid-wattpad-convert/1.0"
API = "https://www.wattpad.com/api/v3/stories/{story_id}"
PART = "https://www.wattpad.com/{part_id}"
CHAPTER_RE = re.compile(
    r"ch(?:apter)?s?\s*(\.?\d+(?:\.\d+)?(?:\s*[-–—+]\s*\.?\d+(?:\.\d+)?)*\s*\+?)",
    re.I,
)


class WattpadError(RuntimeError):
    """Raised when the story or a part cannot be fetched or parsed."""


def _get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.read()
        except (urllib.error.URLError, TimeoutError) as error:
            last_error = error
            time.sleep(1.0 * (attempt + 1))
    raise WattpadError(f"fetch failed after retries: {url}: {last_error}")


def story_parts(story_id: str) -> dict[str, Any]:
    data = json.loads(_get(API.format(story_id=story_id)).decode("utf-8"))
    if not isinstance(data, dict) or not data.get("parts"):
        raise WattpadError(f"story has no parts: {story_id}")
    return data


def _part_number(title: str) -> int | None:
    match = re.match(r"\s*Book\s+(\d+)", title, re.I)
    return int(match.group(1)) if match else None


def _chapter_token(value: str) -> str:
    """Normalize a chapter token so a bare ``.5`` becomes ``0.5``."""
    value = value.strip()
    value = re.sub(r"(^|[-–—+])\s*\.(\d)", r"\g<1>0.\g<2>", value)
    return value.replace(" ", "")


def _marker(title: str) -> str:
    match = CHAPTER_RE.search(title)
    if not match:
        return title.strip()
    return "Ch " + _chapter_token(match.group(1))


def _chapter_start(title: str) -> float | None:
    match = CHAPTER_RE.search(title)
    if not match:
        return None
    first = re.match(r"\.?\d+(?:\.\d+)?", match.group(1))
    if not first:
        return None
    return float(_chapter_token(first.group(0)))


def _select_parts(
    parts: list[dict[str, Any]], book: int | None, after_chapter: float | None
) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    for part in parts:
        title = str(part.get("title") or "")
        if book is not None and _part_number(title) != book:
            continue
        chapter = _chapter_start(title)
        if after_chapter is not None and (chapter is None or chapter <= after_chapter):
            continue
        selected.append(part)
    if not selected:
        raise WattpadError("no parts matched the selection")
    return selected


def _text_from_part(html: bytes) -> str:
    soup = BeautifulSoup(html.decode("utf-8", errors="replace"), "html.parser")
    page = soup.select_one("div.page")
    if page is None:
        raise WattpadError("part page has no story content")
    paragraphs: list[str] = []
    for paragraph in page.find_all("p"):
        for br in paragraph.find_all("br"):
            br.replace_with("\n")
        # Concatenate inline nodes without a separator so italics/spans do not
        # inject spaces before punctuation ("Of course</i>," stays "Of course,").
        # Line breaks from <br> are already text nodes after the replacement above.
        text = paragraph.get_text("").strip()
        if not text:
            continue
        if text == "This chapter has not been fully proofread yet.":
            continue
        if len(text) <= 80 and re.match(r"^\s*ch(?:apter)?s?\s*[.\d]", text, re.I):
            continue
        paragraphs.append(text)
    if not paragraphs:
        raise WattpadError("part page has no paragraphs")
    return "\n\n".join(paragraphs)


NEXT_PAGE_RE = re.compile(r'"nextPage"\s*:\s*"(https?://[^"]+)"')


def _next_page(html: bytes) -> str | None:
    """Return the URL of the next page of a long part, if Wattpad paginated it."""
    match = NEXT_PAGE_RE.search(html.decode("utf-8", "replace"))
    return match.group(1) if match else None


def _part_body(part_id: str, cache_dir: Path, delay: float) -> tuple[str, int, int]:
    """Read every page of a part and concatenate them.

    Wattpad splits long parts into pages (``/page/2`` and so on); reading only
    the first page silently drops most of the text. Page 1 uses the plain part
    URL and is cached as ``<id>.html``; later pages are cached as
    ``<id>.p<N>.html``.
    """
    texts: list[str] = []
    fetched = cached = 0
    url: str | None = PART.format(part_id=part_id)
    page_number = 1
    seen: set[str] = set()
    while url is not None and url not in seen:
        seen.add(url)
        if page_number == 1:
            cache_path = cache_dir / f"{part_id}.html"
        else:
            cache_path = cache_dir / f"{part_id}.p{page_number}.html"
        if cache_path.is_file():
            html = cache_path.read_bytes()
            cached += 1
        else:
            html = _get(url)
            cache_path.write_bytes(html)
            fetched += 1
            if delay > 0:
                time.sleep(delay)
        texts.append(_text_from_part(html))
        url = _next_page(html)
        page_number += 1
    return "\n\n".join(text for text in texts if text), fetched, cached


def convert(
    story_id: str,
    *,
    book: int | None,
    after_chapter: float | None,
    base: Path | None,
    output: Path,
    cache_dir: Path,
    delay: float,
) -> dict[str, Any]:
    story = story_parts(story_id)
    selected = _select_parts(story.get("parts") or [], book, after_chapter)
    cache_dir.mkdir(parents=True, exist_ok=True)
    chunks: list[str] = []
    fetched = cached = 0
    for part in selected:
        part_id = str(part.get("id") or "")
        title = str(part.get("title") or "")
        marker = _marker(title)
        body, part_fetched, part_cached = _part_body(part_id, cache_dir, delay)
        fetched += part_fetched
        cached += part_cached
        if body.splitlines()[0].strip() == marker:
            body = "\n".join(body.splitlines()[1:]).lstrip("\n")
        chunks.append(f"{marker}\n\n{body.strip()}")

    prefix = ""
    if base is not None:
        prefix = Path(base).read_text(encoding="utf-8").rstrip() + "\n\n"
    atomic_io.write_text(output, prefix + "\n\n".join(chunks) + "\n", encoding="utf-8")
    return {
        "story_id": story_id,
        "parts": [
            {"id": str(part.get("id") or ""), "title": part.get("title")} for part in selected
        ],
        "fetched": fetched,
        "cached": cached,
        "output": str(output),
    }


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--story-id", required=True)
    ap.add_argument("--book", type=int, default=None)
    ap.add_argument("--after-chapter", type=float, default=None)
    ap.add_argument("--base", type=Path, default=None)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument("--cache-dir", type=Path, required=True)
    ap.add_argument("--delay", type=float, default=1.5, help="seconds between network fetches")
    args = ap.parse_args()

    result = convert(
        args.story_id,
        book=args.book,
        after_chapter=args.after_chapter,
        base=args.base,
        output=args.output,
        cache_dir=args.cache_dir,
        delay=args.delay,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
