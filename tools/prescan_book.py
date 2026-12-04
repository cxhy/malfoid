"""Per-book prescan: parallel chapter digests, hash caching and book artifacts.

Prescan runs only after the whole book source has been ingested into chapter
state. Chapter digests are generated in parallel, cached by chapter source hash
under ``work_temp/prescan``, and reused without a model call when the chapter is
unchanged. The complete book then yields a style brief, a synopsis and a book
story bible. When a book is finished its story bible is merged into the
series-level ``story_bible.md``.

Preview translation skips prescan: use :func:`should_prescan` with
``preview=True`` and translate from the glossary plus neighbour context instead.
"""

from __future__ import annotations

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from pathlib import Path

import atomic_io
import batch_translate
import book_lock
import book_state
import glossary_render
import profile_rules
import segment_state
from model_client import ask_text

PRESCAN_DIR = "prescan"
DIGESTS_DIR = "digests"
STYLE_BRIEF_FILE = "style_brief.md"
SYNOPSIS_FILE = "book_synopsis.md"
STORY_BIBLE_FILE = "story_bible.md"
CHAPTER_DIGESTS_DIR = "chapter_digests"

DEFAULT_WORKERS = 2

DIGEST_TASK = "TASK: DIGEST"
STYLE_BRIEF_TASK = "TASK: STYLE_BRIEF"
SYNOPSIS_TASK = "TASK: SYNOPSIS"
STORY_BIBLE_TASK = "TASK: STORY_BIBLE"


class PrescanNotReadyError(RuntimeError):
    """Raised when prescan is requested before the whole book source is present."""


class PrescanError(RuntimeError):
    """Raised when the model boundary returns unusable prescan output."""


@dataclass(frozen=True)
class PrescanResult:
    """Paths and digest records produced by one prescan run."""

    digests: list[dict] = field(default_factory=list)
    style_brief: Path | None = None
    synopsis: Path | None = None
    story_bible: Path | None = None
    series_bible: Path | None = None


def prescan_dir(book_dir: Path) -> Path:
    return book_dir / "work_temp" / PRESCAN_DIR


def digests_dir(book_dir: Path) -> Path:
    return prescan_dir(book_dir) / DIGESTS_DIR


def digest_cache_path(book_dir: Path, source_hash: str, identity: str = "") -> Path:
    """Return the digest cache path for one source hash and cache identity."""
    suffix = f"-{identity}" if identity else ""
    return digests_dir(book_dir) / f"{source_hash}{suffix}.md"


def chapter_digest_path(book_dir: Path, number: int | float) -> Path:
    slug = segment_state.chapter_slug(number)
    return prescan_dir(book_dir) / CHAPTER_DIGESTS_DIR / f"ch-{slug}.md"


def style_brief_path(book_dir: Path) -> Path:
    return prescan_dir(book_dir) / STYLE_BRIEF_FILE


def synopsis_path(book_dir: Path) -> Path:
    return prescan_dir(book_dir) / SYNOPSIS_FILE


def story_bible_path(book_dir: Path) -> Path:
    return prescan_dir(book_dir) / STORY_BIBLE_FILE


def _read_meta(book_dir: Path) -> dict:
    path = book_dir / "meta.json"
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _meta_chapter_numbers(meta: dict) -> list[int | float]:
    numbers: list[int | float] = []
    for entry in meta.get("chapters") or []:
        index = entry.get("index")
        if index is None:
            return []
        numbers.append(segment_state.chapter_number(index))
    return sorted(numbers)


def book_source_ready(book_dir: Path) -> bool:
    """Return True when every chapter in the book has chapter state.

    A partially ingested source, or a book whose metadata promises chapters that
    have no state file, is not ready for prescan.
    """
    meta = _read_meta(book_dir)
    if meta.get("source_complete") is not True:
        return False
    numbers = _meta_chapter_numbers(meta)
    if not numbers:
        return False
    if int(meta.get("chapter_count") or 0) != len(numbers):
        return False
    for number in numbers:
        path = segment_state.chapter_path(book_dir, number)
        if not path.is_file():
            return False
        try:
            chapter = segment_state.load_chapter(path)
        except (OSError, ValueError):
            return False
        if not chapter.get("segments"):
            return False
    return True


def should_prescan(book_dir: Path, preview: bool = False) -> bool:
    """Gate prescan on source completeness; preview runs never prescan."""
    if preview:
        return False
    return book_source_ready(book_dir)


def _require_ready(book_dir: Path) -> None:
    if not book_source_ready(book_dir):
        raise PrescanNotReadyError(
            f"book source is incomplete or missing chapter state: {book_dir}"
        )


def chapter_source_text(chapter: dict) -> str:
    return segment_state.chapter_text(chapter)


def chapter_source_hash(chapter: dict) -> str:
    return segment_state.source_hash(chapter_source_text(chapter))


def _cached_digest(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def plan_digests(book_dir: Path, identity: str = "", digest_rules: str = "") -> list[dict]:
    """Plan one digest per chapter and mark cache hits by source hash and identity."""
    _require_ready(book_dir)
    meta = _read_meta(book_dir)
    plan: list[dict] = []
    for number in _meta_chapter_numbers(meta):
        chapter = segment_state.load_chapter(segment_state.chapter_path(book_dir, number))
        source_hash = chapter_source_hash(chapter)
        cache_path = digest_cache_path(book_dir, source_hash, identity)
        chapter_number = segment_state.chapter_number(chapter.get("chapter") or number)
        plan.append(
            {
                "chapter": chapter_number,
                "title": chapter.get("title") or "",
                "source_hash": source_hash,
                "source_text": chapter_source_text(chapter),
                "cache_path": cache_path,
                "chapter_path": chapter_digest_path(book_dir, chapter_number),
                "rules": digest_rules,
                "cached": _cached_digest(cache_path) is not None,
            }
        )
    return plan


def _ask(client: object, prompt: str) -> str:
    try:
        return ask_text(client, prompt)
    except ValueError as exc:
        raise PrescanError(str(exc)) from None


def _digest_prompt(entry: dict) -> str:
    rules = entry.get("rules") or ""
    rules_block = f"{rules}\n\n" if rules else ""
    return (
        f"{DIGEST_TASK}\n"
        "Write a compact digest of this chapter for a translator's book prescan. "
        "Cover plot, character states, setting, recurring terms and tone. "
        "Do not translate or rewrite the chapter.\n"
        f"Chapter: {entry['title']}\n"
        f"Number: {entry['chapter']}\n"
        f"{rules_block}\n"
        f"{entry['source_text']}"
    )


def _generate_digest(client: object, entry: dict) -> tuple[str, str]:
    digest = _ask(client, _digest_prompt(entry))
    cache_path = entry["cache_path"]
    atomic_io.write_text(cache_path, digest + "\n", encoding="utf-8")
    chapter_path = entry.get("chapter_path")
    if chapter_path is not None:
        atomic_io.write_text(chapter_path, digest + "\n", encoding="utf-8")
    return entry["source_hash"], digest


def run_digests(
    book_dir: Path,
    client: object,
    workers: int = DEFAULT_WORKERS,
    *,
    identity: str = "",
    digest_rules: str = "",
) -> list[dict]:
    """Generate or reuse chapter digests, returning them in chapter order."""
    if workers < 1:
        raise ValueError("workers must be at least 1")
    entries = plan_digests(book_dir, identity, digest_rules)

    pending: dict[str, dict] = {}
    for entry in entries:
        if entry["cached"]:
            entry["digest"] = _cached_digest(entry["cache_path"]) or ""
            entry["generated"] = False
            chapter_path = entry.get("chapter_path")
            if chapter_path is not None:
                atomic_io.write_text(chapter_path, entry["digest"] + "\n", encoding="utf-8")
        elif entry["source_hash"] not in pending:
            pending[entry["source_hash"]] = entry

    generated: dict[str, str] = {}
    if pending:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(_generate_digest, client, entry): source_hash
                for source_hash, entry in pending.items()
            }
            for future in as_completed(futures):
                source_hash, digest = future.result()
                generated[source_hash] = digest

    for entry in entries:
        if not entry["cached"]:
            entry["digest"] = generated[entry["source_hash"]]
            entry["generated"] = True
    return entries


def _digest_context(digests: list[dict]) -> str:
    parts = []
    for entry in digests:
        parts.append(f"## Chapter {entry['chapter']}: {entry['title']}\n\n{entry['digest']}")
    return "\n\n".join(parts)


def _book_title(book_dir: Path) -> str:
    return str(_read_meta(book_dir).get("title") or book_dir.name)


def _write_artifact(path: Path, title: str, body: str) -> Path:
    atomic_io.write_text(path, f"# {title}\n\n{body.strip()}\n", encoding="utf-8")
    return path


def _source_corpus(book_dir: Path) -> str:
    meta = _read_meta(book_dir)
    parts: list[str] = []
    for number in _meta_chapter_numbers(meta):
        chapter = segment_state.load_chapter(segment_state.chapter_path(book_dir, number))
        parts.append(chapter_source_text(chapter))
    return "\n".join(parts)


def _recurring_glossary_text(book_dir: Path) -> str:
    """Render glossary terms that occur at least twice in the book source.

    One-off names are skipped so they do not consume the bible prompt budget.
    """
    terms = book_state.load_context_terms(book_dir)
    if not terms:
        return ""
    corpus = _source_corpus(book_dir)
    lines: list[str] = []
    for term in terms:
        if batch_translate.term_occurrence_count(term, corpus) < 2:
            continue
        line = glossary_render.term_line(term)
        if line:
            lines.append(line)
        if len(lines) >= 120:
            break
    return "\n".join(lines)


def _merge_context(context: str) -> str:
    return f"Use this complete book digest as the only source:\n\n{context}"


def _ask_cached(client: object, cache_path: Path, prompt: str) -> str:
    if cache_path.is_file():
        cached = cache_path.read_text(encoding="utf-8").strip()
        if cached:
            return cached
    text = _ask(client, prompt)
    atomic_io.write_text(cache_path, text + "\n", encoding="utf-8")
    return text


PRESCAN_CACHE_VERSION = 2


def prescan_identity(
    book_dir: Path,
    base: str = "",
    digest_rules: str = "",
    bible_rules: str = "",
    glossary_text: str = "",
) -> str:
    """Bind cached prescan work to the prompt, profile, glossary and model identity."""
    manifest = profile_rules.load_profile(work_dir=book_dir)
    payload = [
        PRESCAN_CACHE_VERSION,
        manifest.get("id"),
        manifest.get("version"),
        base,
        segment_state.source_hash(digest_rules),
        segment_state.source_hash(bible_rules),
        segment_state.source_hash(glossary_text),
    ]
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def run_prescan(
    book_dir: Path,
    client: object,
    workers: int = DEFAULT_WORKERS,
    series_root: Path | None = None,
    cache_identity: str = "",
) -> PrescanResult:
    """Build digests, style brief, synopsis and book bible for a complete book.

    ``cache_identity`` is the caller-supplied model/effort identity. It is
    combined with the profile version and rule text, so a prompt or model change
    does not reuse stale artifacts.

    When ``series_root`` is given the finished book bible is merged into the
    series-level bible immediately.
    """
    _require_ready(book_dir)
    book_state.sync_glossary(book_dir)
    digest_rules = profile_rules.section("prescan_digest", work_dir=book_dir)
    bible_rules = profile_rules.section("story_bible", work_dir=book_dir)
    digest_identity = prescan_identity(book_dir, cache_identity, digest_rules)
    glossary_text = _recurring_glossary_text(book_dir)
    artifact_identity = prescan_identity(
        book_dir, cache_identity, digest_rules, bible_rules, glossary_text
    )
    digests = run_digests(
        book_dir, client, workers=workers, identity=digest_identity, digest_rules=digest_rules
    )
    context = _digest_context(digests)
    title = _book_title(book_dir)
    context_hash = segment_state.source_hash(context)
    cache_dir = prescan_dir(book_dir) / "cache"
    suffix = f"-{artifact_identity}"

    style = _ask_cached(
        client,
        cache_dir / f"{context_hash}{suffix}-style.md",
        f"{STYLE_BRIEF_TASK}\n"
        "Describe the book's style for a translator: register, rhythm, "
        "sentence length, dialogue habits, recurring imagery and tone.\n\n"
        f"{_merge_context(context)}",
    )
    synopsis = _ask_cached(
        client,
        cache_dir / f"{context_hash}{suffix}-synopsis.md",
        f"{SYNOPSIS_TASK}\n"
        "Write a book synopsis for a translator: plot order, turning points, "
        "ending state and relationships. Do not import canon events.\n\n"
        f"{_merge_context(context)}",
    )
    glossary_block = (
        f"Glossary (canonical names, use these targets):\n{glossary_text}\n\n"
        if glossary_text
        else ""
    )
    bible = _ask_cached(
        client,
        cache_dir / f"{context_hash}{suffix}-bible.md",
        f"{STORY_BIBLE_TASK}\n"
        "Write a book story bible for a translator: characters, names, pronouns, "
        "settings, timeline, AU rules and canon divergences.\n\n"
        f"{bible_rules}\n\n"
        f"{glossary_block}"
        f"{_merge_context(context)}",
    )

    result = PrescanResult(
        digests=digests,
        style_brief=_write_artifact(style_brief_path(book_dir), f"Style brief: {title}", style),
        synopsis=_write_artifact(synopsis_path(book_dir), f"Synopsis: {title}", synopsis),
        story_bible=_write_artifact(story_bible_path(book_dir), f"Story bible: {title}", bible),
    )
    if series_root is None:
        candidate = book_dir.parent.parent
        if book_state.is_series_root(candidate):
            series_root = candidate
    if series_root is not None:
        result = replace(result, series_bible=merge_story_bible(series_root, book_dir))
    return result


def _bible_markers(book_dir: Path) -> tuple[str, str]:
    slug = book_dir.name
    start = f"<!-- {slug}:start -->"
    end = f"<!-- {slug}:end -->"
    return start, end


def merge_story_bible(series_root: Path, book_dir: Path) -> Path:
    """Merge one book's story bible into the series bible, replacing its section."""
    bible_path = story_bible_path(book_dir)
    if not bible_path.is_file():
        raise FileNotFoundError(f"book story bible not found: {bible_path}")
    if not book_state.is_series_root(series_root):
        raise FileNotFoundError(f"not a series root: {series_root}")

    series_path = series_root / book_state.SERIES_BIBLE
    existing = (
        series_path.read_text(encoding="utf-8")
        if series_path.is_file()
        else "# Series story bible\n"
    )
    start, end = _bible_markers(book_dir)
    body = bible_path.read_text(encoding="utf-8").strip()
    block = f"{start}\n{body}\n{end}"
    pattern = re.compile(re.escape(start) + r".*?" + re.escape(end), re.DOTALL)
    if pattern.search(existing):
        merged = pattern.sub(lambda _match: block, existing, count=1)
    else:
        merged = existing.rstrip() + "\n\n" + block
    if not merged.endswith("\n"):
        merged += "\n"
    atomic_io.write_text(series_path, merged, encoding="utf-8")
    return series_path


def main() -> None:
    import argparse
    import os

    ap = argparse.ArgumentParser(description="Run v2 per-book prescan.")
    ap.add_argument("book_dir", type=Path)
    ap.add_argument("--series-root", type=Path, default=None)
    ap.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    ap.add_argument(
        "--model",
        default=os.environ.get("MALFOID_MODEL", "DeepSeek-V4.1-Flash-1017-TensorFold-Zig"),
    )
    ap.add_argument("--effort", default="none")
    ap.add_argument("--max-tokens", type=int, default=32768)
    book_lock.add_lock_wait_argument(ap)
    args = ap.parse_args()

    from model_api import make_client

    client = make_client(args.model, args.effort, args.max_tokens)
    series_root = args.series_root
    if series_root is None:
        candidate = args.book_dir.parent.parent
        if book_state.is_series_root(candidate):
            series_root = candidate

    def action():
        return run_prescan(
            args.book_dir,
            client,
            workers=args.workers,
            series_root=series_root,
            cache_identity=f"{args.model}|{args.effort}|{args.max_tokens}",
        )

    if series_root is not None:
        result = book_lock.run_book_series(
            args.book_dir, series_root, "prescan", action, wait=args.lock_wait
        )
    else:
        result = book_lock.run_book(args.book_dir, "prescan", action, wait=args.lock_wait)
    print(
        json.dumps(
            {
                "digests": len(result.digests),
                "style_brief": str(result.style_brief) if result.style_brief else None,
                "synopsis": str(result.synopsis) if result.synopsis else None,
                "story_bible": str(result.story_bible) if result.story_bible else None,
                "series_bible": str(result.series_bible) if result.series_bible else None,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
