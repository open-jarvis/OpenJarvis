"""Crash / restart recovery of Telegram replies (no blind replay).

Real adapter -> bridge -> sqlite ``SessionStore`` under ``tmp_path``; only the LLM
(``system.ask``) and ``httpx.post`` are faked.  A "crash" is a
``SimulatedCrash`` (a ``BaseException``) raised at an exact seam so no handler or
finaliser runs -- what is persisted at that instant is what a SIGKILL leaves.  A
"restart" closes the old store and builds a brand-new adapter + bridge + store
on the same sqlite file (fresh in-memory state, new process lifetime id).

Contract under test (``ChannelBridge.recover_interrupted``):

* the inbound message is NEVER replayed (it may already have had side effects);
* ``received``/``processing``      -> ``interrupted`` + ONE restart notice;
* ``reply_generated``              -> stored reply sent ONCE (else the notice);
* ``send_attempted``               -> ``delivery_unknown``, never resent, one
  WARNING with the correlation id;
* ``delivered``                    -> untouched;
* running recovery again does nothing.

Mock-tested only.  Not verifiable offline: what Telegram actually re-delivers
after a real crash (it resends only updates it has not seen acknowledged).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, List

import httpx
import pytest

pytest.importorskip("fastapi", reason="openjarvis[server] not installed")

from openjarvis.server.channel_bridge import _RECOVERY_NOTICE
from tests.channels.telegram_delivery_helpers import (
    CHAT,
    REPLY,
    REQUESTER,
    SESSION_KEY,
    STRANGER,
    TOKEN,
    FakeHttp,
    SimulatedCrash,
    api_error,
    build_stack,
    cid,
    count,
    deliver,
    everything_logged,
    install_network_guards,
    stage_lines,
    state_of,
    update,
)
from tests.channels.telegram_delivery_helpers import age_rows as _age_rows

UPDATE = 7001
ZERO = {
    "interrupted": 0,
    "notices_queued": 0,
    "resent": 0,
    "delivery_unknown": 0,
    "deferred": 0,
}


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    install_network_guards(monkeypatch)


@pytest.fixture
def http(monkeypatch) -> FakeHttp:
    fake = FakeHttp()
    monkeypatch.setattr(httpx, "post", fake.post)
    return fake


@pytest.fixture
def make_stack(tmp_path):
    created: List[Any] = []

    def make(**kwargs):
        stack = build_stack(tmp_path / "sessions.db", **kwargs)
        created.append(stack)
        return stack

    yield make
    for stack in created:
        try:
            stack.bridge.close()
        except Exception:
            pass


def crash_on_transition(monkeypatch, store, target_state: str) -> None:
    """Die just before the ledger moves to ``target_state``."""
    original = store.advance_delivery

    def wrapper(channel_type, correlation_id, new_state, **fields):
        if new_state == target_state:
            raise SimulatedCrash()
        return original(channel_type, correlation_id, new_state, **fields)

    monkeypatch.setattr(store, "advance_delivery", wrapper)


def crash(stack, monkeypatch, http, point: str) -> None:
    """Drive update ``UPDATE`` until the process 'dies' at ``point``."""
    if point == "received":
        crash_on_transition(monkeypatch, stack.store, "processing")
    elif point == "processing":
        stack.system.ask.side_effect = SimulatedCrash()
    elif point == "reply_generated":
        crash_on_transition(monkeypatch, stack.store, "send_attempted")
    elif point == "send_attempted":
        http.script = [SimulatedCrash()]
    else:  # pragma: no cover
        raise AssertionError(point)
    with pytest.raises(SimulatedCrash):
        deliver(stack, update(UPDATE))
    assert state_of(stack, UPDATE) == point


def restart(old, make_stack, *, age: float = 120.0, **kwargs):
    """Process dies; a new one starts on the same file, ``age`` seconds later."""
    old.bridge.close()
    new = make_stack(**kwargs)
    _age_rows(new.store, age)
    return new


def text_of_notice(http: FakeHttp) -> str:
    return http.texts[-1]


# ---------------------------------------------------------------------------
# Crash before any reply existed: tell the user, never replay
# ---------------------------------------------------------------------------


class TestCrashBeforeReply:
    def test_crash_waiting_for_session_lock_has_a_received_row(
        self, make_stack, http, monkeypatch
    ):
        first = make_stack()

        def crash_before_lock(_session_key):
            raise SimulatedCrash()

        monkeypatch.setattr(
            first.channel,
            "_get_session_lock",
            crash_before_lock,
        )

        with pytest.raises(SimulatedCrash):
            deliver(first, update(UPDATE))

        assert state_of(first, UPDATE) == "received"
        assert http.calls == []

        second = restart(first, make_stack)
        summary = second.bridge.recover_interrupted()
        second.bridge._drain_notification_queue()

        assert summary == {**ZERO, "interrupted": 1, "notices_queued": 1}
        assert second.store.get_delivery(cid(UPDATE))["state"] == "interrupted"
        assert http.texts == [_RECOVERY_NOTICE]
        assert second.system.ask.call_count == 0

    @pytest.mark.parametrize("point", ["received", "processing"])
    def test_user_is_told_to_resend_and_nothing_is_replayed(
        self, point, make_stack, http, monkeypatch, caplog
    ):
        caplog.set_level(logging.DEBUG)
        first = make_stack()
        crash(first, monkeypatch, http, point)
        assert http.calls == []  # the user got nothing before the crash
        history_before = first.store.get_or_create(
            SESSION_KEY, "telegram", requester_id=REQUESTER, owner_id=REQUESTER
        )["conversation_history"]

        second = restart(first, make_stack)
        summary = second.bridge.recover_interrupted()

        assert summary == {**ZERO, "interrupted": 1, "notices_queued": 1}
        row = second.store.get_delivery(cid(UPDATE))
        assert row["state"] == "interrupted"
        assert row["reason"] == "crash_before_reply"
        assert row["recovery_action"] == "notice_queued"
        assert http.calls == []  # queued, not yet sent

        second.bridge._drain_notification_queue()

        # exactly ONE bilingual notice, to the originating chat, through the queue
        assert len(http.calls) == 1
        assert http.calls[0]["json"]["chat_id"] == CHAT
        assert http.texts[0] == _RECOVERY_NOTICE
        assert "הופעל מחדש" in http.texts[0] and "please send it again" in http.texts[0]
        assert (
            second.store.get_delivery(cid(UPDATE))["recovery_action"] == "notice_sent"
        )
        # the inbound message was NOT replayed: no generation, no new history
        assert second.system.ask.call_count == 0
        history_after = second.store.get_or_create(
            SESSION_KEY, "telegram", requester_id=REQUESTER, owner_id=REQUESTER
        )["conversation_history"]
        assert history_after == history_before
        # logs name the chat only by its last four characters
        logged = everything_logged(caplog)
        assert CHAT not in logged and TOKEN not in logged

    def test_second_recovery_run_does_nothing(
        self, make_stack, http, monkeypatch, caplog
    ):
        first = make_stack()
        crash(first, monkeypatch, http, "processing")
        second = restart(first, make_stack)
        second.bridge.recover_interrupted()
        second.bridge._drain_notification_queue()
        assert len(http.calls) == 1
        before = dict(second.store.get_delivery(cid(UPDATE)))
        caplog.clear()
        caplog.set_level(logging.DEBUG)

        again = second.bridge.recover_interrupted()
        second.bridge._drain_notification_queue()

        assert again == ZERO
        assert len(http.calls) == 1  # no second notice
        assert count(second.store, "channel_notification_deliveries") == 1
        assert second.store.get_delivery(cid(UPDATE)) == before  # row untouched
        assert stage_lines(caplog, "recovery") == []  # and silent

    def test_notice_survives_a_crash_between_claim_and_enqueue(
        self, make_stack, http, monkeypatch
    ):
        first = make_stack()
        crash(first, monkeypatch, http, "processing")
        second = restart(first, make_stack)
        # Recovery claimed the row (-> interrupted/notice_pending) and died
        # before it could queue the notice.
        second.store.claim_orphaned_deliveries("telegram", stale_after_seconds=60)
        assert (
            second.store.get_delivery(cid(UPDATE))["recovery_action"]
            == "notice_pending"
        )
        assert count(second.store, "channel_notification_deliveries") == 0

        third = restart(second, make_stack, age=0)
        summary = third.bridge.recover_interrupted()
        third.bridge._drain_notification_queue()

        assert summary["notices_queued"] == 1 and summary["interrupted"] == 0
        assert len(http.calls) == 1 and http.texts[0] == _RECOVERY_NOTICE

    def test_notice_dedupe_one_queue_entry_per_update(
        self, make_stack, http, monkeypatch
    ):
        first = make_stack()
        crash(first, monkeypatch, http, "received")
        second = restart(first, make_stack)
        second.bridge.recover_interrupted()
        row = second.store.get_delivery_routing("telegram", correlation_id=cid(UPDATE))

        assert second.bridge._queue_recovery_notice(row) is False  # already queued
        assert count(second.store, "channel_notification_deliveries") == 1
        key = second.store._db.execute(
            "SELECT dedup_key FROM channel_notification_deliveries"
        ).fetchone()[0]
        assert key == f"recovery:telegram:{UPDATE}"  # derived from the update id


# ---------------------------------------------------------------------------
# Crash between "reply generated" and "send": the stored reply goes out ONCE
# ---------------------------------------------------------------------------


class TestCrashAfterReplyGenerated:
    def test_stored_reply_is_sent_exactly_once(self, make_stack, http, monkeypatch):
        first = make_stack()
        crash(first, monkeypatch, http, "reply_generated")
        assert http.calls == []
        assert (
            first.store.get_assistant_reply(
                SESSION_KEY,
                "telegram",
                cid(UPDATE),
                requester_id=REQUESTER,
                owner_id=REQUESTER,
            )
            == REPLY
        )  # the reply exists, it was just never sent

        second = restart(first, make_stack)
        summary = second.bridge.recover_interrupted()

        assert summary == {**ZERO, "resent": 1}
        assert http.texts == [REPLY]  # the stored reply itself, not the notice
        payload = http.payloads[0]
        assert payload["chat_id"] == CHAT
        assert payload["reply_to_message_id"] == str(100 + UPDATE % 1000)
        row = second.store.get_delivery(cid(UPDATE))
        assert row["state"] == "delivered" and row["message_ids"] == [9001]
        assert row["recovery_action"] == "reply_resend"
        assert second.system.ask.call_count == 0  # nothing regenerated or replayed
        # bounded + deduplicated: a second run (and a drain) send nothing more
        assert second.bridge.recover_interrupted() == ZERO
        second.bridge._drain_notification_queue()
        assert len(http.calls) == 1
        assert count(second.store, "channel_notification_deliveries") == 0

    def test_unretrievable_reply_falls_back_to_the_notice(
        self, make_stack, http, monkeypatch
    ):
        first = make_stack()
        crash(first, monkeypatch, http, "reply_generated")
        first.store._db.execute("UPDATE channel_sessions SET conversation_history='[]'")
        first.store._db.commit()

        second = restart(first, make_stack)
        summary = second.bridge.recover_interrupted()
        second.bridge._drain_notification_queue()

        assert summary == {**ZERO, "interrupted": 1, "notices_queued": 1}
        row = second.store.get_delivery(cid(UPDATE))
        assert (
            row["state"] == "interrupted" and row["reason"] == "reply_not_retrievable"
        )
        assert http.texts == [
            _RECOVERY_NOTICE
        ]  # no reply invented, user asked to resend

    def test_definite_failure_of_the_resend_falls_back_to_the_notice(
        self, make_stack, http, monkeypatch
    ):
        first = make_stack()
        crash(first, monkeypatch, http, "reply_generated")
        second = restart(first, make_stack)
        http.script = [api_error(400, "Bad Request: chat not found")]  # resend refused

        summary = second.bridge.recover_interrupted()
        second.bridge._drain_notification_queue()

        assert summary == {**ZERO, "interrupted": 1, "notices_queued": 1}
        assert http.texts == [REPLY, _RECOVERY_NOTICE]  # one resend, then the notice
        row = second.store.get_delivery(cid(UPDATE))
        assert row["state"] == "delivery_failed"
        assert row["recovery_action"] == "notice_sent"

    def test_ambiguous_resend_is_not_repeated_and_not_replaced_by_a_notice(
        self, make_stack, http, monkeypatch, caplog
    ):
        caplog.set_level(logging.DEBUG)
        first = make_stack()
        crash(first, monkeypatch, http, "reply_generated")
        second = restart(first, make_stack)
        http.script = [httpx.ReadTimeout("timed out")]

        summary = second.bridge.recover_interrupted()
        second.bridge._drain_notification_queue()

        assert summary == {**ZERO, "delivery_unknown": 1}
        assert len(http.calls) == 1  # the single resend; never repeated
        assert state_of(second, UPDATE) == "delivery_unknown"
        assert count(second.store, "channel_notification_deliveries") == 0
        warnings = stage_lines(caplog, "recovery_delivery_unknown")
        assert len(warnings) == 1 and f"cid={cid(UPDATE)}" in warnings[0]
        assert second.bridge.recover_interrupted() == ZERO
        assert len(http.calls) == 1

    def test_a_crash_during_the_recovery_resend_is_not_resent_again(
        self, make_stack, http, monkeypatch
    ):
        first = make_stack()
        crash(first, monkeypatch, http, "reply_generated")
        second = restart(first, make_stack)
        http.script = [SimulatedCrash()]  # dies inside the one resend
        with pytest.raises(SimulatedCrash):
            second.bridge.recover_interrupted()
        assert state_of(second, UPDATE) == "send_attempted"
        assert len(http.calls) == 1

        third = restart(second, make_stack)
        summary = third.bridge.recover_interrupted()

        assert summary == {**ZERO, "delivery_unknown": 1}  # unknown, NOT resent
        assert len(http.calls) == 1
        assert state_of(third, UPDATE) == "delivery_unknown"

    def test_resend_budget_is_bounded(self, make_stack, http, monkeypatch):
        from openjarvis.server import channel_bridge as cb

        monkeypatch.setattr(cb, "_RECOVERY_MAX_RESENDS", 1)
        first = make_stack()
        for update_id in (7001, 7002, 7003):
            first.store.begin_delivery(
                "telegram",
                cid(update_id),
                update_id=str(update_id),
                chat_id=CHAT,
                requester_id=REQUESTER,
                owner_id=REQUESTER,
                session_key=SESSION_KEY,
            )
            first.store.get_or_create(
                SESSION_KEY, "telegram", requester_id=REQUESTER, owner_id=REQUESTER
            )
            first.store.append_message(
                SESSION_KEY,
                "telegram",
                "assistant",
                f"reply {update_id}",
                correlation_id=cid(update_id),
                requester_id=REQUESTER,
                owner_id=REQUESTER,
            )
            first.store.advance_delivery("telegram", cid(update_id), "processing")
            first.store.advance_delivery("telegram", cid(update_id), "reply_generated")

        second = restart(first, make_stack)
        summary = second.bridge.recover_interrupted()

        assert summary["resent"] == 1  # only one direct resend ...
        assert (
            summary["interrupted"] == 2 and summary["notices_queued"] == 2
        )  # ... rest
        assert len(http.calls) == 1


# ---------------------------------------------------------------------------
# Crash during send / after delivery
# ---------------------------------------------------------------------------


class TestCrashDuringAndAfterSend:
    def test_send_attempted_becomes_unknown_and_is_never_resent(
        self, make_stack, http, monkeypatch, caplog
    ):
        caplog.set_level(logging.DEBUG)
        first = make_stack()
        crash(first, monkeypatch, http, "send_attempted")
        assert len(http.calls) == 1  # the request had been issued when it died

        second = restart(first, make_stack)
        caplog.clear()
        summary = second.bridge.recover_interrupted()
        second.bridge._drain_notification_queue()

        assert summary == {**ZERO, "delivery_unknown": 1}
        assert len(http.calls) == 1  # NOT resent, no notice either
        row = second.store.get_delivery(cid(UPDATE))
        assert row["state"] == "delivery_unknown"
        assert row["reason"] == "crash_during_send"
        assert row["recovery_action"] == "no_auto_resend"
        warnings = stage_lines(caplog, "recovery_delivery_unknown")
        assert len(warnings) == 1  # exactly one WARNING ...
        assert f"cid={cid(UPDATE)}" in warnings[0]  # ... carrying the correlation id
        assert [
            r.levelno
            for r in caplog.records
            if "recovery_delivery_unknown" in r.getMessage()
        ] == [logging.WARNING]
        assert CHAT not in warnings[0] and TOKEN not in everything_logged(caplog)
        # idempotent: the second run neither changes anything nor warns again
        caplog.clear()
        assert second.bridge.recover_interrupted() == ZERO
        assert stage_lines(caplog, "recovery_delivery_unknown") == []
        assert second.system.ask.call_count == 0

    def test_delivered_rows_are_a_noop(self, make_stack, http, caplog):
        first = make_stack()
        deliver(first, update(UPDATE))
        assert state_of(first, UPDATE) == "delivered" and len(http.calls) == 1

        second = restart(first, make_stack)
        caplog.set_level(logging.DEBUG)
        summary = second.bridge.recover_interrupted()
        second.bridge._drain_notification_queue()

        assert summary == ZERO
        assert len(http.calls) == 1  # nothing re-sent
        assert state_of(second, UPDATE) == "delivered"
        assert second.system.ask.call_count == 0
        assert stage_lines(caplog, "recovery") == []

    def test_terminal_non_delivered_rows_are_left_alone(self, make_stack, http):
        first = make_stack()
        http.script = [api_error(400, "Bad Request")]
        deliver(first, update(UPDATE))
        assert state_of(first, UPDATE) == "delivery_failed"
        second = restart(first, make_stack)
        assert second.bridge.recover_interrupted() == ZERO
        assert len(http.calls) == 1 and state_of(second, UPDATE) == "delivery_failed"


# ---------------------------------------------------------------------------
# Duplicate inbound update after a restart
# ---------------------------------------------------------------------------


class TestDuplicateAfterRestart:
    def test_redelivered_update_after_delivery_is_not_answered_twice(
        self, make_stack, http
    ):
        first = make_stack()
        deliver(first, update(UPDATE))
        assert len(http.calls) == 1 and first.system.ask.call_count == 1

        second = restart(first, make_stack)
        assert len(second.channel._processed_update_ids) == 0  # in-memory guard gone
        deliver(
            second, update(UPDATE)
        )  # Telegram re-delivers the unacknowledged update

        assert second.system.ask.call_count == 0  # no second generation
        assert len(http.calls) == 1  # no second reply
        assert count(second.store, "channel_delivery_ledger") == 1  # no second row
        assert state_of(second, UPDATE) == "delivered"

    def test_redelivery_after_a_crash_is_dropped_and_the_user_is_told(
        self, make_stack, http, monkeypatch
    ):
        first = make_stack()
        crash(first, monkeypatch, http, "processing")

        second = restart(first, make_stack)
        deliver(second, update(UPDATE))  # redelivered; durable receipt drops it

        assert second.system.ask.call_count == 0 and http.calls == []
        assert count(second.store, "channel_delivery_ledger") == 1
        assert state_of(second, UPDATE) == "processing"  # still the orphan

        summary = second.bridge.recover_interrupted()
        second.bridge._drain_notification_queue()
        assert summary["interrupted"] == 1
        assert http.texts == [_RECOVERY_NOTICE]  # a notice, never a replayed answer
        assert count(second.store, "channel_delivery_ledger") == 1

        # The user follows the advice and resends: a NEW update, answered normally.
        deliver(second, update(UPDATE + 1))
        assert second.system.ask.call_count == 1
        assert http.texts == [_RECOVERY_NOTICE, REPLY]
        assert state_of(second, UPDATE + 1) == "delivered"
        assert count(second.store, "channel_delivery_ledger") == 2


# ---------------------------------------------------------------------------
# What counts as orphaned
# ---------------------------------------------------------------------------


class TestStaleness:
    def test_rows_fresher_than_the_threshold_are_deferred_then_followed_up(
        self, make_stack, http, monkeypatch
    ):
        first = make_stack()
        crash(first, monkeypatch, http, "processing")
        second = restart(first, make_stack, age=0)  # the crash was a moment ago

        summary = second.bridge.recover_interrupted()

        assert summary == {**ZERO, "deferred": 1}
        assert state_of(second, UPDATE) == "processing"  # too fresh to judge

        # Startup arranges one follow-up pass for such rows (daemon, cancellable).
        second.bridge._recover_at_startup()
        timer = second.bridge._recovery_timer
        assert timer is not None and timer.daemon is True
        assert timer.interval == pytest.approx(61.0)
        second.bridge.disconnect()  # cancels it
        assert second.bridge._recovery_timer is None

        _age_rows(second.store, 120)  # time passes
        assert second.bridge.recover_interrupted()["interrupted"] == 1

    def test_no_follow_up_is_scheduled_when_nothing_is_deferred(self, make_stack):
        stack = make_stack()
        stack.bridge._recover_at_startup()
        assert stack.bridge._recovery_timer is None

    def test_rows_of_the_running_process_are_never_recovered(
        self, make_stack, http, monkeypatch
    ):
        stack = make_stack()
        stack.system.ask.side_effect = SimulatedCrash()
        with pytest.raises(SimulatedCrash):
            deliver(stack, update(UPDATE))  # this "process" is still alive
        _age_rows(stack.store, 3600)

        assert stack.bridge.recover_interrupted() == ZERO  # still its own handler
        assert state_of(stack, UPDATE) == "processing"
        forced = stack.bridge.recover_interrupted(include_current_boot=True)
        assert forced["interrupted"] == 1

    def test_threshold_is_configurable_per_call(self, make_stack, http, monkeypatch):
        first = make_stack()
        crash(first, monkeypatch, http, "processing")
        second = restart(first, make_stack, age=30)
        assert second.bridge.recover_interrupted()["deferred"] == 1  # 30s < 60s
        assert (
            second.bridge.recover_interrupted(stale_after_seconds=10)["interrupted"]
            == 1
        )


# ---------------------------------------------------------------------------
# The notification queue neither repeats an ambiguous send nor races itself
# ---------------------------------------------------------------------------


class TestNotificationQueue:
    def _queued_notice(self, make_stack, http, monkeypatch):
        first = make_stack()
        crash(first, monkeypatch, http, "processing")
        second = restart(first, make_stack)
        second.bridge.recover_interrupted()
        return second

    def test_ambiguous_notice_send_is_not_retried_by_the_queue(
        self, make_stack, http, monkeypatch
    ):
        second = self._queued_notice(make_stack, http, monkeypatch)
        http.script = [httpx.ReadTimeout("timed out")]

        second.bridge._drain_notification_queue()
        second.bridge._drain_notification_queue()

        assert len(http.calls) == 1  # one POST: the queue never repeats it
        status = second.store.get_notification_status(f"recovery:telegram:{UPDATE}")
        assert status["status"] == "failed" and status["attempts"] >= 3
        assert "unknown" in status["last_error"].lower()

    def test_definite_failure_is_still_retried_by_the_queue(
        self, make_stack, http, monkeypatch
    ):
        second = self._queued_notice(make_stack, http, monkeypatch)
        http.script = [api_error(400, "Bad Request: chat not found")]

        second.bridge._drain_notification_queue()

        status = second.store.get_notification_status(f"recovery:telegram:{UPDATE}")
        assert status["status"] == "failed" and status["attempts"] == 1

    def test_concurrent_drains_send_a_queued_row_once(
        self, make_stack, http, monkeypatch
    ):
        second = self._queued_notice(make_stack, http, monkeypatch)
        sent: List[str] = []

        def slow_send(*args: Any, **kwargs: Any) -> bool:
            sent.append(args[2])
            time.sleep(0.2)
            return True

        monkeypatch.setattr(second.bridge, "send_to", slow_send)
        gate = threading.Barrier(4)

        def drain() -> None:
            gate.wait()
            second.bridge._drain_notification_queue()

        threads = [threading.Thread(target=drain) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]

        assert sent == [_RECOVERY_NOTICE]


# ---------------------------------------------------------------------------
# Startup wiring: connect() runs recovery, and recovery can never break startup
# ---------------------------------------------------------------------------


class TestConnect:
    def test_connect_recovers_and_delivers_the_notice(
        self, make_stack, http, monkeypatch
    ):
        first = make_stack()
        crash(first, monkeypatch, http, "processing")
        second = restart(first, make_stack)

        second.bridge.connect()  # adapter.connect() is stubbed: no real poller
        assert second.bridge.wait_for_startup_maintenance()

        assert http.texts == [_RECOVERY_NOTICE]
        assert state_of(second, UPDATE) == "interrupted"
        assert (
            second.store.get_delivery(cid(UPDATE))["recovery_action"] == "notice_sent"
        )
        assert second.system.ask.call_count == 0
        second.bridge.disconnect()

    def test_connect_resends_the_stored_reply_once(self, make_stack, http, monkeypatch):
        first = make_stack()
        crash(first, monkeypatch, http, "reply_generated")
        second = restart(first, make_stack)

        second.bridge.connect()
        assert second.bridge.wait_for_startup_maintenance()
        second.bridge.connect()  # a repeated connect must not resend
        assert second.bridge.wait_for_startup_maintenance()

        assert http.texts == [REPLY]
        second.bridge.disconnect()

    def test_recovery_failure_never_blocks_startup(
        self, make_stack, http, monkeypatch, caplog
    ):
        stack = make_stack()

        def broken(*_a: Any, **_k: Any):
            raise RuntimeError("database is locked")

        monkeypatch.setattr(stack.store, "claim_orphaned_deliveries", broken)

        stack.bridge.connect()  # must not raise
        assert stack.bridge.wait_for_startup_maintenance()

        assert "Telegram delivery recovery failed" in caplog.text
        stack.bridge.disconnect()

    def test_drain_failure_at_startup_is_logged_not_raised(
        self, make_stack, http, caplog
    ):
        stack = make_stack()

        def broken() -> None:
            raise RuntimeError("queue unreadable")

        stack.bridge._drain_notification_queue = broken

        stack.bridge.connect()
        assert stack.bridge.wait_for_startup_maintenance()

        assert "Channel startup maintenance failed" in caplog.text
        stack.bridge.disconnect()

    def test_store_without_a_ledger_is_tolerated(self, make_stack):
        stack = make_stack()
        stack.bridge._session_store = object()  # an old/foreign store
        assert stack.bridge.recover_interrupted() == ZERO


# ---------------------------------------------------------------------------
# The restart notice goes only where it is allowed to go, and only a few times
# ---------------------------------------------------------------------------


class TestNoticeAuthorization:
    def queued_stack(self, make_stack, http, monkeypatch, **kwargs):
        first = make_stack()
        crash(first, monkeypatch, http, "processing")
        second = restart(first, make_stack, **kwargs)
        second.bridge.recover_interrupted()
        assert count(second.store, "channel_notification_deliveries") == 1
        return second

    def test_notice_cannot_be_redirected_to_another_chat(
        self, make_stack, http, monkeypatch
    ):
        second = self.queued_stack(make_stack, http, monkeypatch)
        second.store._db.execute(
            "UPDATE channel_notification_deliveries SET recipient = ?", (STRANGER,)
        )
        second.store._db.commit()

        second.bridge._drain_notification_queue()

        assert http.calls == []  # ledger says CHAT; the queue row says otherwise
        status = second.store._db.execute(
            "SELECT status FROM channel_notification_deliveries"
        ).fetchone()[0]
        assert status == "failed"

    def test_notice_cannot_be_redirected_to_another_requester(
        self, make_stack, http, monkeypatch
    ):
        second = self.queued_stack(make_stack, http, monkeypatch)
        second.store._db.execute(
            "UPDATE channel_notification_deliveries SET requester_id = ?, owner_id = ?",
            ("telegram:user:5", "telegram:user:5"),
        )
        second.store._db.commit()

        second.bridge._drain_notification_queue()

        assert http.calls == []

    def test_notice_needs_the_ledger_row_to_still_be_interrupted(
        self, make_stack, http, monkeypatch
    ):
        second = self.queued_stack(make_stack, http, monkeypatch)
        second.store._db.execute("DELETE FROM channel_delivery_ledger")
        second.store._db.commit()

        second.bridge._drain_notification_queue()

        assert http.calls == []

    def test_notice_is_not_sent_if_the_chat_is_no_longer_authorised(
        self, make_stack, http, monkeypatch
    ):
        first = make_stack()
        crash(first, monkeypatch, http, "processing")
        # After the restart the allowlist no longer contains the chat.
        second = restart(first, make_stack, allowed_chat="111222333")
        second.bridge.recover_interrupted()

        second.bridge._drain_notification_queue()

        assert http.calls == []

    def test_notice_attempts_are_bounded_by_the_queue(
        self, make_stack, http, monkeypatch
    ):
        second = self.queued_stack(make_stack, http, monkeypatch)
        http.script = [api_error(400, "Bad Request: chat not found")] * 20

        for _ in range(8):
            second.store._db.execute(
                "UPDATE channel_notification_deliveries "
                "SET next_attempt_at = datetime('now', '-1 seconds')"
            )
            second.store._db.commit()
            second.bridge._drain_notification_queue()

        assert len(http.calls) == 3  # the queue's attempt limit, no more
        attempts = second.store._db.execute(
            "SELECT attempts FROM channel_notification_deliveries"
        ).fetchone()[0]
        assert attempts == 3
        second.bridge.disconnect()  # cancels the retry timer

    def test_shared_principals_never_get_a_notice(self, make_stack, http):
        stack = make_stack()
        stack.store.begin_delivery(
            "telegram",
            "tg-9",
            update_id="9",
            chat_id=CHAT,
            requester_id="rest:key:abc",
            owner_id="rest:key:abc",
            session_key="k",
        )
        row = stack.store.get_delivery_routing("telegram", correlation_id="tg-9")

        assert stack.bridge._queue_recovery_notice(row) is False
        assert count(stack.store, "channel_notification_deliveries") == 0
        assert stack.store.get_delivery("tg-9")["recovery_action"] == "notice_refused"


# ---------------------------------------------------------------------------
# Diagnostics surface (secret-free)
# ---------------------------------------------------------------------------


class TestDiagnostics:
    def test_snapshot_has_ledger_counts_and_polling_health(self, make_stack, http):
        stack = make_stack()
        deliver(stack, update(UPDATE))

        snapshot = stack.bridge.delivery_diagnostics()

        assert snapshot["ledger"]["counts"]["delivered"] == 1
        assert snapshot["ledger"]["unresolved"] == 0
        poll = snapshot["channels"]["telegram"]
        assert poll["conflict_count"] == 0 and poll["poll_errors"] == 0
        rendered = json.dumps(snapshot)  # JSON-serialisable for a status route
        assert TOKEN not in rendered and CHAT not in rendered

    def test_unresolved_rows_are_counted(self, make_stack, http, monkeypatch):
        stack = make_stack()
        crash(stack, monkeypatch, http, "processing")
        assert stack.bridge.delivery_diagnostics()["ledger"]["unresolved"] == 1
