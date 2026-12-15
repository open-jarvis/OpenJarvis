import threading
import time
from datetime import datetime, timezone

import pytest

from openjarvis.core.config import JarvisConfig, SnapshotConfig
from openjarvis.snapshot import service as svc
from openjarvis.snapshot.model import CalendarData, InboxData, NotConnected

NOW = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
CAL = CalendarData(events=[], first_day=NOW.date(), last_day=NOW.date())
INBOX = InboxData(unread_total=0)


@pytest.fixture(autouse=True)
def _reset():
    yield
    current = svc.get_snapshot_service()
    if current is not None:
        current.stop()
    svc._service = None


def make(cal=lambda now: CAL, inbox=lambda n: INBOX, timeout=1.0):
    cfg = SnapshotConfig(fetch_timeout_seconds=timeout, refresh_minutes=60)
    return svc.SnapshotService(
        cfg, fetch_calendar=cal, fetch_inbox=inbox, now=lambda: NOW
    )


def test_refresh_success_sets_ok():
    s = make()
    s.refresh()
    snap = s.snapshot()
    assert snap.calendar.status == "ok" and snap.calendar.data == CAL
    assert snap.inbox.status == "ok" and snap.inbox.last_success == NOW
    assert snap.inbox.error == "" and snap.inbox.failing_since is None
    text = s.render(NOW)
    assert text and "not connected" not in text.lower()


def test_refresh_runs_sources_in_parallel():
    def slow_cal(now):
        time.sleep(0.3)
        return CAL

    def slow_inbox(n):
        time.sleep(0.3)
        return INBOX

    s = make(slow_cal, slow_inbox)
    start = time.monotonic()
    s.refresh()
    assert time.monotonic() - start < 0.5
    assert s.snapshot().inbox.status == "ok"


def test_timeout_marks_failed_within_budget():
    release = threading.Event()
    s = make(cal=lambda now: release.wait(5) or CAL, timeout=0.2)
    try:
        start = time.monotonic()
        s.refresh()
        assert time.monotonic() - start < 0.5
        cal = s.snapshot().calendar
        assert cal.status == "failed" and cal.error == "timed out"
        assert s.snapshot().inbox.status == "ok"
    finally:
        release.set()


def test_hung_fetch_is_not_restarted():
    release = threading.Event()
    calls = []

    def hang(now):
        calls.append(1)
        release.wait(5)
        return CAL

    s = make(cal=hang, timeout=0.1)
    try:
        s.refresh()
        s.refresh()
        assert len(calls) == 1
        cal = s.snapshot().calendar
        assert cal.status == "failed" and cal.error.startswith("no answer since")
    finally:
        release.set()


def test_hung_fetch_that_finishes_allows_new_fetch():
    release = threading.Event()
    calls = []

    def hang(now):
        calls.append(1)
        if len(calls) == 1:
            release.wait(5)
        return CAL

    s = make(cal=hang, timeout=0.1)
    s.refresh()
    release.set()
    time.sleep(0.1)
    s.refresh()
    assert len(calls) == 2 and s.snapshot().calendar.status == "ok"


def test_failing_since_kept_across_failures():
    times = iter([NOW.replace(minute=m) for m in (1, 2, 3, 4, 5, 6, 7, 8)])
    cfg = SnapshotConfig(fetch_timeout_seconds=1.0)

    def boom(now):
        raise RuntimeError("secret subject")

    s = svc.SnapshotService(
        cfg,
        fetch_calendar=boom,
        fetch_inbox=lambda n: INBOX,
        now=lambda: next(times),
    )
    s.refresh()
    first = s.snapshot().calendar.failing_since
    assert first is not None
    s.refresh()
    cal = s.snapshot().calendar
    assert cal.failing_since == first
    assert cal.error == "RuntimeError" and cal.status == "failed"


def test_failure_keeps_last_good_data_and_recovers():
    state = {"fail": False}

    def cal(now):
        if state["fail"]:
            raise RuntimeError("x")
        return CAL

    s = make(cal=cal)
    s.refresh()
    state["fail"] = True
    s.refresh()
    c = s.snapshot().calendar
    assert c.status == "failed" and c.data == CAL and c.last_success == NOW
    state["fail"] = False
    s.refresh()
    c = s.snapshot().calendar
    assert c.status == "ok" and c.failing_since is None and c.error == ""


def test_http_error_text_is_status_only():
    class Resp:
        status_code = 429

    class Err(Exception):
        response = Resp()

    def boom(now):
        raise Err("token abc")

    s = make(cal=boom)
    s.refresh()
    assert s.snapshot().calendar.error == "HTTP 429"


def test_not_connected():
    def nc(now):
        raise NotConnected("gcalendar")

    s = make(cal=nc)
    s.refresh()
    cal = s.snapshot().calendar
    assert cal.status == "not_connected" and cal.failing_since is None


def test_snapshot_is_a_copy():
    s = make()
    s.refresh()
    s.snapshot().calendar.status = "failed"
    assert s.snapshot().calendar.status == "ok"


def test_render_before_first_refresh_does_not_block():
    s = make(cal=lambda now: time.sleep(1) or CAL)
    start = time.monotonic()
    s.render(NOW)
    assert time.monotonic() - start < 0.2


def test_refresh_soon_resolves_after_refresh():
    s = make()
    s.start()
    s.refresh_soon().result(timeout=2)
    assert s.snapshot().calendar.status == "ok"
    s.stop()
    assert not s._thread.is_alive()


def test_start_is_once_per_process_and_disabled_returns_none(monkeypatch):
    monkeypatch.setattr(svc.fetch, "fetch_calendar", lambda now: CAL)
    monkeypatch.setattr(svc.fetch, "fetch_inbox", lambda n: INBOX)
    off = JarvisConfig()
    off.snapshot.enabled = False
    assert svc.start_snapshot_service(off) is None
    assert svc.get_snapshot_service() is None
    on = JarvisConfig()
    first = svc.start_snapshot_service(on)
    assert first is not None
    assert svc.start_snapshot_service(on) is first
    assert svc.get_snapshot_service() is first
    first.refresh_soon().result(timeout=2)
    first.stop()


def test_request_refresh_without_service_is_noop():
    assert svc.get_snapshot_service() is None
    svc.request_refresh()


def test_refresh_soon_during_loop_swap_is_not_lost():
    s = make()
    holder = {}
    injected = threading.Event()

    class RacyEvent(threading.Event):
        calls = 0

        def clear(self):
            RacyEvent.calls += 1
            if RacyEvent.calls == 2:  # a request lands as the loop starts a pass
                holder["f"] = s.refresh_soon()
                injected.set()
            super().clear()

    s._wake = RacyEvent()
    s.start()
    s.refresh_soon().result(timeout=2)
    assert injected.wait(timeout=2)
    holder["f"].result(timeout=2)
    s.stop()


def test_no_restart_after_stop():
    s = make()
    s.start()
    s.stop()
    thread = s._thread
    future = s.refresh_soon()
    assert future.done() and future.result() is None
    assert s._thread is thread and not thread.is_alive()
    s.start()
    assert not s._thread.is_alive()


def test_start_snapshot_service_uses_configured_timezone(monkeypatch):
    monkeypatch.setattr(svc.fetch, "fetch_calendar", lambda now: CAL)
    monkeypatch.setattr(svc.fetch, "fetch_inbox", lambda n: INBOX)
    seen = []
    monkeypatch.setattr(
        svc, "render_snapshot", lambda snap, now, stale_minutes: seen.append(now) or ""
    )
    cfg = JarvisConfig()
    cfg.system_prompt.timezone = "Asia/Tokyo"
    s = svc.start_snapshot_service(cfg)
    s.refresh_soon().result(timeout=2)
    s.render()
    s.stop()
    assert s._timezone == "Asia/Tokyo"
    assert seen[0].tzinfo.key == "Asia/Tokyo"
    assert s._now().tzinfo.key == "Asia/Tokyo"
