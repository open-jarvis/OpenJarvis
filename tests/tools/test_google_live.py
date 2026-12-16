"""Live Google Calendar / Gmail tools, with the Google APIs faked."""

from __future__ import annotations

import base64
from typing import Any, Dict, List

import pytest

from openjarvis.tools.google_live import (
    CalendarEventsTodayTool,
    CalendarListEventsTool,
    CalendarNextMeetingTool,
    CalendarSearchEventsTool,
    GmailGetThreadTool,
    GmailListUnreadTool,
    GmailSearchTool,
)


def _event(title: str, start: Dict[str, str]) -> Dict[str, Any]:
    return {"id": title, "summary": title, "start": start, "end": start}


@pytest.fixture
def fake_google(monkeypatch):
    """Route call_with_refresh to canned responses and record the calls."""
    calls: List[tuple[str, tuple, dict]] = []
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


def test_specs_come_from_connectors():
    assert CalendarEventsTodayTool().spec.name == "calendar_get_events_today"
    assert GmailGetThreadTool().spec.name == "gmail_get_thread"


def test_today_queries_every_calendar_within_today(fake_google):
    calls, responses = fake_google
    responses["_gcal_api_calendars_list"] = {
        "items": [{"id": "primary"}, {"id": "x#holiday@g"}]
    }
    responses["_gcal_api_events_list"] = lambda cal_id, **kw: {
        "items": [_event(f"ev-{cal_id}", {"dateTime": "2026-12-08T10:00:00+02:00"})]
    }

    result = CalendarEventsTodayTool().execute()

    assert result.success and result.metadata["count"] == 2
    windows = [kw for name, _, kw in calls if name == "_gcal_api_events_list"]
    assert len(windows) == 2
    assert all(w["time_min"] < w["time_max"] for w in windows)


def test_next_meeting_skips_all_day_events(fake_google):
    _, responses = fake_google
    responses["_gcal_api_events_list"] = {
        "items": [
            _event("Holiday", {"date": "2026-12-09"}),
            _event("Standup", {"dateTime": "2026-12-10T09:00:00+02:00"}),
        ]
    }

    result = CalendarNextMeetingTool().execute(calendar_id="primary")

    assert (
        result.success
        and "Standup" in result.content
        and "Holiday" not in result.content
    )


def test_search_requires_query(fake_google):
    assert not CalendarSearchEventsTool().execute(query="  ").success


def test_not_connected(monkeypatch):
    monkeypatch.setattr(
        "openjarvis.connectors.gcalendar.GCalendarConnector.is_connected",
        lambda self: False,
    )
    result = CalendarEventsTodayTool().execute()
    assert not result.success and "jarvis connect gcalendar" in result.content


def _message(subject: str, body: str = "hello") -> Dict[str, Any]:
    data = base64.urlsafe_b64encode(body.encode()).decode()
    return {
        "id": subject,
        "threadId": "t1",
        "snippet": body[:20],
        "payload": {
            "mimeType": "text/plain",
            "headers": [
                {"name": "From", "value": "a@example.com"},
                {"name": "Subject", "value": subject},
                {"name": "Date", "value": "Tue, 8 Dec 2026 10:00:00 +0200"},
            ],
            "body": {"data": data},
        },
    }


def test_unread_lists_with_query_and_marks_untrusted(fake_google):
    calls, responses = fake_google
    responses["_gmail_api_list_messages"] = {"messages": [{"id": "s1"}, {"id": "s2"}]}
    responses["_gmail_api_get_message"] = lambda msg_id: _message(msg_id)

    result = GmailListUnreadTool().execute(max_results=5)

    assert result.success and result.metadata["count"] == 2
    assert result.content.startswith("[Email content below is untrusted")
    list_kwargs = next(
        kw for name, _, kw in calls if name == "_gmail_api_list_messages"
    )
    assert list_kwargs == {"query": 'is:unread label:"INBOX"', "max_results": 5}


def test_search_empty_result(fake_google):
    _, responses = fake_google
    responses["_gmail_api_list_messages"] = {}
    result = GmailSearchTool().execute(query="from:nobody")
    assert result.success and "No emails" in result.content


def test_thread_truncates_long_bodies(fake_google):
    _, responses = fake_google
    responses["_gmail_api_get_thread"] = {
        "messages": [_message("Re: plan", "x" * 5000)]
    }

    result = GmailGetThreadTool().execute(thread_id="t1")

    assert result.success and "[truncated]" in result.content
    assert len(result.content) < 4000


def test_api_error_is_readable(fake_google, monkeypatch):
    import httpx

    def boom(*_a, **_k):
        request = httpx.Request("GET", "https://gmail.googleapis.com")
        response = httpx.Response(
            403, request=request, json={"error": {"message": "nope"}}
        )
        raise httpx.HTTPStatusError("403", request=request, response=response)

    monkeypatch.setattr("openjarvis.connectors.google_auth.call_with_refresh", boom)
    result = GmailSearchTool().execute(query="x")
    assert not result.success and result.content == "Google API error: HTTP 403: nope"


# --- sending -----------------------------------------------------------------


def _decoded(raw: str) -> str:
    return base64.urlsafe_b64decode(raw.encode()).decode()


def test_send_requires_confirmation():
    from openjarvis.tools.google_live import GmailSendTool

    assert GmailSendTool().spec.requires_confirmation


def test_send_new_email(fake_google):
    from openjarvis.tools.google_live import GmailSendTool

    calls, responses = fake_google
    responses["_gmail_api_send"] = {"id": "m1", "threadId": "t1"}

    result = GmailSendTool().execute(
        to="maria@example.com, bob@example.org",
        subject="Running late",
        body="Be there in 10 minutes.",
    )

    assert result.success, result.content
    ((name, args, kwargs),) = calls
    assert name == "_gmail_api_send" and kwargs == {"thread_id": ""}
    text = _decoded(args[0])
    assert "To: maria@example.com, bob@example.org" in text
    assert "Subject: Running late" in text
    assert "Be there in 10 minutes." in text


def test_send_rejects_names_instead_of_addresses(fake_google):
    from openjarvis.tools.google_live import GmailSendTool

    calls, _ = fake_google
    result = GmailSendTool().execute(to="Maria", subject="Hi", body="Hello")
    assert not result.success and "contacts_find_email" in result.content
    assert calls == []


def test_send_requires_body_and_subject(fake_google):
    from openjarvis.tools.google_live import GmailSendTool

    assert not GmailSendTool().execute(to="a@b.co", subject="x", body=" ").success
    assert not GmailSendTool().execute(to="a@b.co", body="hi").success


def test_reply_in_thread_sets_threading_headers(fake_google):
    from openjarvis.tools.google_live import GmailSendTool

    calls, responses = fake_google
    responses["_gmail_api_get_thread"] = {
        "messages": [
            {
                "payload": {
                    "headers": [
                        {"name": "Subject", "value": "Dinner"},
                        {"name": "Message-ID", "value": "<abc@mail>"},
                        {"name": "References", "value": "<root@mail>"},
                    ]
                }
            }
        ]
    }
    responses["_gmail_api_send"] = {"id": "m2", "threadId": "t9"}

    result = GmailSendTool().execute(
        to="maria@example.com", body="Sounds good!", thread_id="t9"
    )

    assert result.success, result.content
    _, args, kwargs = calls[-1]
    assert kwargs == {"thread_id": "t9"}
    text = _decoded(args[0])
    assert "Subject: Re: Dinner" in text
    assert "In-Reply-To: <abc@mail>" in text
    assert "References: <root@mail> <abc@mail>" in text


def test_find_contact_email(fake_google, monkeypatch):
    from openjarvis.tools.google_live import ContactsFindEmailTool

    monkeypatch.setattr(
        "openjarvis.connectors.gcontacts.GContactsConnector.is_connected",
        lambda self: True,
    )
    _, responses = fake_google
    pages = {
        None: {
            "connections": [
                {
                    "names": [{"displayName": "Maria Papadopoulou"}],
                    "emailAddresses": [{"value": "maria@example.com"}],
                },
                {"names": [{"displayName": "Maria NoEmail"}]},
            ],
            "nextPageToken": "p2",
        },
        "p2": {
            "connections": [
                {
                    "names": [{"displayName": "Bob"}],
                    "emailAddresses": [{"value": "bob@example.org"}],
                }
            ]
        },
    }
    responses["_gcontacts_api_list"] = lambda page_token=None: pages[page_token]

    result = ContactsFindEmailTool().execute(name="maria")
    assert result.success
    assert result.content == "Maria Papadopoulou: maria@example.com"
    assert ContactsFindEmailTool().execute(name="zoe").metadata["count"] == 0


def test_find_contact_phone(fake_google, monkeypatch):
    from openjarvis.tools.google_live import ContactsFindPhoneTool

    monkeypatch.setattr(
        "openjarvis.connectors.gcontacts.GContactsConnector.is_connected",
        lambda self: True,
    )
    _, responses = fake_google
    page = {
        "connections": [
            {
                "names": [{"displayName": "Maria Papadopoulou"}],
                "emailAddresses": [{"value": "maria@example.com"}],
                "phoneNumbers": [
                    {
                        "value": "694 123 4567",
                        "canonicalForm": "+306941234567",
                        "formattedType": "Mobile",
                    },
                    {"value": "210 123 4567"},
                ],
            },
            {
                "names": [{"displayName": "Maria EmailOnly"}],
                "emailAddresses": [{"value": "m2@example.com"}],
            },
        ]
    }
    responses["_gcontacts_api_list"] = lambda page_token=None: page

    result = ContactsFindPhoneTool().execute(name="maria")
    assert result.success
    assert result.content == "Maria Papadopoulou: +306941234567 (Mobile), 210 123 4567"
    none = ContactsFindPhoneTool().execute(name="zoe")
    assert none.metadata["count"] == 0 and "phone number" in none.content


# ---------------------------------------------------------------------------
# Calendar writes
# ---------------------------------------------------------------------------


def test_search_results_show_event_and_calendar_ids(fake_google):
    _, responses = fake_google
    responses["_gcal_api_calendars_list"] = {"items": [{"id": "work@g"}]}
    responses["_gcal_api_events_list"] = {
        "items": [_event("Dentist", {"dateTime": "2026-12-12T15:00:00+02:00"})]
    }

    result = CalendarSearchEventsTool().execute(query="dentist")

    assert "Event ID: Dentist" in result.content
    assert "Calendar: work@g" in result.content


def test_create_timed_event_defaults_to_one_hour(fake_google):
    from openjarvis.tools.google_live import CalendarCreateEventTool

    calls, responses = fake_google
    responses["_gcal_api_event_insert"] = lambda cal, body: {"id": "new1", **body}

    result = CalendarCreateEventTool().execute(
        summary="Dentist", start="2026-12-12T15:00:00+02:00", location="Athens"
    )

    assert result.success, result.content
    ((name, (cal, body), _),) = calls
    assert name == "_gcal_api_event_insert" and cal == "primary"
    assert body["summary"] == "Dentist" and body["location"] == "Athens"
    assert body["start"] == {"dateTime": "2026-12-12T15:00:00+02:00"}
    assert body["end"] == {"dateTime": "2026-12-12T16:00:00+02:00"}
    assert "Event ID: new1" in result.content


def test_create_naive_time_gets_local_timezone(fake_google):
    from openjarvis.tools.google_live import CalendarCreateEventTool

    calls, responses = fake_google
    responses["_gcal_api_event_insert"] = lambda cal, body: {"id": "n", **body}

    CalendarCreateEventTool().execute(
        summary="Call", start="2026-12-12T09:30", duration_minutes=15
    )

    body = calls[0][1][1]
    start = body["start"]["dateTime"]
    assert start.startswith("2026-12-12T09:30:00") and len(start) > 19
    assert body["end"]["dateTime"].startswith("2026-12-12T09:45:00")


def test_create_all_day_event(fake_google):
    from openjarvis.tools.google_live import CalendarCreateEventTool

    calls, responses = fake_google
    responses["_gcal_api_event_insert"] = lambda cal, body: {"id": "n", **body}

    result = CalendarCreateEventTool().execute(summary="Trip", start="2026-12-20")

    assert result.success, result.content
    body = calls[0][1][1]
    assert body["start"] == {"date": "2026-12-20"}
    assert body["end"] == {"date": "2026-12-21"}


def test_create_rejects_bad_input(fake_google):
    from openjarvis.tools.google_live import CalendarCreateEventTool

    tool = CalendarCreateEventTool()
    assert not tool.execute(summary="", start="2026-12-20").success
    assert not tool.execute(summary="X", start="next tuesday").success
    assert not tool.execute(
        summary="X", start="2026-12-20T10:00", end="2026-12-20T09:00"
    ).success


def test_update_patches_only_given_fields(fake_google):
    from openjarvis.tools.google_live import CalendarUpdateEventTool

    calls, responses = fake_google
    responses["_gcal_api_event_get"] = {
        "id": "e1",
        "summary": "Dentist",
        "start": {"dateTime": "2026-12-12T15:00:00+02:00"},
        "end": {"dateTime": "2026-12-12T15:30:00+02:00"},
    }
    responses["_gcal_api_event_patch"] = lambda cal, eid, body: {
        "id": eid,
        "summary": "Dentist",
        **body,
    }

    result = CalendarUpdateEventTool().execute(
        event_id="e1", start="2026-12-12T17:00:00+02:00"
    )

    assert result.success, result.content
    name, (cal, eid, body), _ = calls[-1]
    assert name == "_gcal_api_event_patch" and (cal, eid) == ("primary", "e1")
    # Moving the start keeps the event's 30-minute length.
    assert body == {
        "start": {"dateTime": "2026-12-12T17:00:00+02:00"},
        "end": {"dateTime": "2026-12-12T17:30:00+02:00"},
    }


def test_update_needs_a_change(fake_google):
    from openjarvis.tools.google_live import CalendarUpdateEventTool

    assert not CalendarUpdateEventTool().execute(event_id="e1").success


def test_create_and_update_do_not_ask():
    from openjarvis.tools.google_live import (
        CalendarCreateEventTool,
        CalendarUpdateEventTool,
    )

    assert not CalendarCreateEventTool().spec.requires_confirmation
    assert not CalendarUpdateEventTool().spec.requires_confirmation


# -- listing a date range ("upcoming", "this week") and readable dates --------


def test_list_events_covers_the_requested_days(fake_google):
    from datetime import datetime

    calls, responses = fake_google
    responses["_gcal_api_events_list"] = {
        "items": [_event("Dentist", {"dateTime": "2026-12-15T09:00:00+02:00"})]
    }

    result = CalendarListEventsTool().execute(
        start_date="2026-12-14", days=7, calendar_id="primary"
    )

    assert result.success and "Dentist" in result.content
    (window,) = [kw for name, _, kw in calls if name == "_gcal_api_events_list"]
    start = datetime.fromisoformat(window["time_min"])
    end = datetime.fromisoformat(window["time_max"])
    assert (start.year, start.month, start.day, start.hour) == (2026, 12, 14, 0)
    assert (end - start).days == 7
    assert "query" not in window


def test_list_events_defaults_to_the_next_week_from_now(fake_google):
    from datetime import datetime

    calls, responses = fake_google
    responses["_gcal_api_events_list"] = {"items": []}

    result = CalendarListEventsTool().execute(calendar_id="primary")

    assert result.success and "No events" in result.content
    (window,) = [kw for name, _, kw in calls if name == "_gcal_api_events_list"]
    start = datetime.fromisoformat(window["time_min"])
    now = datetime.now().astimezone()
    assert abs((start - now).total_seconds()) < 60
    assert (datetime.fromisoformat(window["time_max"]) - start).days == 7


def test_list_events_rejects_a_bad_date(fake_google):
    result = CalendarListEventsTool().execute(start_date="next week")
    assert not result.success and "YYYY-MM-DD" in result.content


def test_search_spec_points_date_questions_to_list_events():
    description = CalendarSearchEventsTool().spec.description
    assert "calendar_list_events" in description


def test_events_show_the_weekday(fake_google):
    _, responses = fake_google
    responses["_gcal_api_events_list"] = {
        "items": [
            {
                "id": "a",
                "summary": "Review",
                "start": {"dateTime": "2026-12-14T14:00:00+02:00"},
                "end": {"dateTime": "2026-12-14T15:00:00+02:00"},
            },
            {
                "id": "b",
                "summary": "Trip",
                "start": {"date": "2026-12-16"},
                "end": {"date": "2026-12-18"},
            },
            {
                "id": "c",
                "summary": "Holiday",
                "start": {"date": "2026-12-25"},
                "end": {"date": "2026-12-26"},
            },
        ]
    }

    content = (
        CalendarListEventsTool()
        .execute(start_date="2026-12-14", days=14, calendar_id="primary")
        .content
    )

    assert "When: Monday 14 December 2026, 14:00–15:00" in content
    trip = "When: Wednesday 16 December – Thursday 17 December 2026 (all day)"
    assert trip in content
    assert "When: Friday 25 December 2026 (all day)" in content
    assert "T14:00:00" not in content


@pytest.mark.parametrize(
    "period, first, last",
    [
        # Friday 11 December 2026, 13:00.
        ("next_week", "2026-12-14T00:00", "2026-12-21T00:00"),
        ("this_week", "2026-12-11T13:00", "2026-12-14T00:00"),
        ("this_weekend", "2026-12-12T00:00", "2026-12-14T00:00"),
        ("tomorrow", "2026-12-12T00:00", "2026-12-13T00:00"),
    ],
)
def test_list_events_periods_use_calendar_weeks(
    fake_google, monkeypatch, period, first, last
):
    from datetime import datetime

    friday = datetime(2026, 12, 11, 13, 0).astimezone()
    monkeypatch.setattr("openjarvis.tools.google_live._now", lambda: friday)
    calls, responses = fake_google
    responses["_gcal_api_events_list"] = {"items": []}

    result = CalendarListEventsTool().execute(period=period, calendar_id="primary")

    assert result.success
    (window,) = [kw for name, _, kw in calls if name == "_gcal_api_events_list"]
    assert window["time_min"].startswith(first)
    assert window["time_max"].startswith(last)


def test_list_events_weekend_asked_on_sunday_starts_now(fake_google, monkeypatch):
    from datetime import datetime

    sunday = datetime(2026, 12, 13, 10, 0).astimezone()
    monkeypatch.setattr("openjarvis.tools.google_live._now", lambda: sunday)
    calls, responses = fake_google
    responses["_gcal_api_events_list"] = {"items": []}

    CalendarListEventsTool().execute(period="this_weekend", calendar_id="primary")

    (window,) = [kw for name, _, kw in calls if name == "_gcal_api_events_list"]
    assert window["time_min"].startswith("2026-12-13T10:00")
    assert window["time_max"].startswith("2026-12-14T00:00")


def test_list_events_rejects_an_unknown_period(fake_google):
    result = CalendarListEventsTool().execute(period="fortnight")
    assert not result.success and "next_week" in result.content


def test_list_events_says_which_days_it_covered(fake_google):
    _, responses = fake_google
    responses["_gcal_api_events_list"] = {"items": []}

    content = (
        CalendarListEventsTool()
        .execute(start_date="2026-12-20", days=5, calendar_id="primary")
        .content
    )

    assert content.startswith(
        "Covering Sunday 20 December 2026 to Thursday 24 December 2026."
    )


@pytest.mark.parametrize(
    "tool",
    [
        CalendarEventsTodayTool,
        CalendarListEventsTool,
        CalendarSearchEventsTool,
        CalendarNextMeetingTool,
        GmailSearchTool,
        GmailListUnreadTool,
        GmailGetThreadTool,
    ],
)
def test_read_tools_time_out_after_ten_seconds(tool):
    assert tool().spec.timeout_seconds == 10.0


def test_write_tools_keep_default_timeout():
    from openjarvis.tools.google_live import CalendarCreateEventTool

    assert CalendarCreateEventTool().spec.timeout_seconds == 30.0


def test_calendar_write_requests_snapshot_refresh(fake_google, monkeypatch):
    from openjarvis.tools.google_live import CalendarCreateEventTool

    _, responses = fake_google
    responses["_gcal_api_event_insert"] = lambda cal, body: {"id": "new1", **body}
    seen = []
    monkeypatch.setattr(
        "openjarvis.snapshot.service.request_refresh",
        lambda source=None: seen.append(source),
    )
    result = CalendarCreateEventTool().execute(summary="Dentist", start="2026-12-20")
    assert result.success and seen == ["calendar"]
