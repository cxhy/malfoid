"""Model transport retry tests (offline)."""

from __future__ import annotations

import json
import urllib.error
from email.message import Message
from io import BytesIO

import model_transport
import pytest


class FakeResponse:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def read(self) -> bytes:
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _http_error(code: int, *, retry_after: str | None = None) -> urllib.error.HTTPError:
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError(
        "http://example.invalid/chat/completions",
        code,
        "error",
        headers,
        BytesIO(b"{}"),
    )


def _payload() -> dict:
    return {"choices": [{"message": {"content": "ok"}}]}


def test_retries_a_transient_status_then_succeeds(tmp_path, monkeypatch) -> None:
    calls = []
    responses = [_http_error(429), FakeResponse(_payload())]

    def fake_urlopen(request, timeout):
        calls.append(request)
        result = responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    sleeps = []
    monkeypatch.setattr(model_transport.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(model_transport.time, "sleep", sleeps.append)
    monkeypatch.setattr(model_transport.random, "uniform", lambda low, high: 1.0)

    event_log = tmp_path / "retry.jsonl"
    payload = model_transport.post_chat(
        "http://example.invalid",
        "key",
        {"model": "m"},
        10,
        attempts=3,
        event_log=event_log,
        label="translate",
    )
    assert payload == _payload()
    assert len(calls) == 2
    assert sleeps == [1.0]
    rows = [json.loads(line) for line in event_log.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["reason"] == "http_429"
    assert rows[0]["attempt"] == 1
    assert rows[0]["label"] == "translate"


def test_does_not_retry_a_permanent_status(monkeypatch) -> None:
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request)
        raise _http_error(400)

    monkeypatch.setattr(model_transport.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.HTTPError):
        model_transport.post_chat("http://example.invalid", "key", {}, 10, attempts=3)
    assert len(calls) == 1


def test_retry_after_header_sets_the_delay(monkeypatch) -> None:
    responses = [_http_error(503, retry_after="2"), FakeResponse(_payload())]

    def fake_urlopen(request, timeout):
        result = responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    sleeps = []
    monkeypatch.setattr(model_transport.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(model_transport.time, "sleep", sleeps.append)
    model_transport.post_chat("http://example.invalid", "key", {}, 10, attempts=3)
    assert sleeps == [2.0]


def test_attempts_one_disables_retries(monkeypatch) -> None:
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(request)
        raise _http_error(500)

    monkeypatch.setattr(model_transport.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.HTTPError):
        model_transport.post_chat("http://example.invalid", "key", {}, 10, attempts=1)
    assert len(calls) == 1


def test_classify_marks_transient_and_permanent_failures() -> None:
    assert model_transport.classify(_http_error(408)) == "http_408"
    assert model_transport.classify(_http_error(500)) == "http_500"
    assert model_transport.classify(_http_error(400)) is None
    assert model_transport.classify(TimeoutError()) == "timeout"
    assert model_transport.classify(ConnectionResetError()) == "connection"
    assert model_transport.classify(ValueError()) is None
