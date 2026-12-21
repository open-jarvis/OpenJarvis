"""Deterministic offline tests for the Telegram 120/300-second lifecycle."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

pytest.importorskip("fastapi", reason="openjarvis[server] not installed")

from openjarvis.channels._stubs import (
    BaseChannel,
    ChannelMessage,
    ChannelStatus,
)
from openjarvis.core.events import EventBus
from openjarvis.server.channel_bridge import (
    ChannelBridge,
    _LONG_REQUEST_PROGRESS_DEDUP_PREFIX,
    _LONG_REQUEST_RESULT_DEDUP_PREFIX,
)
from openjarvis.server.session_store import SessionStore


CHAT = "424242424"
REQUESTER = "telegram:user:424242424"
OWNER = REQUESTER
CID = "tg-long-request-1"
UPDATE_ID = "7101"


class FakeTelegram(BaseChannel):
    channel_id = "telegram"

    def __init__(self) -> None:
        self._status = ChannelStatus.CONNECTED
        self.sent = []

    def connect(self) -> None:
        self._status = ChannelStatus.CONNECTED

    def disconnect(self) -> None:
        self._status = ChannelStatus.DISCONNECTED

    def send(self, channel: str, content: str, **kwargs) -> bool:
        self.sent.append((channel, content))
        return True

    def status(self) -> ChannelStatus:
        return self._status

    def list_channels(self) -> list[str]:
        return ["telegram"]

    def on_message(self, handler) -> None:
        self._handlers = getattr(self, "_handlers", [])
        self._handlers.append(handler)


@pytest.fixture
def stack(tmp_path):
    store = SessionStore(db_path=str(tmp_path / "sessions.db"))
    channel = FakeTelegram()
    system = MagicMock()
    system.ask.return_value = {"content": "done"}
    bridge = ChannelBridge(
        channels={"telegram": channel},
        session_store=store,
        bus=EventBus(record_history=True),
        system=system,
        allowed_chat_ids={"telegram": CHAT},
        allowed_user_ids={"telegram": CHAT},
    )
    yield SimpleNamespace(
        store=store,
        channel=channel,
        system=system,
        bridge=bridge,
    )
    try:
        bridge.close()
    except Exception:
        pass


def begin_delivery(store: SessionStore) -> None:
    assert store.begin_delivery(
        "telegram",
        CID,
        update_id=UPDATE_ID,
        chat_id=CHAT,
        requester_id=REQUESTER,
        owner_id=OWNER,
        session_key="telegram:user:424242424",
        reply_to_message_id="55",
    )
    assert store.advance_delivery("telegram", CID, "processing")


def wait_for_job(store: SessionStore, state: str, timeout: float = 1.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = store.get_channel_request(CID)
        if row and row["state"] == state:
            return row
        time.sleep(0.01)
    row = store.get_channel_request(CID)
    assert row is not None
    assert row["state"] == state
    return row


def test_completion_before_initial_window_is_returned_directly(
    stack,
    monkeypatch,
):
    begin_delivery(stack.store)
    monkeypatch.setattr(
        stack.bridge,
        "_handle_chat_impl",
        lambda *args, **kwargs: "done",
    )

    reply = stack.bridge._handle_chat(
        "telegram:user:424242424",
        "מה מצב הבית?",
        "telegram",
        4000,
        requester_id=REQUESTER,
        chat_id=CHAT,
        owner_id=OWNER,
        correlation_id=CID,
    )

    assert reply == "done"
    wait_for_job(stack.store, "completed")


def test_progress_at_initial_window_and_late_completion_use_queue_dedup(
    stack,
    monkeypatch,
):
    import openjarvis.server.channel_bridge as bridge_module

    begin_delivery(stack.store)
    release = threading.Event()
    monkeypatch.setattr(bridge_module, "_INITIAL_TELEGRAM_RESPONSE_SECONDS", 0.05)
    monkeypatch.setattr(bridge_module, "_MAX_LONG_REQUEST_SECONDS", 1.0)

    def slow_impl(*args, **kwargs):
        release.wait(1.0)
        return "late result"

    monkeypatch.setattr(stack.bridge, "_handle_chat_impl", slow_impl)

    reply = stack.bridge._handle_chat(
        "telegram:user:424242424",
        "בדוק מצב בית",
        "telegram",
        4000,
        requester_id=REQUESTER,
        chat_id=CHAT,
        owner_id=OWNER,
        correlation_id=CID,
    )

    assert reply == ""
    time.sleep(0.05)
    release.set()

    wait_for_job(stack.store, "completed")
    status = stack.store.get_notification_status(
        f"{_LONG_REQUEST_RESULT_DEDUP_PREFIX}{CID}"
    )
    assert status is not None
    assert status["status"] == "pending"

    stack.store.queue_notification(
        f"{_LONG_REQUEST_RESULT_DEDUP_PREFIX}{CID}",
        "telegram",
        CHAT,
        "duplicate",
        requester_id=REQUESTER,
        owner_id=OWNER,
    )
    count = stack.store._db.execute(
        "SELECT COUNT(*) FROM channel_notification_deliveries "
        "WHERE dedup_key = ?",
        (f"{_LONG_REQUEST_RESULT_DEDUP_PREFIX}{CID}",),
    ).fetchone()[0]
    assert count == 1


def test_worker_timeout_is_not_misreported_as_progress(
    stack,
    monkeypatch,
):
    begin_delivery(stack.store)
    def worker_timeout(*args, **kwargs):
        raise TimeoutError("worker timeout")

    monkeypatch.setattr(stack.bridge, "_handle_chat_impl", worker_timeout)

    reply = stack.bridge._handle_chat(
        "telegram:user:424242424",
        "timeout",
        "telegram",
        4000,
        requester_id=REQUESTER,
        chat_id=CHAT,
        owner_id=OWNER,
        correlation_id=CID,
    )

    assert reply == ""
    wait_for_job(stack.store, "interrupted")
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        ledger = stack.store.get_delivery(CID)
        if (
            ledger["state"] == "delivery_failed"
            and ledger["reason"] == "worker_timeout"
        ):
            break
        time.sleep(0.01)
    ledger = stack.store.get_delivery(CID)
    assert ledger["state"] == "delivery_failed"
    assert ledger["reason"] == "worker_timeout"
    count = stack.store._db.execute(
        "SELECT COUNT(*) FROM channel_notification_deliveries "
        "WHERE dedup_key LIKE 'long-progress:%'",
    ).fetchone()[0]
    assert count == 0


def test_absolute_300_style_timeout_marks_failed_and_queues_final(
    stack,
    monkeypatch,
):
    import openjarvis.server.channel_bridge as bridge_module

    begin_delivery(stack.store)
    monkeypatch.setattr(bridge_module, "_INITIAL_TELEGRAM_RESPONSE_SECONDS", 0.005)
    monkeypatch.setattr(bridge_module, "_MAX_LONG_REQUEST_SECONDS", 0.15)

    def never_finish(*args, **kwargs):
        time.sleep(0.5)
        return "too late"

    monkeypatch.setattr(stack.bridge, "_handle_chat_impl", never_finish)

    reply = stack.bridge._handle_chat(
        "telegram:user:424242424",
        "מעבר גבול הזמן",
        "telegram",
        4000,
        requester_id=REQUESTER,
        chat_id=CHAT,
        owner_id=OWNER,
        correlation_id=CID,
    )

    assert reply == ""
    wait_for_job(stack.store, "timed_out", timeout=1.0)
    ledger = stack.store.get_delivery(CID)
    assert ledger["state"] == "delivery_failed"
    assert ledger["reason"] == "absolute_300_seconds"
    assert ledger["recovery_action"] == "notice_pending"
    assert (
        stack.store.get_notification_status(
            f"{_LONG_REQUEST_RESULT_DEDUP_PREFIX}{CID}"
        )
        is not None
    )


def test_timeout_result_send_attempt_is_not_replayed(
    stack,
    monkeypatch,
):
    import openjarvis.server.channel_bridge as bridge_module

    begin_delivery(stack.store)
    monkeypatch.setattr(bridge_module, "_INITIAL_TELEGRAM_RESPONSE_SECONDS", 0.02)
    monkeypatch.setattr(bridge_module, "_MAX_LONG_REQUEST_SECONDS", 0.15)
    monkeypatch.setattr(
        stack.bridge,
        "_handle_chat_impl",
        lambda *args, **kwargs: time.sleep(0.5) or "too late",
    )

    assert (
        stack.bridge._handle_chat(
            "telegram:user:424242424",
            "timeout result",
            "telegram",
            4000,
            requester_id=REQUESTER,
            chat_id=CHAT,
            owner_id=OWNER,
            correlation_id=CID,
        )
        == ""
    )
    wait_for_job(stack.store, "timed_out", timeout=1.0)

    stack.bridge._drain_notification_queue()
    assert len(stack.channel.sent) == 1
    ledger = stack.store.get_delivery(CID)
    assert ledger["recovery_action"] == "notice_pending"

    stack.bridge._drain_notification_queue()
    assert len(stack.channel.sent) == 1


def test_user_cancellation_sets_cancel_event_and_terminal_state(
    stack,
    monkeypatch,
):
    import openjarvis.server.channel_bridge as bridge_module
    from openjarvis.tools.request_context import get_tool_cancel_event

    begin_delivery(stack.store)
    monkeypatch.setattr(bridge_module, "_INITIAL_TELEGRAM_RESPONSE_SECONDS", 0.02)
    monkeypatch.setattr(bridge_module, "_MAX_LONG_REQUEST_SECONDS", 1.0)

    def cancellable_impl(*args, **kwargs):
        cancel_event = get_tool_cancel_event()
        cancel_event.wait(0.5)
        return "late"

    monkeypatch.setattr(stack.bridge, "_handle_chat_impl", cancellable_impl)

    reply = stack.bridge._handle_chat(
        "telegram:user:424242424",
        "עבודה ארוכה",
        "telegram",
        4000,
        requester_id=REQUESTER,
        chat_id=CHAT,
        owner_id=OWNER,
        correlation_id=CID,
    )
    assert reply == ""
    time.sleep(0.05)

    cancelled = stack.bridge._cancel_channel_request(
        chat_id=CHAT,
        requester_id=REQUESTER,
        owner_id=OWNER,
    )
    assert "בוטלה" in cancelled
    wait_for_job(stack.store, "cancelled")
    ledger = stack.store.get_delivery(CID)
    assert ledger["state"] == "delivery_failed"
    assert ledger["reason"] == "user_cancel"


def test_cancellation_is_requester_and_chat_scoped(stack, monkeypatch):
    import openjarvis.server.channel_bridge as bridge_module

    begin_delivery(stack.store)
    monkeypatch.setattr(bridge_module, "_INITIAL_TELEGRAM_RESPONSE_SECONDS", 0.02)
    monkeypatch.setattr(bridge_module, "_MAX_LONG_REQUEST_SECONDS", 1.0)
    monkeypatch.setattr(
        stack.bridge,
        "_handle_chat_impl",
        lambda *args, **kwargs: time.sleep(0.5) or "late",
    )

    assert (
        stack.bridge._handle_chat(
            "telegram:user:424242424",
            "עבודה",
            "telegram",
            4000,
            requester_id=REQUESTER,
            chat_id=CHAT,
            owner_id=OWNER,
            correlation_id=CID,
        )
        == ""
    )
    wait_for_job(stack.store, "progress")

    stranger_result = stack.bridge._cancel_channel_request(
        chat_id="999000111",
        requester_id="telegram:user:999000111",
        owner_id="telegram:user:999000111",
    )
    assert "אין" in stranger_result
    assert stack.store.get_channel_request(CID)["state"] == "progress"


def test_progress_notification_deduplicates_by_correlation_id(stack):
    begin_delivery(stack.store)
    assert stack.store.begin_channel_request(
        CID,
        channel_type="telegram",
        chat_id=CHAT,
        sender_id="telegram:user:424242424",
        requester_id=REQUESTER,
        owner_id=OWNER,
        session_key="telegram:user:424242424",
        update_id=UPDATE_ID,
        absolute_deadline=time.time() + 300,
    )

    assert stack.bridge._queue_long_request_progress(
        CID,
        CHAT,
        REQUESTER,
        OWNER,
        "עבודה",
    )
    assert not stack.bridge._queue_long_request_progress(
        CID,
        CHAT,
        REQUESTER,
        OWNER,
        "עבודה",
    )
    count = stack.store._db.execute(
        "SELECT COUNT(*) FROM channel_notification_deliveries "
        "WHERE dedup_key = ?",
        (f"{_LONG_REQUEST_PROGRESS_DEDUP_PREFIX}{CID}",),
    ).fetchone()[0]
    assert count == 1


def test_delivered_result_notification_is_not_replayed(stack):
    begin_delivery(stack.store)
    assert stack.store.advance_delivery("telegram", CID, "reply_generated")
    assert stack.store.advance_delivery(
        "telegram",
        CID,
        "send_attempted",
        expected_from="reply_generated",
    )
    assert stack.store.advance_delivery(
        "telegram",
        CID,
        "delivered",
        expected_from="send_attempted",
    )
    assert stack.bridge._queue_long_request_result(
        CID,
        CHAT,
        REQUESTER,
        OWNER,
        "late duplicate",
    )

    stack.bridge._drain_notification_queue()
    status = stack.store.get_notification_status(
        f"{_LONG_REQUEST_RESULT_DEDUP_PREFIX}{CID}"
    )
    assert status is not None
    assert status["status"] == "failed"
    assert stack.channel.sent == []


def test_stale_notification_is_retained_for_ownership_recovery(stack):
    assert stack.store.queue_notification(
        "stale:notification",
        "telegram",
        CHAT,
        "preserve me",
        requester_id=REQUESTER,
        owner_id=OWNER,
        process_id="process:other",
    )

    stack.bridge._drain_notification_queue()
    row = stack.store._db.execute(
        "SELECT status, last_error FROM channel_notification_deliveries "
        "WHERE dedup_key = 'stale:notification'"
    ).fetchone()
    assert row is not None
    assert row["status"] == "failed"


def test_reused_update_id_replaces_terminal_channel_job(stack):
    assert stack.store.begin_channel_request(
        CID,
        channel_type="telegram",
        chat_id=CHAT,
        sender_id="telegram:user:424242424",
        requester_id=REQUESTER,
        owner_id=OWNER,
        session_key="telegram:user:424242424",
        update_id=UPDATE_ID,
        absolute_deadline=time.time() + 300,
    )
    assert stack.store.advance_channel_request(
        CID,
        "completed",
        expected_from="queued",
    )
    assert stack.store.begin_channel_request(
        CID,
        channel_type="telegram",
        chat_id=CHAT,
        sender_id="telegram:user:424242424",
        requester_id=REQUESTER,
        owner_id=OWNER,
        session_key="telegram:user:424242424",
        update_id=UPDATE_ID,
        absolute_deadline=time.time() + 300,
    )
    row = stack.store.get_channel_request(CID)
    assert row is not None
    assert row["state"] == "queued"


def test_terminal_channel_jobs_are_pruned(stack):
    assert stack.store.begin_channel_request(
        CID,
        channel_type="telegram",
        chat_id=CHAT,
        sender_id="telegram:user:424242424",
        requester_id=REQUESTER,
        owner_id=OWNER,
        session_key="telegram:user:424242424",
        update_id=UPDATE_ID,
        absolute_deadline=time.time() + 300,
    )
    assert stack.store.advance_channel_request(
        CID,
        "cancelled",
        expected_from="queued",
    )
    stack.store._db.execute(
        "UPDATE channel_request_jobs "
        "SET updated_at = ? WHERE correlation_id = ?",
        (time.time() - 30 * 86400, CID),
    )
    stack.store._db.commit()
    assert stack.store.prune_channel_requests(older_than_days=7) == 1
    assert stack.store.get_channel_request(CID) is None


def test_late_worker_result_is_not_appended_after_cancellation(
    stack,
):
    begin_delivery(stack.store)
    assert stack.store.begin_channel_request(
        CID,
        channel_type="telegram",
        chat_id=CHAT,
        sender_id="telegram:user:424242424",
        requester_id=REQUESTER,
        owner_id=OWNER,
        session_key="telegram:user:424242424",
        update_id=UPDATE_ID,
        absolute_deadline=time.time() + 300,
    )
    state = {
        "cancel_event": threading.Event(),
        "deadline_at": time.time() + 300,
        "progress_sent": False,
        "sender_id": "telegram:user:424242424",
        "chat_id": CHAT,
        "requester_id": REQUESTER,
        "owner_id": OWNER,
        "content": "cancel me later",
    }
    with stack.bridge._channel_request_lock:
        stack.bridge._channel_request_states[CID] = state
        stack.bridge._channel_request_futures[CID] = None

    assert "cancelled" in stack.bridge._cancel_channel_request(
        chat_id=CHAT,
        requester_id=REQUESTER,
        owner_id=OWNER,
    )
    stack.system.ask.side_effect = (
        lambda *args, **kwargs: {"content": "late answer"}
    )
    assert stack.bridge._handle_chat_impl(
        "telegram:user:424242424",
        "cancel me later",
        "telegram",
        4000,
        requester_id=REQUESTER,
        chat_id=CHAT,
        owner_id=OWNER,
        correlation_id=CID,
    ) == ""
    wait_for_job(stack.store, "cancelled")
    session = stack.store.get_or_create(
        "telegram:user:424242424",
        "telegram",
        requester_id=REQUESTER,
        owner_id=OWNER,
    )
    assistant_entries = [
        item
        for item in session["conversation_history"]
        if item.get("role") == "assistant"
    ]
    assert assistant_entries == []


def test_early_update_receipt_claim_prevents_redelivery(stack):
    msg = ChannelMessage(
        channel="telegram",
        sender=CHAT,
        content="מה מצב הבית?",
        message_id="55",
        conversation_id=CHAT,
        metadata={
            "chat_type": "private",
            "update_id": UPDATE_ID,
            "correlation_id": CID,
        },
    )

    assert stack.bridge._on_telegram_update_received(msg) is True
    assert stack.bridge._on_telegram_update_received(msg) is False
    receipts = stack.store._db.execute(
        "SELECT COUNT(*) FROM channel_update_receipts "
        "WHERE channel_type = 'telegram' AND update_id = ?",
        (UPDATE_ID,),
    ).fetchone()[0]
    assert receipts == 1


def test_textless_update_also_claims_durable_receipt(stack):
    msg = ChannelMessage(
        channel="telegram",
        sender=CHAT,
        content="",
        message_id="56",
        conversation_id=CHAT,
        metadata={
            "chat_type": "private",
            "update_id": "7102",
            "correlation_id": "tg-textless-7102",
        },
    )

    assert stack.bridge._on_telegram_update_received(msg) is True
    assert stack.bridge._on_telegram_update_received(msg) is False
    receipt = stack.store._db.execute(
        "SELECT COUNT(*) FROM channel_update_receipts "
        "WHERE channel_type = 'telegram' AND update_id = '7102'"
    ).fetchone()[0]
    assert receipt == 1


def test_nested_request_context_preserves_300_second_deadline():
    from openjarvis.tools.request_context import (
        get_execution_deadline,
        request_context,
    )

    with request_context(
        requester_id=REQUESTER,
        chat_id=CHAT,
        correlation_id=CID,
        owner_id=OWNER,
        lane="interactive",
        deadline_timeout=300.0,
    ):
        outer = get_execution_deadline()
        with request_context(
            requester_id=REQUESTER,
            chat_id=CHAT,
            correlation_id=CID,
            owner_id=OWNER,
            lane="interactive",
            deadline_timeout=120.0,
        ):
            inner = get_execution_deadline()
        assert outer is not None
        assert inner is not None
        assert inner <= outer
        assert 0 < outer - time.monotonic() <= 300.0


def test_bounded_active_queue_returns_overload(stack):
    for index in range(12):
        correlation_id = f"{CID}-{index}"
        with stack.bridge._channel_request_lock:
            stack.bridge._channel_request_states[correlation_id] = {
                "deadline_at": time.time() + 300,
                "progress_sent": False,
            }

    reply = stack.bridge._handle_chat(
        "telegram:user:424242424",
        "one more request",
        "telegram",
        4000,
        requester_id=REQUESTER,
        chat_id=CHAT,
        owner_id=OWNER,
        correlation_id=f"{CID}-overflow",
    )
    assert "עומס" in reply or "queue is full" in reply


def test_repeated_saturation_recovers_without_thread_growth(stack, monkeypatch):
    import openjarvis.server.channel_bridge as bridge_module

    monkeypatch.setattr(bridge_module, "_INITIAL_TELEGRAM_RESPONSE_SECONDS", 0.005)
    monkeypatch.setattr(bridge_module, "_MAX_LONG_REQUEST_SECONDS", 1.0)

    worker_names_before = {
        thread.name
        for thread in threading.enumerate()
        if thread.name.startswith("openjarvis-channel-request")
    }

    for cycle in range(3):
        release = threading.Event()

        def blocking_impl(*args, **kwargs):
            release.wait(2.0)
            return f"cycle-{cycle}"

        monkeypatch.setattr(stack.bridge, "_handle_chat_impl", blocking_impl)
        for index in range(12):
            assert (
                stack.bridge._handle_chat(
                    "telegram:user:424242424",
                    f"saturated-{cycle}-{index}",
                    "telegram",
                    4000,
                    requester_id=REQUESTER,
                    chat_id=CHAT,
                    owner_id=OWNER,
                    correlation_id=f"{CID}-{cycle}-{index}",
                )
                == ""
            )

        overload_reply = stack.bridge._handle_chat(
            "telegram:user:424242424",
            "overflow",
            "telegram",
            4000,
            requester_id=REQUESTER,
            chat_id=CHAT,
            owner_id=OWNER,
            correlation_id=f"{CID}-{cycle}-overflow",
        )
        assert "queue is full" in overload_reply
        release.set()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            with stack.bridge._channel_request_lock:
                active = len(stack.bridge._channel_request_states)
            if active == 0:
                break
            time.sleep(0.01)
        with stack.bridge._channel_request_lock:
            assert len(stack.bridge._channel_request_states) == 0

    worker_names_after = {
        thread.name
        for thread in threading.enumerate()
        if thread.name.startswith("openjarvis-channel-request")
    }
    assert len(worker_names_after) <= max(4, len(worker_names_before) + 4)


def test_close_cancels_active_future_and_event(stack):
    import concurrent.futures

    cancel_event = threading.Event()
    future = concurrent.futures.Future()
    state = {
        "cancel_event": cancel_event,
        "deadline_at": time.time() + 300,
        "progress_sent": False,
        "future": future,
        "timer": None,
    }
    with stack.bridge._channel_request_lock:
        stack.bridge._channel_request_states[CID] = state
        stack.bridge._channel_request_futures[CID] = future

    stack.bridge.close()
    assert cancel_event.is_set()
    assert future.cancelled()


def test_shutdown_cancels_queued_states_and_is_idempotent(stack):
    import concurrent.futures
    import sqlite3

    for index in range(5):
        cid = f"{CID}-shutdown-{index}"
        cancel_event = threading.Event()
        future = concurrent.futures.Future()
        state = {
            "cancel_event": cancel_event,
            "deadline_at": time.time() + 300,
            "progress_sent": False,
            "future": future,
            "timer": None,
        }
        with stack.bridge._channel_request_lock:
            stack.bridge._channel_request_states[cid] = state
            stack.bridge._channel_request_futures[cid] = future

    stack.bridge.close()
    stack.bridge.close()
    assert stack.bridge._closing is True
    with stack.bridge._channel_request_lock:
        assert stack.bridge._channel_request_states == {}
        assert stack.bridge._channel_request_futures == {}
    assert not stack.bridge._channel_request_accepting_result(
        channel_type="telegram",
        correlation_id=CID,
    )
    with pytest.raises(sqlite3.ProgrammingError):
        stack.store._db.execute("SELECT 1").fetchone()


def test_notification_send_attempt_is_fenced_after_restart(tmp_path):
    db = tmp_path / "sessions.db"
    first = SessionStore(db_path=str(db))
    assert first.queue_notification(
        "fenced:notification",
        "telegram",
        CHAT,
        "may have sent",
        requester_id=REQUESTER,
        owner_id=OWNER,
    )
    assert first.mark_notification_send_attempt("fenced:notification")
    first._db.close()

    second = SessionStore(db_path=str(db))
    status = second.get_notification_status("fenced:notification")
    assert status is not None
    assert status["status"] == "failed"
    assert int(status["attempts"]) >= 3
    assert int(status["send_attempted"]) == 1
    assert second.get_pending_notifications(limit=100) == []
    second.close()


def test_restart_marks_active_job_interrupted(tmp_path):
    db = tmp_path / "sessions.db"
    first = SessionStore(db_path=str(db))
    assert first.begin_channel_request(
        CID,
        channel_type="telegram",
        chat_id=CHAT,
        sender_id="telegram:user:424242424",
        requester_id=REQUESTER,
        owner_id=OWNER,
        session_key="telegram:user:424242424",
        update_id=UPDATE_ID,
        absolute_deadline=time.time() + 300,
    )
    # A process crash does not call SessionStore.close(); close only the
    # sqlite handle to leave the active row pending for the next boot.
    first._db.close()

    second = SessionStore(db_path=str(db))
    row = second.get_channel_request(CID)
    assert row is not None
    assert row["state"] == "interrupted"
    assert row["reason"] == "process_restart"
    second.close()
