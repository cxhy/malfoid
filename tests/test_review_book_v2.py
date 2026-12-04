"""Generic v2 book review runner tests."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

import pytest
import review_book_v2
import review_reports
import segment_state

_INDEX_RE = re.compile(r"^\[(\d+)\]$", re.MULTILINE)
_MESSAGE_RE = re.compile(r"^Message: (.*)$", re.MULTILINE)


def _segment(index: int, source: str, target: str, *, kind: str = "text") -> dict:
    return {
        "index": index,
        "kind": kind,
        "source": source,
        "source_hash": segment_state.source_hash(source),
        "target": target,
    }


def _chapter(number: int, segments: list[dict]) -> dict:
    return {
        "chapter": number,
        "title": f"Chapter {number}",
        "heading_level": 1,
        "segments": segments,
    }


def _write_book(tmp_path: Path, chapters: list[dict]) -> Path:
    book = tmp_path / "book"
    for chapter in chapters:
        segment_state.save_chapter(
            segment_state.chapter_path(book, int(chapter["chapter"])), chapter
        )
    return book


class BookReviewClient:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self._lock = threading.Lock()

    def __call__(self, prompt: str) -> str:
        with self._lock:
            self.calls.append(prompt)
        if prompt.startswith("TASK: REVIEW"):
            indices = [int(value) for value in _INDEX_RE.findall(prompt)]
            return json.dumps(
                {
                    "issues": [
                        {
                            "segment_index": indices[-1],
                            "message": "称呼漂移：跨章。",
                            "subject": "Draco",
                            "proposal": "统一称呼。",
                        }
                    ],
                    "reviewed_segments": len(indices),
                    "complete": True,
                },
                ensure_ascii=False,
            )
        if "TASK: VERIFY_REVIEW_ISSUE" in prompt:
            return json.dumps(
                {"verdict": "confirmed", "reason": "证据支持。", "requested_terms": []},
                ensure_ascii=False,
            )
        if "TASK: ARBITRATE_REVIEW_CONFLICT" in prompt:
            return json.dumps(
                {"decision": "unresolved", "reason": "留人工裁定。"}, ensure_ascii=False
            )
        raise AssertionError(f"unexpected prompt: {prompt[:80]}")


def test_review_book_reviews_whole_book_and_writes_reports(tmp_path: Path) -> None:
    chapters = [
        _chapter(
            1,
            [
                _segment(0, "Chapter One", "第一章", kind="heading"),
                _segment(1, "Draco waited.", "德拉科等待着。"),
            ],
        ),
        _chapter(
            2,
            [
                _segment(0, "Chapter Two", "第二章", kind="heading"),
                _segment(1, "Harry looked up.", "哈利抬起头。"),
            ],
        ),
    ]
    book = _write_book(tmp_path, chapters)
    before = segment_state.load_chapter(segment_state.chapter_path(book, 1))
    client = BookReviewClient()

    result = review_book_v2.review_book(book, client)

    assert result["advisory"] is True
    assert len(result["blocks"]) == 1
    assert [segment["index"] for segment in result["blocks"][0]] == [0, 1, 2, 3]
    candidates = result["evidence"]["candidates"]
    assert len(candidates) == 1
    candidate = candidates[0]["candidate"]
    assert (candidate["chapter"], candidate["segment_index"]) == (2, 1)
    assert candidate["global_segment_index"] == 3
    assert result["untraceable_issues"] == []

    review_dir = review_reports.review_dir(book)
    assert (review_dir / "block-001.json").is_file()
    assert (review_dir / "summary.json").is_file()
    block = json.loads((review_dir / "block-001.json").read_text(encoding="utf-8"))
    assert block["issues"][0]["chapter"] == 2
    assert block["issues"][0]["segment_index"] == 1
    assert block["issues"][0]["global_segment_index"] == 3
    assert block["evidence"][0]["candidate"]["chapter"] == 2
    assert block["evidence"][0]["candidate"]["segment_index"] == 1

    after = segment_state.load_chapter(segment_state.chapter_path(book, 1))
    assert after == before


def test_review_book_rejects_a_book_without_chapters(tmp_path: Path) -> None:
    book = tmp_path / "empty"
    book.mkdir()
    try:
        review_book_v2.review_book(book, BookReviewClient())
    except ValueError as exc:
        assert "chapter" in str(exc)
    else:
        raise AssertionError("expected a ValueError")


def test_flatten_segments_assigns_global_indices_and_local_positions() -> None:
    chapters = [
        _chapter(1, [_segment(0, "One.", "一。"), _segment(1, "Two.", "二。")]),
        _chapter(2, [_segment(0, "Three.", "三。")]),
    ]
    segments, global_map = review_book_v2.flatten_segments(chapters)
    assert [segment["index"] for segment in segments] == [0, 1, 2]
    assert [segment["chapter"] for segment in segments] == [1, 1, 2]
    assert [segment["local_index"] for segment in segments] == [0, 1, 0]
    assert global_map == {0: (1, 0), 1: (1, 1), 2: (2, 0)}


def test_review_model_client_requests_json_mode(monkeypatch, tmp_path: Path) -> None:
    import model_api
    import model_transport

    monkeypatch.delenv("MALFOID_REVIEW_TIMEOUT", raising=False)
    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(
                {
                    "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                    "usage": {"total_tokens": 3},
                },
                ensure_ascii=False,
            ).encode("utf-8")

    def fake_urlopen(request, timeout=None):
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(model_api, "load_config", lambda: ("http://example.invalid/v1", "key"))
    monkeypatch.setattr(model_transport.urllib.request, "urlopen", fake_urlopen)
    log = tmp_path / "usage.jsonl"
    client = review_book_v2.ReviewModelClient("model", "low", 1000, usage_log=log)
    client("prompt")
    assert captured["body"]["response_format"] == {"type": "json_object"}
    assert captured["timeout"] == 900
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["usage"]["total_tokens"] == 3
    assert rows[0]["usage"]["finish_reason"] == "stop"


def test_review_book_limit_blocks_writes_to_a_separate_report_dir(tmp_path: Path) -> None:
    book = _write_book(
        tmp_path,
        [_chapter(1, [_segment(0, "Draco waited.", "德拉科等待着。")])],
    )
    report_dir = tmp_path / "smoke"
    result = review_book_v2.review_book(
        book,
        BookReviewClient(),
        budget=100,
        limit_blocks=1,
        report_dir=report_dir,
    )
    assert len(result["blocks"]) == 1
    assert (report_dir / "summary.json").is_file()
    assert (report_dir / "block-001.json").is_file()
    assert not (book / "translation" / "review" / "summary.json").exists()


def test_review_book_can_limit_review_to_selected_chapters(tmp_path: Path) -> None:
    chapters = [
        _chapter(1, [_segment(0, "One.", "一。")]),
        _chapter(2, [_segment(0, "Two.", "二。")]),
    ]
    book = _write_book(tmp_path, chapters)
    report_dir = tmp_path / "review-ch2"

    result = review_book_v2.review_book(
        book,
        BookReviewClient(),
        chapters=[2],
        report_dir=report_dir,
    )

    assert result["chapters"] == [2]
    assert [segment["chapter"] for segment in result["blocks"][0]] == [2]
    assert len(result["evidence"]["candidates"]) == 1
    candidate = result["evidence"]["candidates"][0]["candidate"]
    assert (candidate["chapter"], candidate["segment_index"]) == (2, 0)
    assert (report_dir / "block-001.json").is_file()
    assert (report_dir / "summary.json").is_file()
    assert not (book / "translation" / "review" / "summary.json").exists()


def test_chapter_report_dir_names_the_selection(tmp_path: Path) -> None:
    book = tmp_path / "book"
    assert review_book_v2.chapter_report_dir(book, [8]) == book / "translation" / "review" / "ch-08"
    assert (
        review_book_v2.chapter_report_dir(book, [8, 9])
        == book / "translation" / "review" / "ch-08-ch-09"
    )


def test_review_book_rejects_unknown_chapter_selection(tmp_path: Path) -> None:
    book = _write_book(tmp_path, [_chapter(1, [_segment(0, "One.", "一。")])])
    with pytest.raises(ValueError):
        review_book_v2.review_book(book, BookReviewClient(), chapters=[99])
    with pytest.raises(ValueError):
        review_book_v2.review_book(book, BookReviewClient(), chapters=[1, 99])
    with pytest.raises(ValueError):
        review_book_v2.review_book(book, BookReviewClient(), chapters=[])


def test_default_report_dir_keeps_smoke_runs_out_of_full_chapter_reports(
    tmp_path: Path,
) -> None:
    book = tmp_path / "book"
    full = review_book_v2.default_report_dir(book, [8], None)
    smoke = review_book_v2.default_report_dir(book, [8], 1)
    assert full == book / "translation" / "review" / "ch-08"
    assert smoke == full / "smoke"
    assert review_book_v2.default_report_dir(book, None, 1) == (
        book / "translation" / "review" / "smoke"
    )
    assert review_book_v2.default_report_dir(book, None, None) is None
