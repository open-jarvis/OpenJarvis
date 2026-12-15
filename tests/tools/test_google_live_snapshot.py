"""Calendar and inbox reads answered from the conversation snapshot."""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from openjarvis.snapshot import service as svc
from openjarvis.tools.google_live import (
    CalendarEventsTodayTool,
    CalendarListEventsTool,
    GmailListUnreadTool,
)


def _event(title: str, day: str) -> Dict[str, Any]:
    return {
        "id": title,
        "summary": title,
        "start": {"date": day},
        "end": {"date": day},
        "_calendar_id": "primary",
    }


def _message(n: int) -> Dict[str, Any]:
    return {
        "id": f"m{n}",
        "threadId": f"t{n}",
        "snippet": f"snippet {n}",
        "payload": {
            "headers": [
                {"name": "From", "value": f"Sender {n} <s{n}@example.com>"},
                {"name": "Subject", "value": f"Subject {n}"},
                {"name": "Date", "value": "Tue, 15 Dec 2026 09:00:00 +0200"},
            ]
        },
    }


class StubService:
    def __init__(self, events=None, messages=None):
        self.events, self.messages = events, messages
        self.windows: List[tuple] = []
        self.limits: List[int] = []

    def calendar_events(self, start, end):
        self.windows.append((start, end))
        return None if self.events is None else [dict(e) for e in self.events]

    def unread_messages(self, limit):
        self.limits.append(limit)
        return None if self.messages is None else self.messages[:limit]


@pytest.fixture
def fake_google(monkeypatch):
    calls: List[tuple] = []
    responses: Dict[str, Any] = {}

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
    return calls, responses


@pytest.fixture
def stub(monkeypatch):
    def install(service):
        monkeypatch.setattr(svc, "_service", service)
        return service

    yield install


def test_weekend_answered_without_google(fake_google, stub):
    calls, _ = fake_google
    service = stub(StubService(events=[_event("trip", "2026-12-19")]))
    result = CalendarListEventsTool().execute(period="this_weekend")
    assert calls == []
    assert result.success and result.metadata["source"] == "snapshot"
    assert result.content.startswith("Covering ")
    assert "trip" in result.content and "Event ID: trip" in result.content
    ((start, end),) = service.windows
    assert start < end


def test_snapshot_and_live_give_the_same_text(fake_google, stub):
    calls, responses = fake_google
    events = [_event("trip", "2026-12-19"), _event("brunch", "2026-12-20")]
    responses["_gcal_api_calendars_list"] = {"items": [{"id": "primary"}]}
    responses["_gcal_api_events_list"] = lambda cal_id, **kw: {
        "items": [{k: v for k, v in e.items() if k != "_calendar_id"} for e in events]
    }
    live = CalendarListEventsTool().execute(period="next_week")
    assert calls  # really went to Google
    stub(StubService(events=events))
    served = CalendarListEventsTool().execute(period="next_week")
    assert served.content == live.content
    assert served.metadata["count"] == live.metadata["count"] == 2
    assert "source" not in live.metadata


def test_a_named_calendar_stays_live(fake_google, stub):
    calls, responses = fake_google
    responses["_gcal_api_events_list"] = {"items": []}
    service = stub(StubService(events=[_event("trip", "2026-12-19")]))
    result = CalendarListEventsTool().execute(period="this_weekend", calendar_id="work")
    assert service.windows == []
    assert [c[0] for c in calls] == ["_gcal_api_events_list"]
    assert "source" not in result.metadata


def test_uncovered_request_goes_live(fake_google, stub):
    calls, responses = fake_google
    responses["_gcal_api_calendars_list"] = {"items": [{"id": "primary"}]}
    responses["_gcal_api_events_list"] = {"items": []}
    stub(StubService(events=None))
    result = CalendarListEventsTool().execute(days=30)
    assert calls and result.success
    assert "source" not in result.metadata


def test_more_than_the_live_cap_goes_live(fake_google, stub):
    calls, responses = fake_google
    responses["_gcal_api_calendars_list"] = {"items": [{"id": "primary"}]}
    responses["_gcal_api_events_list"] = {"items": []}
    stub(StubService(events=[_event(f"e{i}", "2026-12-16") for i in range(101)]))
    CalendarListEventsTool().execute(period="tomorrow")
    assert calls


def test_no_service_means_live(fake_google, stub):
    calls, responses = fake_google
    responses["_gcal_api_calendars_list"] = {"items": [{"id": "primary"}]}
    responses["_gcal_api_events_list"] = {"items": []}
    stub(None)
    result = CalendarEventsTodayTool().execute()
    assert calls and result.content == "No events today."


def test_today_answered_from_snapshot(fake_google, stub):
    calls, _ = fake_google
    stub(StubService(events=[]))
    result = CalendarEventsTodayTool().execute()
    assert calls == []
    assert result.content == "No events today."
    assert result.metadata == {"count": 0, "source": "snapshot"}


def test_unread_answered_from_snapshot(fake_google, stub):
    calls, responses = fake_google
    messages = [_message(i) for i in range(3)]
    responses["_gmail_api_list_messages"] = {
        "messages": [{"id": m["id"]} for m in messages]
    }
    responses["_gmail_api_get_message"] = lambda msg_id: next(
        m for m in messages if m["id"] == msg_id
    )
    live = GmailListUnreadTool().execute(max_results=3)
    calls.clear()
    service = stub(StubService(messages=messages))
    served = GmailListUnreadTool().execute(max_results=3)
    assert calls == []
    assert service.limits == [3]
    assert served.content == live.content
    assert "Message ID: m0" in served.content and "Thread ID: t2" in served.content
    assert served.metadata == {"count": 3, "source": "snapshot"}


def test_unread_default_limit_and_empty_inbox(fake_google, stub):
    calls, _ = fake_google
    service = stub(StubService(messages=[]))
    result = GmailListUnreadTool().execute()
    assert calls == [] and service.limits == [10]
    assert result.content == "No unread emails."


def test_other_labels_stay_live(fake_google, stub):
    calls, responses = fake_google
    responses["_gmail_api_list_messages"] = {"messages": []}
    service = stub(StubService(messages=[_message(0)]))
    GmailListUnreadTool().execute(label="Work")
    assert service.limits == [] and calls
    calls.clear()
    GmailListUnreadTool().execute(label="inbox")
    assert service.limits == [10] and calls == []


def test_unread_not_covered_goes_live(fake_google, stub):
    calls, responses = fake_google
    responses["_gmail_api_list_messages"] = {"messages": []}
    stub(StubService(messages=None))
    GmailListUnreadTool().execute(max_results=20)
    assert calls
