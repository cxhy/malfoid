"""Shared model transport with transient-error classification and retries.

Chat-completion requests are idempotent enough to resend, so transient provider
failures are retried with exponential backoff and jitter. Permanent failures
(bad request, auth, unknown URL, certificate, malformed JSON) are raised
immediately. Semantic protocol retries stay in the batch layer above this one;
the two multiply, so the default attempt count is deliberately small.

Environment overrides:
    MALFOID_RETRY_ATTEMPTS      total attempts, default 3
    MALFOID_RETRY_BASE_DELAY    first backoff seconds, default 1.0
    MALFOID_RETRY_MAX_DELAY     backoff cap, default 20.0
"""

from __future__ import annotations

import json
import os
import random
import socket
import ssl
import time
import urllib.error
import urllib.request
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

RETRYABLE_STATUS = {408, 409, 429}


def _int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def _float_env(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(0.0, float(raw))
    except ValueError:
        return default


def _status(error: BaseException) -> int | None:
    for attribute in ("code", "status"):
        value = getattr(error, attribute, None)
        if isinstance(value, int):
            return value
    return None


def classify(error: BaseException) -> str | None:
    """Return a retry reason, or ``None`` when the failure is permanent."""
    status = _status(error)
    if status is not None:
        if status in RETRYABLE_STATUS or 500 <= status <= 599:
            return f"http_{status}"
        return None
    reason = getattr(error, "reason", None) if isinstance(error, urllib.error.URLError) else None
    if reason is not None:
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return "timeout"
        if isinstance(reason, (ConnectionError, OSError)) and not isinstance(reason, ssl.SSLError):
            return "connection"
        return None
    if isinstance(error, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(error, ConnectionError):
        return "connection"
    return None


def _retry_after(error: BaseException) -> float | None:
    headers = getattr(error, "headers", None)
    if headers is None:
        return None
    value = headers.get("Retry-After") if hasattr(headers, "get") else None
    if not value:
        return None
    text = str(value).strip()
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        target = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    return max(0.0, target.timestamp() - time.time())


def _backoff(attempt: int) -> float:
    base = _float_env("MALFOID_RETRY_BASE_DELAY", 1.0)
    cap = _float_env("MALFOID_RETRY_MAX_DELAY", 20.0)
    delay = min(cap, base * (2 ** (attempt - 1)))
    return delay * random.uniform(0.5, 1.5)


def _log_retry(
    event_log: Path | None,
    *,
    label: str,
    attempt: int,
    attempts: int,
    reason: str,
    status: int | None,
    delay: float,
) -> None:
    if event_log is None:
        return
    row = {
        "ts": time.time(),
        "kind": "retry",
        "label": label,
        "attempt": attempt,
        "attempts": attempts,
        "reason": reason,
        "status": status,
        "delay": round(delay, 3),
    }
    event_log.parent.mkdir(parents=True, exist_ok=True)
    with event_log.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def post_chat(
    base_url: str,
    api_key: str,
    body: dict[str, Any],
    timeout: float,
    *,
    attempts: int | None = None,
    event_log: Path | None = None,
    label: str = "",
) -> dict[str, Any]:
    """POST one chat completion, retrying classified transient failures."""
    total = attempts or _int_env("MALFOID_RETRY_ATTEMPTS", 3)
    total = max(1, total)
    request = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    last_error: BaseException | None = None
    for attempt in range(1, total + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except BaseException as error:
            if isinstance(error, KeyboardInterrupt):
                raise
            reason = classify(error)
            if reason is None or attempt == total:
                raise
            last_error = error
            status = _status(error)
            retry_after = _retry_after(error)
            delay = retry_after if retry_after is not None else _backoff(attempt)
            _log_retry(
                event_log,
                label=label,
                attempt=attempt,
                attempts=total,
                reason=reason,
                status=status,
                delay=delay,
            )
            time.sleep(delay)
    if last_error is not None:
        raise last_error
    raise RuntimeError("model transport produced no response")
