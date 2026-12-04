"""Atomic publication tests (offline)."""

from __future__ import annotations

from pathlib import Path

import atomic_io
import pytest


def test_write_text_publishes_content(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    atomic_io.write_text(path, '{"value": 1}\n')
    assert path.read_text(encoding="utf-8") == '{"value": 1}\n'


def test_write_json_serializes_and_publishes(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    atomic_io.write_json(path, {"term": "德拉科妮娅", "count": 2})
    assert path.read_text(encoding="utf-8") == '{\n  "term": "德拉科妮娅",\n  "count": 2\n}\n'


def test_write_text_replaces_existing_content(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text("old\n", encoding="utf-8")
    atomic_io.write_text(path, "new\n")
    assert path.read_text(encoding="utf-8") == "new\n"


def test_failed_publication_keeps_the_previous_file(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "state.json"
    path.write_text("old\n", encoding="utf-8")

    def fail_replace(source, destination):
        raise OSError("replace failed")

    monkeypatch.setattr(atomic_io.os, "replace", fail_replace)
    with pytest.raises(OSError):
        atomic_io.write_text(path, "new\n")

    assert path.read_text(encoding="utf-8") == "old\n"
    assert list(tmp_path.glob(".state.json.*.tmp")) == []
