"""Fetching the snapshot sources, with the Google APIs faked."""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest

from openjarvis.snapshot.fetch import calendar_window, fetch_calendar, fetch_inbox
from openjarvis.snapshot.model import NotConnected

NOW = datetime(2026, 12, 15, 10, 42, tzinfo=ZoneInfo("Europe/Athens"))


@pytest.fixture
def fake_google(monkeypatch):
    calls = []
    responses = {}

    def fake_call(fn, _path, *args, **kwargs):
        calls.append((fn.__name__, args, kwargs))
        value = responses[fn.__name__]
        return value(*args, **kwargs) if callable(value) else value

    monkeypatch.setattr(
        "openjarvis.connectors.google_auth.call_with_refresh", fake_call
    )
    monkeypatch.setattr(
        "openjarvis.connectors.gcalendar.GCalendarConnector.is_connected",
        lambda self: True,
    )
    monkeypatch.setattr(
        "openjarvis.connectors.gmail.GmailConnector.is_connected", lambda self: True
    )
    monkeypatch.setattr(
        "openjarvis.snapshot.fetch.resolve_timezone",
        lambda configured="": ("Europe/Athens", ZoneInfo("Europe/Athens")),
    )
    return calls, responses


def test_calendar_window_covers_today_through_next_sunday():
    start, end = calendar_window(NOW)
    assert start.isoformat().startswith("2026-12-15T00:00")
    assert end.isoformat().startswith("2026-12-28T00:00")


def test_fetch_calendar_uses_window_and_lists_every_calendar(fake_google):
    calls, responses = fake_google
    responses["_gcal_api_calendars_list"] = {"items": [{"id": "primary"}]}
    responses["_gcal_api_events_list"] = {
        "items": [
            {
                "id": "e1",
                "summary": "Dentist",
                "start": {"dateTime": "2026-12-15T14:00:00+02:00"},
                "end": {"dateTime": "2026-12-15T15:00:00+02:00"},
            }
        ]
    }
    data = fetch_calendar(NOW)
    assert [e["summary"] for e in data.events] == ["Dentist"]
    assert data.first_day.isoformat() == "2026-12-15"
    assert data.last_day.isoformat() == "2026-12-27"
    kw = next(k for n, _, k in calls if n == "_gcal_api_events_list")
    assert kw["max_results"] == 250 and kw["time_min"] < kw["time_max"]


def _meta(msg_id, sender, subject, when_ms):
    return {
        "id": msg_id,
        "internalDate": str(when_ms),
        "payload": {
            "headers": [
                {"name": "From", "value": sender},
                {"name": "Subject", "value": subject},
                {"name": "Date", "value": "Mon, 1 Jan 2001 00:00:00 +0000"},
            ]
        },
    }


def test_fetch_inbox_reads_count_and_metadata_only(fake_google):
    calls, responses = fake_google
    responses["_gmail_api_label"] = {"messagesUnread": 38}
    responses["_gmail_api_list_messages"] = {
        "messages": [{"id": f"m{i}"} for i in range(15)]
    }
    ms = int(datetime(2026, 12, 15, 8, 31, tzinfo=timezone.utc).timestamp() * 1000)
    responses["_gmail_api_get_message_metadata"] = lambda mid: _meta(
        mid, '"Anna Smith" <anna@example.com>', "Call 3125551234 " + "x" * 200, ms
    )
    data = fetch_inbox(15)
    assert data.unread_total == 38 and len(data.newest) == 15
    first = data.newest[0]
    assert first.sender == "Anna Smith"
    assert "3125551234" not in first.subject and len(first.subject) <= 100
    assert first.received.hour == 10 and first.received.minute == 31  # Athens
    names = [n for n, _, _ in calls]
    assert names.count("_gmail_api_get_message_metadata") == 15
    assert "_gmail_api_get_message" not in names
    list_kw = next(k for n, _, k in calls if n == "_gmail_api_list_messages")
    assert list_kw["query"] == 'is:unread label:"INBOX"'
    assert list_kw["max_results"] == 15
    # Raw metadata kept in order for gmail_list_unread; 15 of 38 is partial.
    assert [m["id"] for m in data.messages] == [f"m{i}" for i in range(15)]
    assert data.messages[0]["payload"]["headers"][0]["value"].endswith(
        "<anna@example.com>"
    )
    assert data.listed_all is False


def test_fetch_inbox_never_backs_off(fake_google, monkeypatch):
    _, responses = fake_google
    request = httpx.Request("GET", "https://gmail.test/x")
    monkeypatch.setattr(
        "openjarvis.connectors.gmail.httpx.get",
        lambda *a, **k: httpx.Response(429, request=request),
    )
    slept = []
    monkeypatch.setattr("openjarvis.connectors.gmail.time.sleep", slept.append)
    from openjarvis.connectors.gmail import _gmail_api_label

    responses["_gmail_api_label"] = lambda *a, **k: _gmail_api_label("tok", "INBOX")
    with pytest.raises(httpx.HTTPStatusError):
        fetch_inbox(15)
    assert slept == []


def test_fetch_raises_not_connected(monkeypatch):
    monkeypatch.setattr(
        "openjarvis.connectors.gcalendar.GCalendarConnector.is_connected",
        lambda self: False,
    )
    monkeypatch.setattr(
        "openjarvis.connectors.gmail.GmailConnector.is_connected", lambda self: False
    )
    with pytest.raises(NotConnected):
        fetch_calendar(NOW)
    with pytest.raises(NotConnected):
        fetch_inbox(15)


def test_fetch_inbox_skips_message_without_received_time(fake_google):
    _, responses = fake_google
    responses["_gmail_api_label"] = {"messagesUnread": 2}
    responses["_gmail_api_list_messages"] = {"messages": [{"id": "a"}, {"id": "b"}]}
    ms = int(datetime(2026, 12, 15, 8, 31, tzinfo=timezone.utc).timestamp() * 1000)

    def meta(mid):
        msg = _meta(mid, "Anna <a@example.com>", "Hi", ms)
        if mid == "a":
            del msg["internalDate"]
        return msg

    responses["_gmail_api_get_message_metadata"] = meta
    data = fetch_inbox(15)
    assert data.unread_total == 2 and len(data.newest) == 1
    assert data.newest[0].received.year == 2026
    # Every listed message stays available to the tools, in order.
    assert [m["id"] for m in data.messages] == ["a", "b"]
    assert data.listed_all is True


def test_fetch_inbox_more_pages_is_not_complete(fake_google):
    _, responses = fake_google
    responses["_gmail_api_label"] = {"messagesUnread": 2}
    responses["_gmail_api_list_messages"] = {
        "messages": [{"id": "a"}],
        "nextPageToken": "p2",
    }
    responses["_gmail_api_get_message_metadata"] = lambda mid: _meta(
        mid, "Anna <a@example.com>", "Hi", 1765787460000
    )
    assert fetch_inbox(15).listed_all is False
