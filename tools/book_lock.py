"""Cross-process advisory locks for book and series state.

Modifying workflows take an exclusive lock; read-only workflows take a shared
lock so they exclude writers but not other readers. ``flock`` locks are released
by the kernel when the process exits, so a leftover lock file is harmless; its
owner record may be stale.

Usage:
    from book_lock import hold_book
    with hold_book(book_dir, "translate", wait=args.lock_wait):
        ...
"""

from __future__ import annotations

import fcntl
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

LOCK_NAME = ".run.lock"
WAIT_ENV = "MALFOID_LOCK_WAIT"


class LockBusy(RuntimeError):
    """Raised when another process holds the requested lock."""


def book_lock_path(book_dir: Path) -> Path:
    return Path(book_dir) / "work_temp" / LOCK_NAME


def series_lock_path(series_root: Path) -> Path:
    return Path(series_root) / LOCK_NAME


def _owner(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return {}
    if not text:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {"raw": text}
    return data if isinstance(data, dict) else {}


def _describe_owner(path: Path) -> str:
    owner = _owner(path)
    if not owner:
        return "held by another process"
    parts = []
    for key in ("command", "pid", "started"):
        value = owner.get(key)
        if value:
            parts.append(f"{key}={value}")
    return "held by " + ", ".join(parts) if parts else "held by another process"


def _wait_seconds(wait: float | None) -> float:
    if wait is not None:
        return max(0.0, float(wait))
    raw = os.environ.get(WAIT_ENV, "").strip()
    if not raw:
        return 0.0
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 0.0


def _acquire(path: Path, command: str, exclusive: bool, wait: float) -> tuple[Path, object]:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+", encoding="utf-8")
    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    deadline = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(handle.fileno(), mode | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.monotonic() >= deadline:
                detail = _describe_owner(path)
                handle.close()
                raise LockBusy(f"{path}: {detail}") from None
            time.sleep(0.2)
    if exclusive:
        handle.seek(0)
        handle.truncate()
        handle.write(
            json.dumps(
                {
                    "command": command,
                    "pid": os.getpid(),
                    "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                },
                ensure_ascii=False,
            )
            + "\n"
        )
        handle.flush()
    return path, handle


def _release(path: Path, handle: object, exclusive: bool) -> None:
    try:
        if exclusive:
            handle.seek(0)
            handle.truncate()
            handle.flush()
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


@contextmanager
def hold(
    path: Path,
    command: str,
    *,
    exclusive: bool = True,
    wait: float | None = None,
) -> Iterator[Path]:
    """Hold one advisory lock; release it on exit."""
    seconds = _wait_seconds(wait)
    acquired_path, handle = _acquire(Path(path), command, exclusive, seconds)
    try:
        yield acquired_path
    finally:
        _release(acquired_path, handle, exclusive)


@contextmanager
def hold_many(
    targets: list[tuple[Path, bool]],
    command: str,
    *,
    wait: float | None = None,
) -> Iterator[list[Path]]:
    """Hold several locks in sorted path order so concurrent runs cannot deadlock."""
    seconds = _wait_seconds(wait)
    acquired: list[tuple[Path, object, bool]] = []
    try:
        for path, exclusive in sorted(targets, key=lambda item: str(item[0])):
            acquired.append((*_acquire(Path(path), command, exclusive, seconds), exclusive))
        yield [path for path, _, _ in acquired]
    finally:
        for path, handle, exclusive in reversed(acquired):
            _release(path, handle, exclusive)


@contextmanager
def hold_book(
    book_dir: Path,
    command: str,
    *,
    exclusive: bool = True,
    wait: float | None = None,
) -> Iterator[Path]:
    with hold(book_lock_path(book_dir), command, exclusive=exclusive, wait=wait) as path:
        yield path


@contextmanager
def hold_series(
    series_root: Path,
    command: str,
    *,
    exclusive: bool = True,
    wait: float | None = None,
) -> Iterator[Path]:
    with hold(series_lock_path(series_root), command, exclusive=exclusive, wait=wait) as path:
        yield path


@contextmanager
def hold_book_and_series(
    book_dir: Path,
    series_root: Path,
    command: str,
    *,
    wait: float | None = None,
) -> Iterator[list[Path]]:
    targets = [
        (book_lock_path(book_dir), True),
        (series_lock_path(series_root), True),
    ]
    with hold_many(targets, command, wait=wait) as paths:
        yield paths


def add_lock_wait_argument(parser) -> None:
    parser.add_argument(
        "--lock-wait",
        type=float,
        default=None,
        help="seconds to wait for a busy lock (default: fail immediately)",
    )


def run_book(
    book_dir: Path, command: str, action: Callable[[], object], *, exclusive: bool = True, wait=None
):
    """Run ``action`` while holding one book lock."""
    with hold_book(book_dir, command, exclusive=exclusive, wait=wait):
        return action()


def run_series(series_root: Path, command: str, action: Callable[[], object], *, wait=None):
    """Run ``action`` while holding the series lock."""
    with hold_series(series_root, command, wait=wait):
        return action()


def run_book_series(
    book_dir: Path, series_root: Path, command: str, action: Callable[[], object], *, wait=None
):
    """Run ``action`` while holding a book and its series lock."""
    with hold_book_and_series(book_dir, series_root, command, wait=wait):
        return action()


def run_series_books(
    series_root: Path, books: list[Path], command: str, action: Callable[[], object], *, wait=None
):
    """Run ``action`` while holding the series lock and every listed book lock."""
    targets = [(series_lock_path(series_root), True)]
    targets.extend((book_lock_path(book), True) for book in books)
    with hold_many(targets, command, wait=wait):
        return action()


def run_path(path: Path, command: str, action: Callable[[], object], *, wait=None):
    """Run ``action`` while holding an exclusive lock at an arbitrary path."""
    with hold(Path(path), command, wait=wait):
        return action()
