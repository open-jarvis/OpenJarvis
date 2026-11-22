"""Scheduler opens WhatsApp in the background before a morning digest."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone

import pytest

from openjarvis.agents.whatsapp_warmup import maybe_open_whatsapp_for_digest
from openjarvis.scheduler.scheduler import ScheduledTask, TaskScheduler
from openjarvis.scheduler.store import SchedulerStore

NOW = datetime(2026, 11, 22, 6, 45, tzinfo=timezone.utc)
_OPEN = ["open", "-g", "-a", "WhatsApp"]


@pytest.fixture(autouse=True)
def _clear_opened_slots():
    import openjarvis.agents.whatsapp_warmup as warmup

    warmup._opened_slots.clear()
    yield
    warmup._opened_slots.clear()


def _task(
    *,
    agent: str = "morning_digest",
    status: str = "active",
    minutes: float = 10,
    task_id: str = "digest",
    now: datetime = NOW,
) -> ScheduledTask:
    return ScheduledTask(
        id=task_id,
        prompt="morning digest",
        schedule_type="cron",
        schedule_value="0 7 * * *",
        status=status,
        agent=agent,
        next_run=(now + timedelta(minutes=minutes)).isoformat(),
    )


def _open(calls: list) -> object:
    def _record(argv, **kwargs):
        del kwargs
        calls.append(list(argv))

    return _record


def test_opens_whatsapp_when_digest_is_within_15_minutes(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    calls: list = []
    opened = maybe_open_whatsapp_for_digest(
        [_task(minutes=10)],
        now=NOW,
        open_fn=_open(calls),
    )
    assert opened is True
    assert calls == [_OPEN]


def test_opens_at_exactly_15_minutes(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    calls: list = []
    opened = maybe_open_whatsapp_for_digest(
        [_task(minutes=15)],
        now=NOW,
        open_fn=_open(calls),
    )
    assert opened is True
    assert calls == [_OPEN]


def test_does_not_open_when_digest_is_further_than_15_minutes(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    calls: list = []
    opened = maybe_open_whatsapp_for_digest(
        [_task(minutes=15)],
        now=NOW - timedelta(seconds=1),
        open_fn=_open(calls),
    )
    # next_run is 15 minutes after NOW, so one second earlier is just over 15.
    assert opened is False
    assert calls == []


def test_does_not_open_for_a_digest_that_is_already_due(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    calls: list = []
    opened = maybe_open_whatsapp_for_digest(
        [_task(minutes=-1)],
        now=NOW,
        open_fn=_open(calls),
    )
    assert opened is False
    assert calls == []


@pytest.mark.parametrize(
    "task",
    [
        _task(status="paused"),
        _task(agent="simple"),
        _task(status="cancelled", agent="morning_digest"),
    ],
)
def test_ignores_inactive_or_non_digest_tasks(monkeypatch, task):
    monkeypatch.setattr(sys, "platform", "darwin")
    calls: list = []
    opened = maybe_open_whatsapp_for_digest(
        [task],
        now=NOW,
        open_fn=_open(calls),
    )
    assert opened is False
    assert calls == []


def test_non_darwin_is_a_no_op(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    calls: list = []
    opened = maybe_open_whatsapp_for_digest(
        [_task(minutes=5)],
        now=NOW,
        open_fn=_open(calls),
    )
    assert opened is False
    assert calls == []


def test_opens_once_per_digest_slot(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    calls: list = []
    task = _task(minutes=8)
    assert maybe_open_whatsapp_for_digest([task], now=NOW, open_fn=_open(calls)) is True
    assert (
        maybe_open_whatsapp_for_digest([task], now=NOW, open_fn=_open(calls)) is False
    )
    assert calls == [_OPEN]


def test_a_later_slot_opens_again(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    calls: list = []
    first = _task(minutes=8, task_id="digest")
    later = _task(minutes=10, task_id="digest")
    maybe_open_whatsapp_for_digest([first], now=NOW, open_fn=_open(calls))
    opened = maybe_open_whatsapp_for_digest(
        [later],
        now=NOW,
        open_fn=_open(calls),
    )
    assert opened is True
    assert calls == [_OPEN, _OPEN]


def test_two_digests_in_the_window_open_the_app_once(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    calls: list = []
    opened = maybe_open_whatsapp_for_digest(
        [_task(minutes=5, task_id="a"), _task(minutes=12, task_id="b")],
        now=NOW,
        open_fn=_open(calls),
    )
    assert opened is True
    assert calls == [_OPEN]
    assert (
        maybe_open_whatsapp_for_digest(
            [_task(minutes=5, task_id="a"), _task(minutes=12, task_id="b")],
            now=NOW,
            open_fn=_open(calls),
        )
        is False
    )


def test_accepts_store_dicts(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    calls: list = []
    opened = maybe_open_whatsapp_for_digest(
        [_task(minutes=4).to_dict()],
        now=NOW,
        open_fn=_open(calls),
    )
    assert opened is True
    assert calls == [_OPEN]


def test_failed_open_does_not_consume_the_slot(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")

    def _boom(argv, **kwargs):
        del argv, kwargs
        raise OSError("open failed")

    with pytest.raises(OSError):
        maybe_open_whatsapp_for_digest([_task()], now=NOW, open_fn=_boom)
    calls: list = []
    assert (
        maybe_open_whatsapp_for_digest([_task()], now=NOW, open_fn=_open(calls)) is True
    )
    assert calls == [_OPEN]


def test_run_pending_warms_an_upcoming_digest(monkeypatch, tmp_path):
    seen: dict = {}

    def _fake(tasks, *, now, open_fn=None):
        del open_fn
        seen["tasks"] = list(tasks)
        seen["now"] = now
        return False

    monkeypatch.setattr(
        "openjarvis.agents.whatsapp_warmup.maybe_open_whatsapp_for_digest",
        _fake,
    )
    store = SchedulerStore(tmp_path / "scheduler.db")
    moment = datetime.now(timezone.utc)
    soon = _task(minutes=10, task_id="soon", now=moment)
    paused = _task(status="paused", task_id="paused", now=moment)
    other = _task(agent="simple", task_id="other", minutes=3, now=moment)
    for task in (soon, paused, other):
        store.save_task(task.to_dict())
    try:
        assert TaskScheduler(store).run_pending() == 0
    finally:
        store.close()
    assert "tasks" in seen
    ids = {task.id for task in seen["tasks"]}
    assert "soon" in ids
    assert "other" in ids
    assert "paused" not in ids
    assert seen["now"].tzinfo is not None


def test_warmup_failure_does_not_stop_due_tasks(monkeypatch, tmp_path):
    def _boom(tasks, *, now, open_fn=None):
        del tasks, now, open_fn
        raise RuntimeError("warmup failed")

    monkeypatch.setattr(
        "openjarvis.agents.whatsapp_warmup.maybe_open_whatsapp_for_digest",
        _boom,
    )
    store = SchedulerStore(tmp_path / "scheduler.db")
    due = _task(
        agent="simple",
        minutes=-1,
        task_id="due",
        now=datetime.now(timezone.utc),
    )
    store.save_task(due.to_dict())
    ran: list = []

    class _System:
        def ask(self, prompt, **kwargs):
            del prompt, kwargs
            ran.append(True)
            return "ok"

    try:
        assert TaskScheduler(store, _System()).run_pending() == 1
    finally:
        store.close()
    assert ran == [True]
