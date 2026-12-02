"""Read-only readability calibration tests."""

from __future__ import annotations

import json

import pytest
import readability_calibrate as readability


def _segment(index: int, source: str, target: str, *, kind: str = "text") -> dict:
    return {
        "index": index,
        "kind": kind,
        "source": source,
        "source_hash": f"hash-{index}",
        "target": target,
    }


def _chapter(segments: list[dict]) -> dict:
    return {"chapter": 9, "title": "Test", "segments": segments}


def test_paragraph_items_split_single_newline_source() -> None:
    chapter = _chapter(
        [
            _segment(
                0,
                "第一段。\n第二段。\n第三段。",
                "第一段。\n第二段。\n第三段。",
            )
        ]
    )
    items = readability.build_paragraph_items(chapter)
    paragraphs = [item for item in items if item["kind"] == "paragraph"]
    assert [item["text"] for item in paragraphs] == ["第一段。", "第二段。", "第三段。"]
    assert [item["segment_index"] for item in paragraphs] == [0, 0, 0]


def test_windows_do_not_cross_separator() -> None:
    chapter = _chapter(
        [
            _segment(0, "第一段。", "第一段。"),
            _segment(1, "---", "---", kind="separator"),
            _segment(2, "第二段。", "第二段。"),
        ]
    )
    items = readability.build_paragraph_items(chapter)
    windows = readability.build_windows(items)
    assert len(windows) == 2
    assert [window["paragraphs"][0]["text"] for window in windows] == [
        "第一段。",
        "第二段。",
    ]


def test_dialogue_window_allows_more_paragraphs() -> None:
    segments = [
        _segment(index, f"“第{index}句。”", f"“第{index}句。”")
        for index in range(14)
    ]
    windows = readability.build_windows(readability.build_paragraph_items(_chapter(segments)))
    assert len(windows) == 1
    assert windows[0]["dialogue"] is True
    assert len(windows[0]["paragraphs"]) == 14


def test_detection_prompt_is_target_only() -> None:
    window = {
        "id": 1,
        "paragraphs": [{"text": "测试段落。"}],
        "context_before": [],
        "context_after": [],
    }
    prompt = readability.build_detection_prompt(window)
    assert "SOURCE" not in prompt
    assert "没有看过英文原文" in prompt
    assert "测试段落。" in prompt


def test_parse_detection_accepts_fluent_and_not_fluent() -> None:
    fluent = readability.parse_detection(
        json.dumps({"verdict": "fluent", "issues": []}, ensure_ascii=False)
    )
    assert fluent == {"verdict": "fluent", "issues": []}

    payload = {
        "verdict": "not_fluent",
        "issues": [
            {
                "paragraph": 1,
                "symptom": "搭配不成立",
                "excerpt": "我的家已经变成一场阴谋",
                "explanation": "家不能变成阴谋",
            }
        ],
    }
    parsed = readability.parse_detection(json.dumps(payload, ensure_ascii=False))
    assert parsed["verdict"] == "not_fluent"
    assert parsed["issues"][0]["symptom"] == "搭配不成立"


def test_parse_detection_rejects_contradictions() -> None:
    with pytest.raises(readability.DetectionProtocolError):
        readability.parse_detection(
            json.dumps({"verdict": "not_fluent", "issues": []}, ensure_ascii=False)
        )
    with pytest.raises(readability.DetectionProtocolError):
        readability.parse_detection(
            json.dumps(
                {
                    "verdict": "fluent",
                    "issues": [
                        {
                            "paragraph": 1,
                            "symptom": "搭配不成立",
                            "excerpt": "x",
                            "explanation": "y",
                        }
                    ],
                },
                ensure_ascii=False,
            )
        )


def test_selected_windows_include_known_phrase_and_controls() -> None:
    windows = [
        {
            "id": index,
            "paragraphs": [{"text": f"段落{index}"}],
        }
        for index in range(1, 11)
    ]
    windows[4]["paragraphs"][0]["text"] = "我的家已经变成一场阴谋"
    selected = readability._selected_windows(
        windows, known_phrase="我的家已经变成一场阴谋", controls=3
    )
    assert [window["id"] for window in selected] == [1, 4, 5, 8]
