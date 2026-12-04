#!/usr/bin/env python3
"""Create an immutable download snapshot for a series.

Full downloads are kept under ``downloads/<series-id>/snapshots/<timestamp>/``.
Identical content is detected by hash and recorded as a duplicate instead of
creating another copy. ``current.json`` points to the newest snapshot; the
``ingested_snapshot`` field is only advanced by ``ingest_book_v2.py --snapshot``.

Usage:
    .venv/bin/python tools/download_snapshot.py \
        --series-root downloads/love-at-second-sight \
        --source downloads/love-at-second-sight/inbox/work.html \
        --derived downloads/love-at-second-sight/inbox/work.md \
        --converter ao3_convert

    # Fetch a full AO3 work page directly, then snapshot it as raw input.
    .venv/bin/python tools/download_snapshot.py \
        --series-root downloads/love-at-second-sight \
        --url https://archiveofourown.org/works/123456
"""

from __future__ import annotations

import argparse
import json
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

import book_lock
import source_snapshot

USER_AGENT = "malfoid-download-snapshot/1.0"


def _fetch(url: str, target_dir: Path) -> Path:
    parsed = urllib.parse.urlparse(url)
    name = Path(parsed.path).name or "download.html"
    if not Path(name).suffix:
        name += ".html"
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in name)
    target = target_dir / safe
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        target.write_bytes(response.read())
    return target


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--series-root", type=Path, required=True, help="downloads/<series-id>")
    ap.add_argument("--source", type=Path, nargs="*", default=[], help="raw download files")
    ap.add_argument("--derived", type=Path, nargs="*", default=[], help="converted Markdown files")
    ap.add_argument(
        "--url", action="append", default=[], help="full download URL to fetch as raw input"
    )
    ap.add_argument(
        "--source-url", default="", help="canonical source URL recorded in the manifest"
    )
    ap.add_argument("--converter", default="", help="converter name recorded in the manifest")
    book_lock.add_lock_wait_argument(ap)
    args = ap.parse_args()

    def action() -> dict:
        args.series_root.mkdir(parents=True, exist_ok=True)
        raw = list(args.source)
        with tempfile.TemporaryDirectory(prefix="fetch-", dir=args.series_root) as temp:
            temp_dir = Path(temp)
            for url in args.url:
                raw.append(_fetch(url, temp_dir))
            return source_snapshot.create_snapshot(
                args.series_root,
                raw_files=raw,
                derived_files=args.derived,
                source_url=args.source_url,
                converter=args.converter,
            )

    result = book_lock.run_path(
        source_snapshot.lock_path(args.series_root),
        "download-snapshot",
        action,
        wait=args.lock_wait,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
