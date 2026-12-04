"""Atomic text publication for state files and cached artifacts.

A state file is written to an exclusive temporary file in the same directory,
flushed, synced, and then published with ``os.replace``. A crash during the
write leaves the previous file intact instead of truncating it.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


def write_text(path: Path, text: str, *, encoding: str = "utf-8") -> Path:
    """Publish ``text`` to ``path`` atomically and return the path."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        _sync_directory(path.parent)
    except BaseException:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass
        raise
    return path


def write_json(path: Path, data: object, *, indent: int = 2) -> Path:
    """Serialize ``data`` and publish it atomically as UTF-8 JSON."""
    text = json.dumps(data, ensure_ascii=False, indent=indent) + "\n"
    return write_text(path, text, encoding="utf-8")


def _sync_directory(directory: Path) -> None:
    """Best-effort directory sync so the rename survives a power loss."""
    try:
        fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)
