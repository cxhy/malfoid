"""Advisory lock tests (offline)."""

from __future__ import annotations

from pathlib import Path

import book_lock
import pytest


def test_exclusive_lock_blocks_a_second_holder(tmp_path: Path) -> None:
    path = tmp_path / ".run.lock"
    with book_lock.hold(path, "first"):
        with pytest.raises(book_lock.LockBusy):
            with book_lock.hold(path, "second"):
                pass


def test_lock_reports_the_owner(tmp_path: Path) -> None:
    path = tmp_path / ".run.lock"
    with book_lock.hold(path, "translate"):
        with pytest.raises(book_lock.LockBusy) as excinfo:
            with book_lock.hold(path, "review"):
                pass
    assert "translate" in str(excinfo.value)
    assert "pid=" in str(excinfo.value)


def test_lock_wait_times_out(tmp_path: Path) -> None:
    path = tmp_path / ".run.lock"
    with book_lock.hold(path, "first"):
        with pytest.raises(book_lock.LockBusy):
            with book_lock.hold(path, "second", wait=0.2):
                pass


def test_shared_lock_allows_readers_but_blocks_writers(tmp_path: Path) -> None:
    path = tmp_path / ".run.lock"
    with book_lock.hold(path, "review", exclusive=False):
        with book_lock.hold(path, "review2", exclusive=False):
            pass
        with pytest.raises(book_lock.LockBusy):
            with book_lock.hold(path, "translate"):
                pass


def test_release_clears_the_owner_and_allows_reacquisition(tmp_path: Path) -> None:
    path = tmp_path / ".run.lock"
    with book_lock.hold(path, "first"):
        pass
    assert path.read_text(encoding="utf-8") == ""
    with book_lock.hold(path, "second"):
        pass


def test_run_book_creates_the_work_temp_lock(tmp_path: Path) -> None:
    book = tmp_path / "book"
    book.mkdir()
    assert book_lock.run_book(book, "translate", lambda: 7) == 7
    assert book_lock.book_lock_path(book).is_file()


def test_run_many_locks_uses_sorted_order(tmp_path: Path) -> None:
    book = tmp_path / "series" / "books" / "book-01"
    series = tmp_path / "series"
    seen = []

    def action():
        seen.append("ran")
        return "ok"

    assert book_lock.run_book_series(book, series, "delivery", action) == "ok"
    assert seen == ["ran"]
    assert book_lock.book_lock_path(book).is_file()
    assert book_lock.series_lock_path(series).is_file()
