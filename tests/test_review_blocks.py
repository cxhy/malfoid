"""Review block planning, structured validation and bisection tests (ticket 08)."""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

import batch_translate
import pytest
import review_blocks
import segment_state

_INDEX_RE = re.compile(r"^\[(\d+)\]$", re.MULTILINE)


def _segment(index: int, source: str, target: str | None = None) -> dict:
    return {
        "index": index,
        "kind": "text",
        "source": source,
        "source_hash": f"hash-{index}",
        "target": target,
    }


def _payload(indices: list[int], *, complete: bool = True, issues: list | None = None) -> str:
    return json.dumps(
        {
            "issues": issues or [],
            "reviewed_segments": len(indices),
            "complete": complete,
        },
        ensure_ascii=False,
    )


def _prompt_indices(prompt: str) -> list[int]:
    return [int(value) for value in _INDEX_RE.findall(prompt)]


class ReviewClient:
    """Offline model boundary that answers from the prompt's segment indices."""

    def __init__(self, responder=None) -> None:
        self.responder = responder
        self.calls: list[str] = []
        self.active = 0
        self.max_active = 0
        self._lock = threading.Lock()

    def __call__(self, prompt: str) -> str:
        with self._lock:
            self.calls.append(prompt)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            indices = _prompt_indices(prompt)
            if self.responder is not None:
                return self.responder(indices)
            return _payload(
                indices,
                issues=[
                    {
                        "segment_index": indices[0],
                        "message": "称呼漂移：同一人物在不同段落使用了不同称呼。",
                    }
                ],
            )
        finally:
            with self._lock:
                self.active -= 1

    def call_count(self) -> int:
        return len(self.calls)


class SequenceClient:
    """Offline fake returning canned responses in call order."""

    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.calls: list[str] = []
        self._lock = threading.Lock()

    def __call__(self, prompt: str) -> str:
        with self._lock:
            self.calls.append(prompt)
            if not self.responses:
                raise AssertionError("unexpected model call")
            return self.responses.pop(0)


class ObjectClient:
    def __init__(self, response: str) -> None:
        self.response = response
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.response


def test_plan_blocks_packs_contiguous_segments_within_the_budget() -> None:
    segments = [_segment(i, "x" * 4) for i in range(5)]
    blocks = review_blocks.plan_blocks(segments, 8, measure=len)
    assert [[segment["index"] for segment in block] for block in blocks] == [
        [0, 1],
        [2, 3],
        [4],
    ]
    assert all(sum(len(segment["source"]) for segment in block) <= 8 for block in blocks)


def test_plan_blocks_uses_three_translation_batches_by_default() -> None:
    assert review_blocks.DEFAULT_REVIEW_BUDGET == 3 * batch_translate.DEFAULT_BATCH_BUDGET
    segments = [_segment(i, "x" * 4) for i in range(5)]
    blocks = review_blocks.plan_blocks(segments, measure=len)
    assert [[segment["index"] for segment in block] for block in blocks] == [[0, 1, 2, 3, 4]]


def test_plan_blocks_is_deterministic() -> None:
    segments = [_segment(i, "x" * size) for i, size in enumerate([5, 7, 2, 9, 1])]
    first = review_blocks.plan_blocks(segments, 10, measure=len)
    second = review_blocks.plan_blocks(segments, 10, measure=len)
    assert [[segment["index"] for segment in block] for block in first] == [
        [0],
        [1, 2],
        [3, 4],
    ]
    assert first == second


def test_plan_blocks_rejects_an_oversized_segment() -> None:
    with pytest.raises(ValueError, match="exceeds"):
        review_blocks.plan_blocks([_segment(0, "x" * 9)], 8, measure=len)


def test_plan_blocks_rejects_a_non_positive_budget() -> None:
    with pytest.raises(ValueError, match="positive"):
        review_blocks.plan_blocks([_segment(0, "x")], 0, measure=len)


def test_plan_blocks_handles_no_segments() -> None:
    assert review_blocks.plan_blocks([], 10) == []


def test_validate_review_output_accepts_a_complete_payload() -> None:
    payload = _payload(
        [0, 1, 2],
        issues=[{"segment_index": 1, "message": "术语漂移：称呼不一致。"}],
    )
    result = review_blocks.validate_review_output(payload, 3)
    assert result["reviewed_segments"] == 3
    assert result["complete"] is True
    assert result["issues"] == [{"segment_index": 1, "message": "术语漂移：称呼不一致。"}]


def test_validate_review_output_accepts_a_parsed_payload() -> None:
    payload = {
        "issues": [{"segment_index": 0, "message": "术语漂移。"}],
        "reviewed_segments": 2,
        "complete": True,
    }
    result = review_blocks.validate_review_output(payload, 2)
    assert result["reviewed_segments"] == 2
    assert result["issues"] == payload["issues"]


def test_validate_review_output_rejects_a_wrong_reviewed_count() -> None:
    payload = json.dumps(
        {"issues": [], "reviewed_segments": 2, "complete": True},
        ensure_ascii=False,
    )
    with pytest.raises(review_blocks.ReviewProtocolError, match="reviewed"):
        review_blocks.validate_review_output(payload, 3)


def test_validate_review_output_rejects_missing_completeness() -> None:
    payload = json.dumps({"issues": [], "reviewed_segments": 3}, ensure_ascii=False)
    with pytest.raises(review_blocks.ReviewProtocolError, match="complete"):
        review_blocks.validate_review_output(payload, 3)


def test_validate_review_output_rejects_incomplete_output() -> None:
    payload = _payload([0, 1], complete=False)
    with pytest.raises(review_blocks.ReviewProtocolError, match="complete"):
        review_blocks.validate_review_output(payload, 2)


def test_validate_review_output_rejects_a_malformed_shape() -> None:
    with pytest.raises(review_blocks.ReviewProtocolError):
        review_blocks.validate_review_output(json.dumps([1, 2, 3]), 3)
    with pytest.raises(review_blocks.ReviewProtocolError, match="issues"):
        review_blocks.validate_review_output(
            json.dumps({"issues": "none", "reviewed_segments": 3, "complete": True}),
            3,
        )
    with pytest.raises(review_blocks.ReviewProtocolError, match="segment_index"):
        review_blocks.validate_review_output(
            json.dumps(
                {
                    "issues": [{"message": "missing index"}],
                    "reviewed_segments": 3,
                    "complete": True,
                }
            ),
            3,
        )


def test_run_review_returns_structured_results_in_block_order() -> None:
    segments = [
        _segment(0, "x" * 10, "德拉科等待着。"),
        _segment(1, "y" * 10, "哈利抬起头。"),
        _segment(2, "z" * 10, "他们离开了。"),
        _segment(3, "w" * 10, "火车开动了。"),
    ]
    client = ReviewClient()
    results = review_blocks.run_review(client, segments, budget=40, measure=len, workers=2)
    assert [result["segments"] for result in results] == [[0, 1], [2, 3]]
    assert [result["reviewed_segments"] for result in results] == [2, 2]
    assert [result["complete"] for result in results] == [True, True]
    assert [result["start"] for result in results] == [0, 2]


def test_run_review_builds_a_prompt_with_source_and_target() -> None:
    segments = [_segment(0, "Draco waited.", "德拉科等待着。")]
    client = ReviewClient()
    review_blocks.run_review(client, segments, budget=100, workers=1)
    prompt = client.calls[0]
    assert "TASK: REVIEW" in prompt
    assert "SOURCE: Draco waited." in prompt
    assert "TARGET: 德拉科等待着。" in prompt
    assert "reviewed_segments" in prompt


def test_run_review_accepts_an_object_client() -> None:
    segments = [_segment(0, "One.", "一。")]
    client = ObjectClient(_payload([0]))
    results = review_blocks.run_review(client, segments, budget=100, workers=1)
    assert results[0]["complete"] is True
    assert results[0]["reviewed_segments"] == 1
    assert len(client.prompts) == 1


def test_run_review_sorts_issues_deterministically() -> None:
    segments = [_segment(i, f"Segment {i}.", f"第{i}段。") for i in range(3)]
    client = ReviewClient(
        lambda indices: _payload(
            indices,
            issues=[
                {"segment_index": indices[-1], "message": "后段问题"},
                {"segment_index": indices[0], "message": "前段问题"},
            ],
        )
    )
    first = review_blocks.run_review(client, segments, budget=100, workers=1)
    second_client = ReviewClient(
        lambda indices: _payload(
            indices,
            issues=[
                {"segment_index": indices[0], "message": "前段问题"},
                {"segment_index": indices[-1], "message": "后段问题"},
            ],
        )
    )
    second = review_blocks.run_review(second_client, segments, budget=100, workers=1)
    assert [issue["segment_index"] for issue in first[0]["issues"]] == [0, 2]
    assert first[0]["issues"] == second[0]["issues"]


def test_run_review_bisects_invalid_block_output() -> None:
    segments = [_segment(i, f"Segment {i}.", f"第{i}段。") for i in range(3)]
    client = ReviewClient(
        lambda indices: _payload(indices[:1]) if len(indices) > 1 else _payload(indices)
    )
    results = review_blocks.run_review(client, segments, budget=100, workers=1, max_bisect_depth=2)
    assert len(results) == 1
    result = results[0]
    assert result["segments"] == [0, 1, 2]
    assert result["reviewed_segments"] == 3
    assert result["complete"] is True
    assert result["stage"] == "bisected"
    assert [part["segments"] for part in result["parts"]] == [[0], [1], [2]]
    assert client.call_count() == 5
    assert sum(1 for prompt in client.calls if len(_prompt_indices(prompt)) > 1) == 2


def test_run_review_bounds_bisection_depth_and_falls_back_per_segment() -> None:
    segments = [_segment(i, f"Segment {i}.", f"第{i}段。") for i in range(8)]
    client = ReviewClient(lambda indices: _payload([]))
    results = review_blocks.run_review(
        client,
        segments,
        budget=100,
        workers=1,
        max_bisect_depth=1,
        max_segment_retries=0,
    )
    result = results[0]
    assert result["complete"] is False
    assert result["reviewed_segments"] == 0
    assert len(result["parts"]) == 8
    assert client.call_count() == 9
    assert all(part["complete"] is False for part in result["parts"])


def test_run_review_bounds_per_segment_retries() -> None:
    segments = [_segment(0, "One.", "一。")]
    invalid = _payload([0], complete=False)
    valid = _payload([0])
    client = SequenceClient([invalid, valid])
    results = review_blocks.run_review(
        client, segments, budget=100, workers=1, max_segment_retries=1
    )
    assert results[0]["complete"] is True
    assert results[0]["reviewed_segments"] == 1
    assert results[0]["attempts"] == 2
    assert len(client.calls) == 2


def test_run_review_stops_after_the_segment_retry_limit() -> None:
    segments = [_segment(0, "One.", "一。")]
    invalid = _payload([0], complete=False)
    client = SequenceClient([invalid, invalid, invalid])
    results = review_blocks.run_review(
        client, segments, budget=100, workers=1, max_segment_retries=2
    )
    assert results[0]["complete"] is False
    assert results[0]["error"]
    assert results[0]["attempts"] == 3
    assert len(client.calls) == 3


def test_run_review_runs_blocks_in_parallel_with_a_configured_worker_count() -> None:
    segments = [_segment(0, "One.", "一。"), _segment(1, "Two.", "二。")]
    barrier = threading.Barrier(2)

    class BarrierClient:
        def __init__(self) -> None:
            self.active = 0
            self.max_active = 0
            self._lock = threading.Lock()

        def __call__(self, prompt: str) -> str:
            with self._lock:
                self.active += 1
                self.max_active = max(self.max_active, self.active)
            try:
                barrier.wait(timeout=2)
                return _payload(_prompt_indices(prompt))
            finally:
                with self._lock:
                    self.active -= 1

    client = BarrierClient()
    review_blocks.run_review(client, segments, budget=2, measure=lambda text: 1, workers=2)
    assert client.max_active == 2


def test_run_review_with_one_worker_serializes_blocks() -> None:
    segments = [_segment(i, f"Segment {i}.", f"第{i}段。") for i in range(3)]

    class SlowClient:
        def __init__(self) -> None:
            self.active = 0
            self.max_active = 0
            self._lock = threading.Lock()

        def __call__(self, prompt: str) -> str:
            with self._lock:
                self.active += 1
                self.max_active = max(self.max_active, self.active)
            try:
                time.sleep(0.02)
                return _payload(_prompt_indices(prompt))
            finally:
                with self._lock:
                    self.active -= 1

    client = SlowClient()
    review_blocks.run_review(client, segments, budget=2, measure=lambda text: 1, workers=1)
    assert client.max_active == 1


def test_run_review_rejects_a_non_positive_worker_count() -> None:
    with pytest.raises(ValueError, match="workers"):
        review_blocks.run_review(
            ReviewClient(), [_segment(0, "One.", "一。")], budget=100, workers=0
        )


def test_run_review_reads_segments_from_tmp_path_chapter_state(tmp_path: Path) -> None:
    chapter = {
        "chapter": 1,
        "title": "第一章 开端",
        "heading_level": 1,
        "segments": [
            _segment(0, "Draco waited.", "德拉科等待着。"),
            _segment(1, "Harry looked up.", "哈利抬起头。"),
        ],
    }
    path = segment_state.save_chapter(tmp_path / "source" / "chapters" / "ch-01.json", chapter)
    loaded = segment_state.load_chapter(path)
    client = ReviewClient()
    results = review_blocks.run_review(client, loaded["segments"], budget=100, workers=1)
    assert results[0]["reviewed_segments"] == 2
    assert results[0]["complete"] is True
    assert results[0]["segments"] == [0, 1]


def test_build_review_prompt_requests_optional_subject_and_proposal() -> None:
    prompt = review_blocks.build_review_prompt([_segment(0, "Draco waited.", "德拉科等待着。")])
    assert "subject" in prompt
    assert "proposal" in prompt


def test_validate_review_output_preserves_optional_subject_and_proposal() -> None:
    issue = {
        "segment_index": 0,
        "message": "称呼漂移。",
        "subject": "Draco",
        "proposal": "统一译为德拉科。",
    }
    payload = json.dumps(
        {"issues": [issue], "reviewed_segments": 1, "complete": True},
        ensure_ascii=False,
    )
    result = review_blocks.validate_review_output(payload, 1)
    assert result["issues"] == [issue]


def test_validate_review_output_rejects_invalid_optional_fields() -> None:
    for field in ("subject", "proposal"):
        payload = json.dumps(
            {
                "issues": [{"segment_index": 0, "message": "问题。", field: ""}],
                "reviewed_segments": 1,
                "complete": True,
            },
            ensure_ascii=False,
        )
        with pytest.raises(review_blocks.ReviewProtocolError, match=field):
            review_blocks.validate_review_output(payload, 1)


def test_validate_review_output_accepts_boundary_only_json_repairs() -> None:
    payload = {"issues": [], "reviewed_segments": 2, "complete": True}
    strict = json.dumps(payload)
    for candidate in (
        f"```json\n{strict}\n```",
        strict[:-1],
        strict + "}",
    ):
        result = review_blocks.validate_review_output(candidate, 2)
        assert result["reviewed_segments"] == 2
        assert result["issues"] == []


def test_validate_review_output_rejects_structural_json_repair() -> None:
    broken = '{"issues": [{"segment_index": 0, "message": "问题"'
    with pytest.raises(review_blocks.ReviewProtocolError, match="structural"):
        review_blocks.validate_review_output(broken, 1)


def test_run_review_bisects_to_singletons_by_default() -> None:
    segments = [_segment(i, f"Segment {i}.", f"第{i}段。") for i in range(8)]
    client = ReviewClient(
        lambda indices: _payload(indices[:1]) if len(indices) > 1 else _payload(indices)
    )
    results = review_blocks.run_review(client, segments, budget=100, workers=1)
    result = results[0]
    assert result["complete"] is True
    assert result["reviewed_segments"] == 8
    assert result["stage"] == "bisected"
    assert len(result["parts"]) == 8
    assert client.call_count() == 15


def test_run_review_persists_recovery_traces_with_raw_responses(tmp_path: Path) -> None:
    segments = [_segment(0, "One.", "一。"), _segment(1, "Two.", "二。")]
    client = ReviewClient(
        lambda indices: _payload(indices[:1]) if len(indices) > 1 else _payload(indices)
    )
    trace_dir = tmp_path / "traces"
    results = review_blocks.run_review(client, segments, budget=100, workers=1, trace_dir=trace_dir)
    assert results[0]["complete"] is True
    traces = list(trace_dir.glob("*.json"))
    assert len(traces) == 1
    data = json.loads(traces[0].read_text(encoding="utf-8"))
    rejected = [event for event in data["events"] if event["event"] == "rejected"]
    assert rejected
    assert rejected[0]["raw"]
    assert rejected[0]["error"]


def test_validate_review_output_drops_no_issue_observations() -> None:
    payload = json.dumps(
        {
            "issues": [
                {
                    "segment_index": 0,
                    "message": "Source and target match; no issue.",
                    "proposal": "No change needed.",
                },
                {
                    "segment_index": 1,
                    "message": "称呼漂移：同一人物前后不一致。",
                    "proposal": "统一为德拉科妮娅。",
                },
            ],
            "reviewed_segments": 2,
            "complete": True,
        },
        ensure_ascii=False,
    )
    result = review_blocks.validate_review_output(payload, 2)
    assert result["issues"] == [
        {
            "segment_index": 1,
            "message": "称呼漂移：同一人物前后不一致。",
            "proposal": "统一为德拉科妮娅。",
        }
    ]


def test_build_review_prompt_includes_profile_rules() -> None:
    prompt = review_blocks.build_review_prompt(
        [_segment(0, "Draco waited.", "德拉科妮娅等待着。")],
        rules="性转马尔福：全名德拉科妮娅·马尔福，代词她。",
    )
    assert "PROFILE RULES (must follow):" in prompt
    assert "德拉科妮娅·马尔福" in prompt
    assert "TARGET: 德拉科妮娅等待着。" in prompt


def test_block_cache_key_changes_with_profile_rules() -> None:
    block = [_segment(0, "One.", "一。")]
    first = review_blocks.block_cache_key(block, rules="rule A")
    second = review_blocks.block_cache_key(block, rules="rule B")
    assert first != second
    assert review_blocks.block_cache_key(block, rules="rule A") == first


def test_run_review_respects_the_total_call_budget() -> None:
    segments = [_segment(i, f"Segment {i}.", f"第{i}段。") for i in range(8)]
    client = ReviewClient(lambda indices: _payload([]))
    results = review_blocks.run_review(
        client,
        segments,
        budget=100,
        workers=1,
        max_calls=3,
        max_segment_retries=0,
    )
    result = results[0]
    assert result["complete"] is False
    assert client.call_count() <= 3
    assert any("budget exhausted" in (part.get("error") or "") for part in result["parts"])


def test_run_review_limit_blocks_reviews_only_the_prefix() -> None:
    segments = [_segment(i, f"Segment {i}.", f"第{i}段。") for i in range(4)]
    client = ReviewClient()
    results = review_blocks.run_review(
        client, segments, budget=4, measure=lambda text: 1, workers=1, limit_blocks=2
    )
    assert len(results) == 2
    assert results[0]["segments"] == [0, 1]
    assert results[1]["segments"] == [2, 3]


def test_validate_review_output_keeps_real_issue_that_mentions_no_issue() -> None:
    issue = {
        "segment_index": 0,
        "message": "The target adds 'no issue' as dialogue, which the source does not contain.",
        "proposal": "Remove the added phrase.",
    }
    payload = json.dumps(
        {"issues": [issue], "reviewed_segments": 1, "complete": True}, ensure_ascii=False
    )
    result = review_blocks.validate_review_output(payload, 1)
    assert result["issues"] == [issue]


def test_run_review_injects_relevant_glossary_terms() -> None:
    segments = [_segment(0, "Kwikspell letter.", "速成咒术课程的信。")]
    client = ReviewClient()
    review_blocks.run_review(
        client,
        segments,
        budget=100,
        workers=1,
        glossary_terms=[{"source": "Kwikspell", "target": "速成咒术课程"}],
    )
    assert any("GLOSSARY" in prompt and "速成咒术课程" in prompt for prompt in client.calls)


def test_build_review_prompt_requires_sentence_level_fidelity() -> None:
    prompt = review_blocks.build_review_prompt(
        [_segment(0, "Don't you dare, levicor....", "“你敢！利维科……”")]
    )
    for phrase in ("omission", "addition", "mistranslation", "semantic reversal"):
        assert phrase in prompt
    assert "sentence-level fidelity" in prompt
    assert "only cross-chapter" not in prompt


def test_no_issue_rejects_chinese_confirmation_entries() -> None:
    assert review_blocks._is_no_issue(
        {"message": "“女贞路”对应 Privet Drive，正确。", "proposal": "无需修改。"}
    )
    assert review_blocks._is_no_issue(
        {"message": "译文可接受。", "proposal": "无需修改，达力正确。"}
    )
    assert review_blocks._is_no_issue({"message": "译名正确。", "proposal": "保持不变"})
    assert not review_blocks._is_no_issue(
        {
            "message": "原文是 Privet Drive，译文写成女贞路，术语表要求女贞路。",
            "proposal": "改为女贞路。",
        }
    )


def test_plan_blocks_caps_segments_per_block() -> None:
    segments = [_segment(i, "x") for i in range(7)]
    blocks = review_blocks.plan_blocks(segments, 100, measure=len, max_segments=3)
    assert [[segment["index"] for segment in block] for block in blocks] == [
        [0, 1, 2],
        [3, 4, 5],
        [6],
    ]


def test_plan_blocks_rejects_a_non_positive_max_segments() -> None:
    with pytest.raises(ValueError, match="max_segments"):
        review_blocks.plan_blocks([_segment(0, "x")], 10, measure=len, max_segments=0)


def test_block_cache_key_binds_model_identity() -> None:
    block = [_segment(0, "Draco waited.", "德拉科等待着。")]
    first = review_blocks.block_cache_key(block, rules="rules", identity="model-a")
    second = review_blocks.block_cache_key(block, rules="rules", identity="model-b")
    assert first != second


def test_run_review_reuses_cache_only_for_the_same_identity(tmp_path: Path) -> None:
    segments = [_segment(0, "Draco waited.", "德拉科等待着。")]
    first_client = ReviewClient()
    review_blocks.run_review(
        first_client,
        segments,
        budget=100,
        workers=1,
        cache_dir=tmp_path,
        cache_identity="model-a",
    )
    cached_client = ReviewClient()
    review_blocks.run_review(
        cached_client,
        segments,
        budget=100,
        workers=1,
        cache_dir=tmp_path,
        cache_identity="model-a",
    )
    assert cached_client.calls == []

    other_client = ReviewClient()
    review_blocks.run_review(
        other_client,
        segments,
        budget=100,
        workers=1,
        cache_dir=tmp_path,
        cache_identity="model-b",
    )
    assert len(other_client.calls) == 1


def test_review_glossary_renders_gender_and_notes() -> None:
    text = review_blocks._glossary_text(
        [
            {
                "source": "Dracaena",
                "target": "德拉科妮娅",
                "aliases": ["Dracaena"],
                "gender": "female",
                "notes": "女性德拉科；代词她。",
            }
        ]
    )
    assert "gender: female" in text
    assert "note: 女性德拉科" in text


def test_block_cache_key_changes_with_glossary_metadata() -> None:
    block = [_segment(0, "Dracaena waited.", "德拉科妮娅等待着。")]
    first = review_blocks.block_cache_key(
        block,
        glossary=review_blocks._glossary_text(
            [{"source": "Dracaena", "target": "德拉科妮娅", "gender": "female"}]
        ),
    )
    second = review_blocks.block_cache_key(
        block,
        glossary=review_blocks._glossary_text(
            [{"source": "Dracaena", "target": "德拉科妮娅", "gender": "male"}]
        ),
    )
    assert first != second
