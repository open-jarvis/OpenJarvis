"""Rendering the snapshot text."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from openjarvis.security.taint import auto_detect_taint
from openjarvis.snapshot.model import (
    CalendarData,
    EmailHeader,
    InboxData,
    Snapshot,
    SourceState,
)
from openjarvis.snapshot.render import date_labels, render_snapshot
from tests.snapshot.test_clean import HOSTILE

ZONE = ZoneInfo("Europe/Athens")
NOW = datetime(2026, 12, 15, 10, 42, tzinfo=ZONE)
SUNDAY_20_09H = datetime(2026, 12, 20, 9, 0, tzinfo=ZONE)

DENTIST = {
    "summary": "Dentist",
    "location": "Main St 4",
    "start": {"dateTime": "2026-12-15T14:00:00+02:00"},
    "end": {"dateTime": "2026-12-15T15:00:00+02:00"},
}
BIRTHDAY = {
    "summary": "Anna's birthday",
    "start": {"date": "2026-12-19"},
    "end": {"date": "2026-12-20"},
}


def _cal(events, **kw):
    return SourceState(
        status="ok",
        data=CalendarData(events, date(2026, 12, 15), date(2026, 12, 27)),
        last_success=NOW,
        **kw,
    )


def _mail(newest, total=None):
    return SourceState(
        status="ok",
        data=InboxData(len(newest) if total is None else total, newest),
        last_success=NOW,
    )


def _header(
    sender="Anna Smith", subject="Re: Saturday plans", ago=timedelta(minutes=11)
):
    return EmailHeader(NOW - ago, sender, subject)


def test_date_labels_tuesday():
    t = date_labels(NOW)
    assert "today is Tuesday 15 December 2026" in t
    assert "Tomorrow = Wednesday 16 December" in t
    assert "This weekend = Saturday 19 – Sunday 20 December" in t
    assert "Next week = Monday 21 – Sunday 27 December" in t


def test_date_labels_on_sunday():
    assert "This weekend = today, Sunday 20 December" in date_labels(SUNDAY_20_09H)


def test_ok_snapshot_lists_events_and_mail():
    snap = Snapshot(_cal([DENTIST, BIRTHDAY]), _mail([_header()], total=38))
    text = render_snapshot(snap, NOW, stale_minutes=3)
    assert text.startswith("## Snapshot (as of Tuesday 15 December 2026, 10:42)")
    assert (
        "Calendar, today through Sunday 27 December (complete for that range):" in text
    )
    assert "- Tuesday 15 December 2026, 14:00–15:00: Dentist (Main St 4)" in text
    assert "- Saturday 19 December 2026 (all day): Anna's birthday" in text
    assert "Unread inbox: 38 unread, newest 1 shown." in text
    assert "- today 10:31, Anna Smith — Re: Saturday plans" in text
    assert "Start your next reply" not in text
    assert "never retry silently" in text


def test_all_unread_shown_and_day_labels():
    mail = _mail(
        [
            _header(ago=timedelta(days=1, hours=-7)),  # yesterday 18:02-ish
            _header(ago=timedelta(days=2, hours=1)),
        ]
    )
    text = render_snapshot(Snapshot(_cal([]), mail), NOW, stale_minutes=3)
    assert "2 unread." in text and "newest" not in text.split("Unread inbox:")[1][:30]
    assert "- yesterday 17:42" in text
    assert "- Sunday 13 December, 09:42" in text


def test_empty_sources_say_so():
    text = render_snapshot(Snapshot(_cal([]), _mail([])), NOW, stale_minutes=3)
    assert "No events in that range." in text and "No unread emails." in text


def test_event_started_before_window_is_listed():
    long = {
        "summary": "Conference",
        "start": {"date": "2026-12-12"},
        "end": {"date": "2026-12-18"},
    }
    text = render_snapshot(Snapshot(_cal([long]), _mail([])), NOW, stale_minutes=3)
    assert "Conference" in text and "12 December" in text


def test_failed_source_with_recent_data_is_marked_and_announced():
    cal = _cal(
        [DENTIST],
    )
    cal.status = "failed"
    cal.error = "timed out"
    cal.last_success = NOW.replace(minute=20)
    cal.failing_since = NOW.replace(minute=40)
    text = render_snapshot(Snapshot(cal, _mail([])), NOW, stale_minutes=3)
    assert "Dentist" in text
    assert "(from 10:20; refresh failing since 10:40)" in text
    assert (
        "Start your next reply with one short sentence "
        "telling the user: I couldn't reach Google Calendar at 10:40 (timed out). "
        "Do not repeat it in later replies."
    ) in text


def test_failed_source_older_than_stale_window_drops_data():
    cal = _cal([DENTIST])
    cal.status = "failed"
    cal.error = "HTTP 401"
    cal.failing_since = NOW - timedelta(minutes=4)
    text = render_snapshot(Snapshot(cal, _mail([])), NOW, stale_minutes=3)
    assert "Dentist" not in text and "complete for that range" not in text
    assert "I couldn't reach Google Calendar at 10:38 (HTTP 401)" in text


def test_not_connected_is_announced():
    snap = Snapshot(
        SourceState(status="not_connected"), SourceState(status="not_connected")
    )
    text = render_snapshot(snap, NOW, stale_minutes=3)
    assert (
        "Google Calendar isn't connected (run: jarvis connect gcalendar); "
        "Gmail isn't connected (run: jarvis connect gmail)."
    ) in text


def test_two_failures_are_joined():
    cal = SourceState(status="failed", error="timed out", failing_since=NOW)
    mail = SourceState(status="failed", error="HTTP 401", failing_since=NOW)
    text = render_snapshot(Snapshot(cal, mail), NOW, stale_minutes=3)
    assert (
        "I couldn't reach Google Calendar at 10:42 (timed out); "
        "I couldn't reach Gmail at 10:42 (HTTP 401)."
    ) in text


def test_loading_is_not_announced():
    text = render_snapshot(Snapshot(SourceState(), SourceState()), NOW, stale_minutes=3)
    assert "Calendar: still loading; use the calendar tools." in text
    assert "Inbox: still loading; use the Gmail tools." in text
    assert "Start your next reply" not in text


def test_rendered_snapshot_never_taints():
    from openjarvis.snapshot.clean import clean_text, sender_label

    events = [
        {
            "summary": clean_text(h),
            "location": clean_text(h),
            "start": {"date": "2026-12-16"},
            "end": {"date": "2026-12-17"},
        }
        for h in HOSTILE
    ]
    mail = [EmailHeader(NOW, sender_label(h), clean_text(h)) for h in HOSTILE]
    # The renderer cleans event text itself, so feed it raw hostile text.
    raw = [dict(e, summary=h, location=h) for e, h in zip(events, HOSTILE)]
    text = render_snapshot(Snapshot(_cal(raw), _mail(mail)), NOW, stale_minutes=3)
    assert not auto_detect_taint(text).labels


def test_render_is_deterministic():
    s = Snapshot(_cal([DENTIST]), _mail([_header()]))
    assert render_snapshot(s, NOW, stale_minutes=3) == render_snapshot(
        s, NOW, stale_minutes=3
    )


def test_event_with_unparseable_time_gets_a_fallback():
    odd = {"summary": "Odd", "start": {"date": "2026-12-16"}, "end": {}}
    none = {"summary": "Nowhere"}
    text = render_snapshot(Snapshot(_cal([odd, none]), _mail([])), NOW, stale_minutes=3)
    assert "- 2026-12-16: Odd" in text
    assert "- time unknown: Nowhere" in text
    assert "- :" not in text


def test_unread_count_without_headers_is_not_called_empty():
    text = render_snapshot(Snapshot(_cal([]), _mail([], total=3)), NOW, stale_minutes=3)
    assert "Unread inbox: 3 unread." in text
    assert "No unread emails." not in text


def test_stale_data_kept_at_exactly_the_stale_window():
    def render(minutes):
        cal = _cal([DENTIST])
        cal.status, cal.error = "failed", "timed out"
        cal.failing_since = NOW - timedelta(minutes=minutes)
        return render_snapshot(Snapshot(cal, _mail([])), NOW, stale_minutes=3)

    assert "Dentist" in render(3)
    assert "Dentist" not in render(3.01)


@pytest.mark.parametrize(
    "sender,subject",
    [
        ("SurveyMonkey", "Reminder: your survey closes"),
        ("Victoria's Secret", "Exclusive offer inside"),
        ("Mikey", "Tomorrow's plans"),
        ("USA Hockey", "Registration opens today"),
    ],
)
def test_sender_and_subject_never_combine_into_a_secret(sender, subject):
    text = render_snapshot(
        Snapshot(_cal([]), _mail([EmailHeader(NOW, sender, subject)])),
        NOW,
        stale_minutes=3,
    )
    assert not auto_detect_taint(text).labels
    assert f"{sender} — {subject}" in text


def test_random_sender_subject_pairs_never_taint():
    import random

    words = [
        "key", "Key", "secret", "Secret", "token", "password", "bearer",
        "Survey", "Monkey", "Mikey", "Hockey", "plans:", "=", ":", "a1b2c3d4e5",
        "opens", "today", "12345678", "x@y.com", "Reminder:", "'s", "-",
    ]  # fmt: skip
    rng = random.Random(7)
    for _ in range(1500):
        sender = "".join(rng.choice(words) + rng.choice(["", " "]) for _ in range(3))
        subject = "".join(rng.choice(words) + rng.choice(["", " "]) for _ in range(4))
        text = render_snapshot(
            Snapshot(_cal([]), _mail([EmailHeader(NOW, sender, subject)])),
            NOW,
            stale_minutes=3,
        )
        assert not auto_detect_taint(text).labels, (sender, subject)


def test_final_mask_leaves_fixed_text_alone():
    from openjarvis.snapshot.clean import mask_text

    cal = _cal([DENTIST])
    cal.status = "failed"
    cal.error = "timed out"
    cal.last_success = NOW.replace(minute=20)
    cal.failing_since = NOW.replace(minute=40)
    text = render_snapshot(Snapshot(cal, _mail([_header()])), NOW, stale_minutes=3)
    assert mask_text(text) == text
