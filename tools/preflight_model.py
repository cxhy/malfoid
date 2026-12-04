#!/usr/bin/env python3
"""Probe the model endpoint for concurrency before launching parallel jobs.

Usage:
    .venv/bin/python tools/preflight_model.py
    .venv/bin/python tools/preflight_model.py --effort none --max-tokens 512

Sends one small request, then measures two-way and four-way concurrency against
the same number of sequential calls, and compares wall time. A serial endpoint
gains nothing from workers > 1 and will queue parallel callers, so the report
recommends the highest worker count whose measured gain clears its threshold.

The endpoint supports at most four concurrent requests; the probe never
recommends more than ``MAX_WORKERS``. The review runner calls
:func:`recommend_workers` when ``--workers`` is not given, so the probe result
is passed to the review workers automatically.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

from model_api import call, load_config

PROMPT = "请写一段约 200 字的中文，描述雨夜街道。只输出正文。"
MAX_WORKERS = 4
PARALLEL_GAIN = 1.6
FOUR_WAY_GAIN = 2.4


def _timed_call(base: str, key: str, model: str, effort: str, max_tokens: int) -> float:
    started = time.time()
    text, _ = call(base, key, model, PROMPT, effort, max_tokens, attempts=1)
    elapsed = time.time() - started
    if not str(text).strip():
        raise RuntimeError("probe returned empty text")
    return elapsed


def _probe_level(
    base: str,
    key: str,
    model: str,
    effort: str,
    max_tokens: int,
    workers: int,
) -> dict:
    """Compare ``workers`` concurrent calls against the same number sequential."""
    started = time.time()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(
            pool.map(
                lambda _: _timed_call(base, key, model, effort, max_tokens),
                range(workers),
            )
        )
    concurrent = time.time() - started

    started = time.time()
    for _ in range(workers):
        _timed_call(base, key, model, effort, max_tokens)
    sequential = time.time() - started

    gain = sequential / concurrent if concurrent > 0 else 0
    return {
        "workers": workers,
        "concurrent_seconds": round(concurrent, 2),
        "sequential_seconds": round(sequential, 2),
        "parallel_gain": round(gain, 2),
    }


def probe(
    model: str,
    effort: str = "none",
    max_tokens: int = 512,
    *,
    base: str | None = None,
    key: str | None = None,
) -> dict:
    """Measure single/two-way/four-way latency and recommend workers.

    The probe asks for a short realistic completion (~200 Chinese characters),
    because a tiny reply is latency-bound and hides throughput gain.
    """
    if base is None or key is None:
        base, key = load_config()
    single = _timed_call(base, key, model, effort, max_tokens)
    two_way = _probe_level(base, key, model, effort, max_tokens, 2)
    four_way = _probe_level(base, key, model, effort, max_tokens, 4)

    if four_way["parallel_gain"] >= FOUR_WAY_GAIN:
        mode = "parallel"
        workers = 4
    elif two_way["parallel_gain"] >= PARALLEL_GAIN:
        mode = "parallel"
        workers = 2
    else:
        mode = "serial"
        workers = 1
    return {
        "single_seconds": round(single, 2),
        "two_way": two_way,
        "four_way": four_way,
        "mode": mode,
        "max_workers": MAX_WORKERS,
        "recommended_workers": workers,
    }


def recommend_workers(
    model: str,
    effort: str = "none",
    max_tokens: int = 512,
    *,
    base: str | None = None,
    key: str | None = None,
) -> int:
    """Return the worker count recommended by the endpoint probe."""
    return int(probe(model, effort, max_tokens, base=base, key=key)["recommended_workers"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model",
        default=os.environ.get("MALFOID_MODEL", "DeepSeek-V4.1-Flash-1017-TensorFold-Zig"),
    )
    parser.add_argument("--effort", default="none")
    parser.add_argument("--max-tokens", type=int, default=512)
    args = parser.parse_args()
    print(json.dumps(probe(args.model, args.effort, args.max_tokens), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
