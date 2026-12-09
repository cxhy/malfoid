"""Source-aware readability edit pass tests."""

from __future__ import annotations

import json

import pytest
import readability_pass as readability


def _segment(index: int, source: str, target: str) -> dict:
    return {
        "index": index,
        "kind": "text",
        "source": source,
        "source_hash": f"hash-{index}",
        "target": target,
    }


def _window(paragraphs: list[dict]) -> dict:
    return {"id": 1, "paragraphs": paragraphs}


def test_parse_edits_accepts_before_after_pairs() -> None:
    payload = {
        "edits": [
            {
                "before": "我的家已经变成一场阴谋了",
                "after": "我这一家子都搞起阴谋来了",
                "reason": "中文搭配不成立",
            }
        ]
    }
    edits = readability.parse_edits(json.dumps(payload, ensure_ascii=False))
    assert edits == [
        {
            "before": "我的家已经变成一场阴谋了",
            "after": "我这一家子都搞起阴谋来了",
            "reason": "中文搭配不成立",
        }
    ]


def test_parse_edits_rejects_missing_fields() -> None:
    with pytest.raises(readability.EditProtocolError):
        readability.parse_edits('{"edits": [{"before": "x"}]}')


def test_parse_fidelity_accepts_both_verdicts() -> None:
    assert readability.parse_fidelity('{"faithful": true, "issues": []}') == {
        "faithful": True,
        "issues": [],
    }
    payload = {
        "faithful": False,
        "issues": [{"excerpt": "x", "problem": "y"}],
    }
    assert readability.parse_fidelity(json.dumps(payload, ensure_ascii=False))["faithful"] is False


def test_parse_fidelity_rejects_contradictions() -> None:
    with pytest.raises(readability.EditProtocolError):
        readability.parse_fidelity('{"faithful": false, "issues": []}')
    with pytest.raises(readability.EditProtocolError):
        readability.parse_fidelity(
            '{"faithful": true, "issues": [{"excerpt": "x", "problem": "y"}]}'
        )


def test_apply_window_edits_replaces_one_segment_target() -> None:
    chapter = {
        "segments": [
            _segment(
                0,
                "My household has become a conspiracy.",
                "我的家已经变成一场阴谋了。\n下一句。",
            )
        ]
    }
    window = _window([{"text": "我的家已经变成一场阴谋了。\n下一句。", "segment_index": 0}])
    edits = [
        {
            "before": "我的家已经变成一场阴谋了",
            "after": "我这一家子都搞起阴谋来了",
            "reason": "搭配不成立",
        }
    ]
    result = readability._apply_window_edits(chapter, window, edits)
    assert result["applied"] is True
    assert result["failures"] == []
    assert chapter["segments"][0]["target"] == "我这一家子都搞起阴谋来了。\n下一句。"


def test_apply_window_edits_rejects_non_unique_before() -> None:
    chapter = {
        "segments": [
            _segment(0, "source", "同一句。\n同一句。"),
        ]
    }
    window = _window([{"text": "同一句。\n同一句。", "segment_index": 0}])
    edits = [{"before": "同一句。", "after": "改后。", "reason": "x"}]
    result = readability._apply_window_edits(chapter, window, edits)
    assert result["applied"] is False
    assert "not unique" in result["failures"][0]
    assert chapter["segments"][0]["target"] == "同一句。\n同一句。"


def test_apply_window_edits_rejects_structure_change() -> None:
    chapter = {
        "segments": [
            _segment(0, "source", "第一句。\n第二句。"),
        ]
    }
    window = _window([{"text": "第一句。\n第二句。", "segment_index": 0}])
    edits = [
        {
            "before": "第一句。\n第二句。",
            "after": "第一句。\n\n第二句。",
            "reason": "x",
        }
    ]
    result = readability._apply_window_edits(chapter, window, edits)
    assert result["applied"] is False
    assert "structure changed" in result["failures"][0]


def test_apply_window_edits_accepts_quote_change_with_warning() -> None:
    chapter = {
        "segments": [
            _segment(0, "“Hello,” she said.", "“你好，”她说。"),
        ]
    }
    window = _window([{"text": "“你好，”她说。", "segment_index": 0}])
    edits = [{"before": "“你好，”", "after": "你好，", "reason": "引号调整"}]
    result = readability._apply_window_edits(chapter, window, edits)
    assert result["applied"] is True
    assert result["failures"] == []
    assert result["quote_warnings"] == [{"segment_index": 0, "warning": "quote_boundary_changed"}]
    assert chapter["segments"][0]["target"] == "你好，她说。"


def test_apply_window_edits_rejects_cross_paragraph_before() -> None:
    chapter = {
        "segments": [
            _segment(0, "source", "第一句。"),
            _segment(1, "source", "第二句。"),
        ]
    }
    window = _window(
        [
            {"text": "第一句。", "segment_index": 0},
            {"text": "第二句。", "segment_index": 1},
        ]
    )
    edits = [
        {
            "before": "第一句。第二句。",
            "after": "改后。",
            "reason": "x",
        }
    ]
    result = readability._apply_window_edits(chapter, window, edits)
    assert result["applied"] is False
    assert result["failures"]
