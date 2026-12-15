"""When the snapshot may answer a calendar or inbox read instead of Google."""

from datetime import datetime, timedelta

import pytest

from openjarvis.core.config import SnapshotConfig
from openjarvis.snapshot import service as svc
from openjarvis.snapshot.model import CalendarData, InboxData


def local(day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute).astimezone()


def timed(title: str, start: datetime, end: datetime) -> dict:
    return {
        "id": title,
        "summary": title,
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
    }


def all_day(title: str, first: str, after_last: str) -> dict:
    return {
        "id": title,
        "summary": title,
        "start": {"date": first},
        "end": {"date": after_last},
    }


EVENTS = [
    timed("standup", local(15, 9), local(15, 9, 30)),
    timed("dentist", local(16, 14), local(16, 15)),
    all_day("trip", "2026-12-19", "2026-12-21"),  # Saturday + Sunday
    timed("late party", local(20, 23), local(21, 1)),  # Sunday into Monday
]
CAL = CalendarData(events=EVENTS, first_day=local(15).date(), last_day=local(27).date())


def message(n: int) -> dict:
    return {"id": f"m{n}", "threadId": f"t{n}", "snippet": f"s{n}"}


@pytest.fixture
def clock():
    return [local(15, 10)]


def make(clock, cal=CAL, inbox=None):
    inbox = inbox or InboxData(unread_total=3, messages=[message(i) for i in range(3)])
    cfg = SnapshotConfig(refresh_minutes=3.0)
    s = svc.SnapshotService(
        cfg,
        fetch_calendar=lambda now: cal,
        fetch_inbox=lambda n: inbox,
        now=lambda: clock[0],
    )
    s.refresh()
    return s


def titles(events):
    return [e["summary"] for e in events]


def test_weekend_comes_from_snapshot(clock):
    s = make(clock)
    events = s.calendar_events(local(19), local(21))
    assert titles(events) == ["trip", "late party"]


def test_window_edges_follow_google_rules(clock):
    s = make(clock)
    # An event ending exactly at the window start is not in the window.
    assert titles(s.calendar_events(local(15, 9, 30), local(16))) == []
    # An event starting exactly at the window end is not in it either.
    assert titles(s.calendar_events(local(16), local(16, 14))) == []
    assert titles(s.calendar_events(local(21), local(22))) == ["late party"]


def test_today_from_now_and_tomorrow(clock):
    s = make(clock)
    assert titles(s.calendar_events(local(15), local(16))) == ["standup"]
    assert titles(s.calendar_events(local(16), local(17))) == ["dentist"]


def test_requests_outside_the_window_go_live(clock):
    s = make(clock)
    assert s.calendar_events(local(14), local(16)) is None  # starts yesterday
    assert s.calendar_events(local(27), local(29)) is None  # ends past the window
    assert s.calendar_events(local(27), local(28)) is not None  # last day is covered


def test_stale_data_goes_live(clock):
    s = make(clock)
    clock[0] = local(15, 10, 6)  # exactly 2 x refresh_minutes old: still fine
    assert s.calendar_events(local(16), local(17)) is not None
    clock[0] = local(15, 10, 7)
    assert s.calendar_events(local(16), local(17)) is None
    assert s.unread_messages(3) is None


def test_failed_refresh_goes_live_even_with_old_data(clock):
    s = make(clock)
    s._fetch_calendar = lambda now: (_ for _ in ()).throw(RuntimeError("down"))
    clock[0] = local(15, 10, 1)
    s.refresh()
    assert s.snapshot().calendar.status == "failed"
    assert s.calendar_events(local(16), local(17)) is None


def test_a_change_goes_live_until_the_next_refresh(clock):
    s = make(clock)
    clock[0] = local(15, 10, 1)
    s.mark_changed("calendar")
    assert s.calendar_events(local(16), local(17)) is None
    assert s.unread_messages(3) is not None  # the inbox is unaffected
    clock[0] = local(15, 10, 2)
    s.refresh()
    assert s.calendar_events(local(16), local(17)) is not None


def test_inbox_change_goes_live(clock):
    s = make(clock)
    clock[0] = local(15, 10, 1)
    s.mark_changed("inbox")
    assert s.unread_messages(3) is None
    assert s.calendar_events(local(16), local(17)) is not None


def test_unreadable_event_time_goes_live(clock):
    broken = CalendarData(
        events=EVENTS + [{"id": "x", "start": {"dateTime": "soon"}, "end": {}}],
        first_day=CAL.first_day,
        last_day=CAL.last_day,
    )
    s = make(clock, cal=broken)
    assert s.calendar_events(local(16), local(17)) is None


def test_full_page_goes_live(clock):
    many = CalendarData(
        events=[timed(f"e{i}", local(16, 9), local(16, 10)) for i in range(250)],
        first_day=CAL.first_day,
        last_day=CAL.last_day,
    )
    s = make(clock, cal=many)
    assert s.calendar_events(local(16), local(17)) is None


def test_unread_limits(clock):
    fifteen = InboxData(unread_total=40, messages=[message(i) for i in range(15)])
    s = make(clock, inbox=fifteen)
    assert [m["id"] for m in s.unread_messages(10)] == [f"m{i}" for i in range(10)]
    assert len(s.unread_messages(15)) == 15
    assert s.unread_messages(16) is None  # the snapshot holds only 15 of 40


def test_whole_inbox_listed_serves_any_limit(clock):
    three = InboxData(
        unread_total=3, messages=[message(i) for i in range(3)], listed_all=True
    )
    s = make(clock, inbox=three)
    assert len(s.unread_messages(25)) == 3
    empty = InboxData(unread_total=0, messages=[], listed_all=True)
    assert make(clock, inbox=empty).unread_messages(10) == []


def test_nothing_before_the_first_refresh(clock):
    cfg = SnapshotConfig()
    s = svc.SnapshotService(
        cfg,
        fetch_calendar=lambda now: CAL,
        fetch_inbox=lambda n: None,
        now=lambda: clock[0],
    )
    assert s.calendar_events(local(16), local(17)) is None
    assert s.unread_messages(1) is None


def test_served_events_are_copies(clock):
    s = make(clock)
    s.calendar_events(local(16), local(17))[0]["summary"] = "changed"
    assert titles(s.calendar_events(local(16), local(17))) == ["dentist"]


def test_request_refresh_marks_the_source(clock, monkeypatch):
    s = make(clock)
    monkeypatch.setattr(svc, "_service", s)
    s.refresh_soon = lambda: None
    clock[0] = local(15, 10, 1)
    svc.request_refresh("calendar")
    assert s.calendar_events(local(16), local(17)) is None
    assert s.unread_messages(1) is not None


def test_minutes_since_refresh_is_not_wall_clock(clock):
    # The age check uses the service clock, the same one that stamped the data.
    s = make(clock)
    clock[0] = clock[0] + timedelta(minutes=5)
    assert s.calendar_events(local(16), local(17)) is not None
