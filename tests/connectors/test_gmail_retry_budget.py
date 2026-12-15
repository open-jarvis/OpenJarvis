"""Bounded Gmail rate-limit backoff for interactive reads."""

from __future__ import annotations

import httpx
import pytest

from openjarvis.connectors import gmail
from openjarvis.connectors.gmail import _gmail_get, gmail_retry_budget


@pytest.fixture
def rate_limited(monkeypatch):
    calls = []
    slept = []

    def fake_get(url, **kwargs):
        calls.append(url)
        return httpx.Response(429, request=httpx.Request("GET", url))

    monkeypatch.setattr(gmail.httpx, "get", fake_get)
    monkeypatch.setattr(gmail.time, "sleep", slept.append)
    return calls, slept


def test_budget_stops_backoff(rate_limited):
    calls, slept = rate_limited
    with gmail_retry_budget(3.0):
        with pytest.raises(httpx.HTTPStatusError):
            _gmail_get("https://x", "t", {})
    # first backoff (2-3 s) fits; the next (4+ s) does not
    assert len(slept) == 1 and 2.0 <= slept[0] < 3.0
    assert len(calls) == 2


def test_budget_is_shared_across_calls(rate_limited):
    calls, slept = rate_limited
    with gmail_retry_budget(3.0):
        for _ in range(3):
            with pytest.raises(httpx.HTTPStatusError):
                _gmail_get("https://x", "t", {})
    assert sum(slept) <= 3.0


def test_budget_zero_never_sleeps(rate_limited):
    calls, slept = rate_limited
    with gmail_retry_budget(0):
        with pytest.raises(httpx.HTTPStatusError):
            _gmail_get("https://x", "t", {})
    assert slept == [] and len(calls) == 1


def test_no_budget_keeps_six_attempts(rate_limited):
    calls, slept = rate_limited
    with pytest.raises(httpx.HTTPStatusError):
        _gmail_get("https://x", "t", {})
    assert len(calls) == 6
    assert len(slept) == 5


def test_budget_is_restored_after_exit(rate_limited):
    calls, _ = rate_limited
    with gmail_retry_budget(0):
        pass
    with pytest.raises(httpx.HTTPStatusError):
        _gmail_get("https://x", "t", {})
    assert len(calls) == 6


def test_metadata_and_label_requests(monkeypatch):
    seen = []

    def fake_get(url, token, params):
        seen.append((url, params))
        return httpx.Response(
            200, json={"ok": 1}, request=httpx.Request("GET", url)
        )

    monkeypatch.setattr(gmail, "_gmail_get", fake_get)
    assert gmail._gmail_api_get_message_metadata("t", "m1") == {"ok": 1}
    assert gmail._gmail_api_label("t", "INBOX") == {"ok": 1}
    assert seen[0][0].endswith("/messages/m1")
    assert seen[0][1]["format"] == "metadata"
    assert seen[0][1]["metadataHeaders"] == ["From", "Subject", "Date"]
    assert seen[1][0].endswith("/labels/INBOX")
