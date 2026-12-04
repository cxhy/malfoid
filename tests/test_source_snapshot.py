"""Source snapshot tests (offline)."""

from __future__ import annotations

import json
from pathlib import Path

import book_state
import download_snapshot
import pytest
import source_snapshot


def _source(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _book(tmp_path: Path) -> Path:
    root = tmp_path / "works" / "series"
    book_state.create_series(
        root,
        series_id="snapshot-test",
        title="Snapshot Test",
        author="tester",
        books=[{"number": 1, "title": "Book 1"}],
    )
    return book_state.resolve_book(root, 1)


def test_create_snapshot_records_files_chapters_and_current(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads" / "series"
    raw = _source(tmp_path, "work.html", "<html>raw</html>")
    derived = _source(
        tmp_path,
        "work.md",
        "# Chapter 1\n\nFirst chapter.\n\n# Chapter 2\n\nSecond chapter.\n",
    )

    result = source_snapshot.create_snapshot(
        downloads,
        raw_files=[raw],
        derived_files=[derived],
        source_url="https://example.test/work",
        converter="ao3_convert",
    )

    manifest = result["manifest"]
    assert result["duplicate"] is False
    assert manifest["source_url"] == "https://example.test/work"
    assert manifest["converter"] == "ao3_convert"
    assert [chapter["index"] for chapter in manifest["chapters"]] == [1, 2]
    assert {entry["role"] for entry in manifest["files"]} == {"raw", "derived"}
    snapshot = Path(result["snapshot"])
    assert (snapshot / "manifest.json").is_file()
    assert (snapshot / "raw" / "work.html").is_file()
    assert (snapshot / "derived" / "work.md").is_file()

    current = json.loads((downloads / "current.json").read_text(encoding="utf-8"))
    assert current["snapshot"] == manifest["snapshot"]
    assert current["content_hash"] == manifest["content_hash"]
    assert current["ingested_snapshot"] is None


def test_snapshot_reads_bare_chapter_markers(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads" / "series"
    derived = _source(tmp_path, "work.md", "Ch 1\n\nOne.\n\nCh 2\n\nTwo.\n")
    result = source_snapshot.create_snapshot(downloads, derived_files=[derived])
    assert [chapter["index"] for chapter in result["manifest"]["chapters"]] == [1, 2]


def test_identical_content_is_recorded_as_duplicate(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads" / "series"
    raw = _source(tmp_path, "work.html", "<html>raw</html>")
    derived = _source(tmp_path, "work.md", "# Chapter 1\n\nText.\n")

    first = source_snapshot.create_snapshot(downloads, raw_files=[raw], derived_files=[derived])
    second = source_snapshot.create_snapshot(downloads, raw_files=[raw], derived_files=[derived])

    assert second["duplicate"] is True
    assert second["snapshot"] == first["snapshot"]
    assert len(list((downloads / "snapshots").glob("*/manifest.json"))) == 1
    history = (downloads / "history.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(history) == 2
    assert json.loads(history[-1])["duplicate_of"] == first["manifest"]["snapshot"]


def test_changed_content_creates_a_new_snapshot(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads" / "series"
    derived = _source(tmp_path, "work.md", "# Chapter 1\n\nText.\n")
    first = source_snapshot.create_snapshot(downloads, derived_files=[derived])

    derived.write_text("# Chapter 1\n\nChanged text.\n", encoding="utf-8")
    second = source_snapshot.create_snapshot(downloads, derived_files=[derived])

    assert second["duplicate"] is False
    assert second["snapshot"] != first["snapshot"]
    current = json.loads((downloads / "current.json").read_text(encoding="utf-8"))
    assert current["snapshot"] == second["manifest"]["snapshot"]


def test_derived_paths_reject_tampering(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads" / "series"
    derived = _source(tmp_path, "work.md", "# Chapter 1\n\nText.\n")
    result = source_snapshot.create_snapshot(downloads, derived_files=[derived])
    snapshot = Path(result["snapshot"])
    (snapshot / "derived" / "work.md").write_text("# Chapter 1\n\nTampered.\n", encoding="utf-8")

    with pytest.raises(source_snapshot.SnapshotError, match="changed after snapshot"):
        source_snapshot.derived_paths(snapshot, result["manifest"])


def test_fetch_url_writes_the_response_body(tmp_path: Path) -> None:
    page = _source(tmp_path, "page.html", "<html>fetched</html>")
    target_dir = tmp_path / "fetched"
    target_dir.mkdir()

    fetched = download_snapshot._fetch(page.as_uri(), target_dir)

    assert fetched.read_text(encoding="utf-8") == "<html>fetched</html>"


def test_chapter_plan_reports_added_changed_and_missing(tmp_path: Path) -> None:
    book = _book(tmp_path)
    meta = {
        "chapters": [
            {"index": 1, "source_hash": "hash-1"},
            {"index": 2, "source_hash": "hash-2"},
        ]
    }
    (book / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    manifest = {
        "chapters": [
            {"index": 1, "source_hash": "hash-1"},
            {"index": 2, "source_hash": "hash-2-new"},
            {"index": 3, "source_hash": "hash-3"},
        ]
    }

    plan = source_snapshot.chapter_plan(book, manifest)

    assert plan["added"] == [3]
    assert plan["changed"] == [2]
    assert plan["unchanged"] == [1]
    assert plan["missing"] == []
    assert plan["safe"] is True

    missing = source_snapshot.chapter_plan(
        book, {"chapters": [{"index": 1, "source_hash": "hash-1"}]}
    )
    assert missing["missing"] == [2]
    assert missing["safe"] is False
