"""Immutable source snapshots for incremental translation.

A full download is stored as a timestamped snapshot under
``downloads/<series-id>/snapshots/``. Raw files and converted Markdown are copied
into the snapshot, hashed, and described by a manifest. The manifest records the
chapter map so re-ingest can compare it with existing chapter state before it
replaces anything.

``current.json`` is a pointer, not a second copy of the source: it names the
latest snapshot and the last snapshot that was successfully ingested.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import atomic_io
import segment_state

SNAPSHOTS_DIR = "snapshots"
CURRENT_NAME = "current.json"
HISTORY_NAME = "history.jsonl"
LOCK_NAME = ".snapshot.lock"


class SnapshotError(RuntimeError):
    """Raised when a snapshot cannot be created or read safely."""


def snapshot_root(series_root: Path) -> Path:
    return Path(series_root) / SNAPSHOTS_DIR


def current_path(series_root: Path) -> Path:
    return Path(series_root) / CURRENT_NAME


def history_path(series_root: Path) -> Path:
    return Path(series_root) / HISTORY_NAME


def lock_path(series_root: Path) -> Path:
    return Path(series_root) / LOCK_NAME


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _file_entry(path: Path, role: str) -> dict[str, Any]:
    return {
        "role": role,
        "path": path.name,
        "sha256": _sha256(path),
        "bytes": path.stat().st_size,
    }


def _copy_inputs(inputs: list[Path], target: Path) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    used: set[str] = set()
    for source in inputs:
        source = Path(source)
        if not source.is_file():
            raise SnapshotError(f"source file not found: {source}")
        name = source.name
        if name in used:
            stem, suffix = source.stem, source.suffix
            counter = 2
            while f"{stem}-{counter}{suffix}" in used:
                counter += 1
            name = f"{stem}-{counter}{suffix}"
        used.add(name)
        target.mkdir(parents=True, exist_ok=True)
        destination = target / name
        shutil.copy2(source, destination)
        entries.append(_file_entry(destination, target.name))
    return entries


def _chapters_from_derived(paths: list[Path]) -> list[dict[str, Any]]:
    chapters: list[dict[str, Any]] = []
    seen: set[int | float] = set()
    next_start = 1
    for path in paths:
        text = path.read_text(encoding="utf-8")
        parsed = segment_state._parse_serialized_source(text, path.stem, None, 0, next_start)
        if parsed:
            next_start = (
                int(max(segment_state.chapter_number(chapter["chapter"]) for chapter in parsed)) + 1
            )
        for chapter in parsed:
            record = segment_state._chapter_record(chapter)
            number = record["index"]
            if number in seen:
                raise SnapshotError(f"duplicate chapter number {number} in derived files")
            seen.add(number)
            chapters.append(record)
    chapters.sort(key=lambda item: item["index"])
    return chapters


def _content_hash(files: list[dict[str, Any]]) -> str:
    payload = sorted((entry["role"], entry["path"], entry["sha256"]) for entry in files)
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _existing_snapshot(series_root: Path, content_hash: str) -> Path | None:
    for manifest_path in sorted(snapshot_root(series_root).glob("*/manifest.json")):
        try:
            manifest = read_manifest(manifest_path.parent)
        except (OSError, json.JSONDecodeError, SnapshotError):
            continue
        if manifest.get("content_hash") == content_hash:
            return manifest_path.parent
    return None


def _append_history(series_root: Path, row: dict[str, Any]) -> None:
    path = history_path(series_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def _new_snapshot_id(series_root: Path) -> str:
    base = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate = base
    counter = 2
    while (snapshot_root(series_root) / candidate).exists():
        candidate = f"{base}-{counter}"
        counter += 1
    return candidate


def load_current(series_root: Path) -> dict[str, Any]:
    path = current_path(series_root)
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SnapshotError(f"current snapshot is not a JSON object: {path}")
    return data


def save_current(series_root: Path, data: dict[str, Any]) -> Path:
    return atomic_io.write_json(current_path(series_root), data)


def read_manifest(snapshot: Path) -> dict[str, Any]:
    snapshot = Path(snapshot)
    path = snapshot / "manifest.json"
    if not path.is_file():
        raise SnapshotError(f"snapshot manifest not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SnapshotError(f"snapshot manifest is not a JSON object: {path}")
    return data


def create_snapshot(
    series_root: Path,
    *,
    raw_files: list[Path] | None = None,
    derived_files: list[Path] | None = None,
    source_url: str = "",
    converter: str = "",
) -> dict[str, Any]:
    """Create an immutable snapshot from local raw and derived files.

    Identical content does not create a second snapshot; the existing snapshot is
    returned with ``duplicate: true`` and the attempt is recorded in history.
    """
    series_root = Path(series_root)
    raw_files = [Path(path) for path in raw_files or []]
    derived_files = [Path(path) for path in derived_files or []]
    if not raw_files and not derived_files:
        raise SnapshotError("at least one raw or derived file is required")

    snapshot_id = _new_snapshot_id(series_root)
    staging = snapshot_root(series_root) / f".{snapshot_id}.tmp"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        raw_entries = _copy_inputs(raw_files, staging / "raw")
        derived_entries = _copy_inputs(derived_files, staging / "derived")
        files = raw_entries + derived_entries
        content_hash = _content_hash(files)
        existing = _existing_snapshot(series_root, content_hash)
        if existing is not None:
            shutil.rmtree(staging)
            _append_history(
                series_root,
                {
                    "at": _now(),
                    "snapshot": snapshot_id,
                    "content_hash": content_hash,
                    "duplicate_of": existing.name,
                },
            )
            return {
                "snapshot": str(existing),
                "manifest": read_manifest(existing),
                "duplicate": True,
            }

        derived_paths = [staging / "derived" / entry["path"] for entry in derived_entries]
        chapters = _chapters_from_derived(derived_paths)
        manifest = {
            "snapshot": snapshot_id,
            "created_at": _now(),
            "source_url": source_url,
            "converter": converter,
            "content_hash": content_hash,
            "files": files,
            "chapters": chapters,
            "duplicate_of": None,
        }
        atomic_io.write_json(staging / "manifest.json", manifest)
        final = snapshot_root(series_root) / snapshot_id
        final.parent.mkdir(parents=True, exist_ok=True)
        staging.replace(final)
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise

    current = load_current(series_root)
    current.update(
        {
            "series_id": current.get("series_id") or series_root.name,
            "snapshot": snapshot_id,
            "content_hash": content_hash,
            "created_at": manifest["created_at"],
            "source_url": source_url,
        }
    )
    current.setdefault("ingested_snapshot", None)
    current.setdefault("ingested_through", 0)
    current.setdefault("source_complete", False)
    save_current(series_root, current)
    _append_history(
        series_root,
        {
            "at": _now(),
            "snapshot": snapshot_id,
            "content_hash": content_hash,
            "duplicate_of": None,
        },
    )
    return {"snapshot": str(final), "manifest": manifest, "duplicate": False}


def derived_paths(snapshot: Path, manifest: dict[str, Any]) -> list[Path]:
    """Return verified derived paths for ingest, rejecting modified snapshots."""
    snapshot = Path(snapshot).resolve()
    paths: list[Path] = []
    for entry in manifest.get("files") or []:
        if entry.get("role") != "derived":
            continue
        path = (snapshot / str(entry.get("role") or "") / str(entry.get("path") or "")).resolve()
        if snapshot not in path.parents:
            raise SnapshotError(f"derived path escapes the snapshot: {path}")
        if not path.is_file():
            raise SnapshotError(f"derived file missing: {path}")
        if _sha256(path) != entry.get("sha256"):
            raise SnapshotError(f"derived file changed after snapshot: {path}")
        paths.append(path)
    if not paths:
        raise SnapshotError(f"snapshot has no derived files: {snapshot}")
    return paths


def _existing_chapters(book: Path) -> dict[int | float, str]:
    meta_path = book / "meta.json"
    if not meta_path.is_file():
        return {}
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    chapters: dict[int | float, str] = {}
    for record in meta.get("chapters") or []:
        if not isinstance(record, dict):
            continue
        number = segment_state.chapter_number(record.get("index") or 0)
        source_hash = str(record.get("source_hash") or "")
        if source_hash:
            chapters[number] = source_hash
    return chapters


def chapter_plan(book: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    """Compare a snapshot chapter map with existing chapter state.

    Missing existing chapters are unsafe by default: the full snapshot should
    still contain every chapter that is already in the book. Changed chapters are
    reported separately so the caller can re-translate only those.
    """
    existing = _existing_chapters(Path(book))
    incoming: dict[int | float, str] = {}
    for record in manifest.get("chapters") or []:
        number = segment_state.chapter_number(record.get("index") or 0)
        source_hash = str(record.get("source_hash") or "")
        if source_hash:
            incoming[number] = source_hash
    added = sorted(set(incoming) - set(existing))
    missing = sorted(set(existing) - set(incoming))
    changed = sorted(
        number for number in set(existing) & set(incoming) if existing[number] != incoming[number]
    )
    unchanged = sorted(
        number for number in set(existing) & set(incoming) if existing[number] == incoming[number]
    )
    return {
        "added": added,
        "changed": changed,
        "unchanged": unchanged,
        "missing": missing,
        "safe": not missing,
    }


def record_ingest(
    series_root: Path,
    snapshot_id: str,
    *,
    through: int | float,
    source_complete: bool,
) -> dict[str, Any]:
    current = load_current(series_root)
    current["ingested_snapshot"] = snapshot_id
    current["ingested_at"] = _now()
    current["ingested_through"] = through
    current["source_complete"] = bool(source_complete)
    save_current(series_root, current)
    return current
