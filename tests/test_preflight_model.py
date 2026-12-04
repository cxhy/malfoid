"""Endpoint preflight tests (offline)."""

from __future__ import annotations

import preflight_model


def _stub_probe(monkeypatch, *, two_gain: float, four_gain: float) -> None:
    monkeypatch.setattr(preflight_model, "_timed_call", lambda *args, **kwargs: 0.5)

    def fake_level(base, key, model, effort, max_tokens, workers):
        gain = two_gain if workers == 2 else four_gain
        return {
            "workers": workers,
            "concurrent_seconds": 1.0,
            "sequential_seconds": gain,
            "parallel_gain": gain,
        }

    monkeypatch.setattr(preflight_model, "_probe_level", fake_level)


def test_probe_recommends_four_when_four_way_gain_clears_threshold(monkeypatch) -> None:
    _stub_probe(monkeypatch, two_gain=1.6, four_gain=preflight_model.FOUR_WAY_GAIN)
    result = preflight_model.probe("model", base="http://example.invalid", key="key")
    assert result["recommended_workers"] == 4
    assert result["mode"] == "parallel"
    assert result["max_workers"] == preflight_model.MAX_WORKERS


def test_probe_recommends_two_when_only_two_way_gain_clears_threshold(
    monkeypatch,
) -> None:
    _stub_probe(monkeypatch, two_gain=1.6, four_gain=2.0)
    result = preflight_model.probe("model", base="http://example.invalid", key="key")
    assert result["recommended_workers"] == 2


def test_probe_falls_back_to_serial_without_parallel_gain(monkeypatch) -> None:
    _stub_probe(monkeypatch, two_gain=1.0, four_gain=1.1)
    result = preflight_model.probe("model", base="http://example.invalid", key="key")
    assert result["recommended_workers"] == 1
    assert result["mode"] == "serial"


def test_recommend_workers_returns_the_probe_recommendation(monkeypatch) -> None:
    monkeypatch.setattr(
        preflight_model,
        "probe",
        lambda *args, **kwargs: {"mode": "parallel", "recommended_workers": 2},
    )
    assert preflight_model.recommend_workers("model") == 2
