"""Tests for channel session store."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from openjarvis.server.session_store import SessionStore


@pytest.fixture
def store():
    with tempfile.TemporaryDirectory() as tmpdir:
        s = SessionStore(db_path=str(Path(tmpdir) / "sessions.db"))
        yield s
        s.close()


class TestGetOrCreate:
    def test_owner_qualified_key_rejects_mismatched_owner(
        self,
        store,
    ):
        qualified = "fake:owner:alice:sender:shared-sender"
        store.get_or_create(
            qualified,
            "fake",
            requester_id="alice",
            owner_id="alice",
        )

        with pytest.raises(PermissionError):
            store.get_or_create(
                qualified,
                "fake",
                requester_id="bob",
                owner_id="bob",
            )
        with pytest.raises(PermissionError):
            store.append_message(
                qualified,
                "fake",
                "user",
                "cross-owner",
                requester_id="bob",
                owner_id="bob",
            )
        with pytest.raises(PermissionError):
            store.set_pending_response(
                qualified,
                "fake",
                "cross-owner",
                requester_id="bob",
                owner_id="bob",
            )
        with pytest.raises(PermissionError):
            store.get_pending_response(
                qualified,
                "fake",
                requester_id="bob",
                owner_id="bob",
            )
        with pytest.raises(PermissionError):
            store.get_notification_preference(
                qualified,
                "fake",
                requester_id="bob",
                owner_id="bob",
            )

    def test_creates_new_session(self, store):
        session = store.get_or_create("user123", "twilio")
        assert session["sender_id"] == "user123"
        assert session["channel_type"] == "twilio"
        assert session["conversation_history"] == []
        assert session["preferred_notification_channel"] is None
        assert session["pending_response"] is None

    def test_returns_existing_session(self, store):
        store.get_or_create("user123", "twilio")
        store.append_message("user123", "twilio", "user", "hello")
        session = store.get_or_create("user123", "twilio")
        assert len(session["conversation_history"]) == 1

    def test_separate_sessions_per_channel(self, store):
        store.get_or_create("user123", "twilio")
        store.get_or_create("user123", "slack")
        store.append_message("user123", "twilio", "user", "hello via sms")
        twilio_session = store.get_or_create("user123", "twilio")
        slack_session = store.get_or_create("user123", "slack")
        assert len(twilio_session["conversation_history"]) == 1
        assert len(slack_session["conversation_history"]) == 0

    def test_legacy_chat_history_is_not_assigned_to_a_new_sender(self, store):
        store.get_or_create("-222", "telegram")
        store.append_message("-222", "telegram", "user", "legacy group history")

        composite = store.get_or_create(
            "telegram:user:111:chat:-222",
            "telegram",
        )

        assert composite["conversation_history"] == []
        legacy = store.get_or_create("-222", "telegram")
        assert legacy["conversation_history"][0]["content"] == ("legacy group history")

    def test_same_native_sender_is_isolated_by_requester_and_restart(
        self,
        tmp_path,
    ):
        db_path = str(tmp_path / "sessions.db")
        first = SessionStore(db_path=db_path)
        first.get_or_create(
            "shared-sender",
            "fake",
            requester_id="alice",
        )
        first.get_or_create(
            "shared-sender",
            "fake",
            requester_id="bob",
        )
        first.append_message(
            "shared-sender",
            "fake",
            "user",
            "alice only",
            requester_id="alice",
        )
        first.append_message(
            "shared-sender",
            "fake",
            "assistant",
            "bob only",
            requester_id="bob",
        )
        first.close()

        reopened = SessionStore(db_path=db_path)
        alice_session = reopened.get_or_create(
            "shared-sender",
            "fake",
            requester_id="alice",
        )
        bob_session = reopened.get_or_create(
            "shared-sender",
            "fake",
            requester_id="bob",
        )
        assert [m["content"] for m in alice_session["conversation_history"]] == [
            "alice only"
        ]
        assert [m["content"] for m in bob_session["conversation_history"]] == [
            "bob only"
        ]
        reopened.close()

    def test_ownerless_composite_session_migrates_only_for_matching_requester(
        self,
        tmp_path,
    ):
        db_path = str(tmp_path / "sessions.db")
        store = SessionStore(db_path=db_path)
        with store._db_lock:
            store._db.execute(
                "INSERT INTO channel_sessions "
                "(sender_id, channel_type, conversation_history, "
                " requester_id, owner_id) "
                "VALUES (?, ?, ?, NULL, NULL)",
                (
                    "telegram:user:111:chat:-222",
                    "telegram",
                    '[{"role":"user","content":"legacy"}]',
                ),
            )
            store._db.commit()

        bob = store.get_or_create(
            "telegram:user:111:chat:-222",
            "telegram",
            requester_id="telegram:user:222",
        )
        alice = store.get_or_create(
            "telegram:user:111:chat:-222",
            "telegram",
            requester_id="telegram:user:111",
        )
        assert bob["conversation_history"] == []
        assert [m["content"] for m in alice["conversation_history"]] == ["legacy"]
        store.close()


class TestListChannelSessions:
    def test_lists_telegram_history_and_excludes_other_channels(self, store):
        store.get_or_create("telegram-user", "telegram")
        store.append_message(
            "telegram-user",
            "telegram",
            "user",
            "incoming",
        )
        store.append_message(
            "telegram-user",
            "telegram",
            "assistant",
            "outgoing",
        )
        store.get_or_create("slack-user", "slack")
        store.append_message("slack-user", "slack", "user", "not telegram")

        sessions = store.list_channel_sessions("telegram", limit=50)

        assert len(sessions) == 1
        assert sessions[0]["sender_id"] == "telegram-user"
        assert [item["role"] for item in sessions[0]["conversation_history"]] == [
            "user",
            "assistant",
        ]


class TestAppendMessage:
    def test_appends_message(self, store):
        store.get_or_create("user1", "slack")
        store.append_message("user1", "slack", "user", "hi")
        store.append_message("user1", "slack", "assistant", "hello!")
        session = store.get_or_create("user1", "slack")
        assert len(session["conversation_history"]) == 2
        assert session["conversation_history"][0] == {
            "role": "user",
            "content": "hi",
        }
        assert session["conversation_history"][1] == {
            "role": "assistant",
            "content": "hello!",
        }

    def test_concurrent_appends_from_separate_stores_keep_both_messages(
        self, tmp_path, monkeypatch
    ):
        """Concurrent read-modify-write appends must not overwrite each other."""
        import sqlite3
        import threading

        db_path = str(tmp_path / "sessions.db")
        seed = SessionStore(db_path=db_path)
        seed.get_or_create("user1", "slack")
        seed.close()

        first_read = threading.Event()
        release_first_read = threading.Event()
        original_connect = sqlite3.connect

        class ControlledConnection(sqlite3.Connection):
            def execute(self, sql, parameters=(), /):
                if "SELECT conversation_history" in sql and not first_read.is_set():
                    first_read.set()
                    assert release_first_read.wait(timeout=5)
                return super().execute(sql, parameters)

        def connect(*args, **kwargs):
            kwargs["factory"] = ControlledConnection
            return original_connect(*args, **kwargs)

        monkeypatch.setattr(sqlite3, "connect", connect)
        stores = [SessionStore(db_path=db_path), SessionStore(db_path=db_path)]
        errors = []

        def append(store, content):
            try:
                store.append_message("user1", "slack", "user", content)
            except Exception as exc:  # noqa: BLE001 - capture race symptoms
                errors.append(exc)

        first = threading.Thread(target=append, args=(stores[0], "first"))
        second = threading.Thread(target=append, args=(stores[1], "second"))
        first.start()
        assert first_read.wait(timeout=5)
        second.start()
        release_first_read.set()
        first.join(timeout=5)
        second.join(timeout=5)

        assert errors == []
        assert not first.is_alive()
        assert not second.is_alive()
        for store in stores:
            store.close()
        check = SessionStore(db_path=db_path)
        history = check.get_or_create("user1", "slack")["conversation_history"]
        check.close()
        assert {message["content"] for message in history} == {"first", "second"}

    def test_caps_history_at_max_turns(self, store):
        store.get_or_create("user1", "slack")
        for i in range(25):
            store.append_message("user1", "slack", "user", f"msg {i}")
        session = store.get_or_create("user1", "slack")
        assert len(session["conversation_history"]) == 20
        assert session["conversation_history"][0]["content"] == "msg 5"


class TestUpdateReceipts:
    def test_update_id_is_claimed_once(self, store):
        assert store.claim_update("telegram", "update-55") is True
        assert store.claim_update("telegram", "update-55") is False
        assert store.claim_update("telegram", "update-56") is True


class TestNotificationPreference:
    def test_set_and_get(self, store):
        store.get_or_create("user1", "twilio")
        store.set_notification_preference("user1", "twilio", "slack")
        session = store.get_or_create("user1", "twilio")
        assert session["preferred_notification_channel"] == "slack"

    def test_shared_native_sender_preference_is_owner_qualified(self, store):
        store.set_notification_preference(
            "shared-sender",
            "slack",
            "slack",
            recipient="C-ALICE",
            requester_id="slack:user:alice",
            owner_id="alice",
        )
        store.set_notification_preference(
            "shared-sender",
            "slack",
            "slack",
            recipient="C-BOB",
            requester_id="slack:user:bob",
            owner_id="bob",
        )
        alice = store.get_notification_preference(
            "shared-sender",
            "slack",
            requester_id="slack:user:alice",
            owner_id="alice",
        )
        bob = store.get_notification_preference(
            "shared-sender",
            "slack",
            requester_id="slack:user:bob",
            owner_id="bob",
        )
        assert alice["notification_recipient"] == "C-ALICE"
        assert bob["notification_recipient"] == "C-BOB"

    def test_native_recipient_is_persisted(self, store):
        store.get_or_create("telegram:user:111:chat:-222", "telegram")
        store.set_notification_preference(
            "telegram:user:111:chat:-222",
            "telegram",
            "telegram",
            recipient="-222",
        )
        session = store.get_or_create(
            "telegram:user:111:chat:-222",
            "telegram",
        )
        assert session["notification_recipient"] == "-222"


class TestNotificationDeliveries:
    def test_reopen_preserves_stale_process_owned_pending_notification(
        self,
        tmp_path,
    ):
        db_path = str(tmp_path / "sessions.db")
        seed = SessionStore(db_path=db_path)
        seed.queue_notification(
            "stale-notification",
            "slack",
            "C123",
            "old process",
            requester_id="alice",
            process_id="process:old",
        )
        seed.close()

        reopened = SessionStore(db_path=db_path)
        status = reopened.get_notification_status("stale-notification")
        assert status is not None
        assert status["status"] == "pending"
        reopened.close()

    def test_missing_owner_is_rejected(self, store):
        assert (
            store.queue_notification(
                "notification-no-owner",
                "telegram",
                "-222",
                "must not queue",
                requester_id="",
                process_id="",
            )
            is False
        )

    def test_queue_is_duplicate_safe_and_persists_status(self, store):
        queued = store.queue_notification(
            "notification-1",
            "telegram",
            "-222",
            "הודעה בעברית",
        )
        duplicate = store.queue_notification(
            "notification-1",
            "telegram",
            "-222",
            "הודעה בעברית",
        )

        assert queued is True
        assert duplicate is False
        assert (
            store.mark_notification_status(
                "notification-1",
                "sent",
            )
            is True
        )
        status = store.get_notification_status("notification-1")
        assert status["status"] == "sent"
        assert status["attempts"] == 1

    def test_failed_notification_is_due_for_bounded_retry(self, store):
        assert store.queue_notification(
            "notification-2",
            "telegram",
            "-222",
            "retry",
        )
        assert store.mark_notification_status(
            "notification-2",
            "failed",
            error="API unavailable",
            retry_delay_seconds=1,
        )
        status = store.get_notification_status("notification-2")
        assert status["status"] == "failed"
        assert status["last_error"] == "API unavailable"

    def test_restart_queue_excludes_sent_notifications(self, store):
        store.queue_notification(
            "notification-pending",
            "telegram",
            "-222",
            "pending",
        )
        store.queue_notification(
            "notification-sent",
            "telegram",
            "-222",
            "sent",
        )
        store.mark_notification_status("notification-sent", "sent")

        pending = store.get_pending_notifications()
        assert [item["dedup_key"] for item in pending] == ["notification-pending"]


class TestPendingResponse:
    def test_set_and_get(self, store):
        store.get_or_create("user1", "twilio")
        store.set_pending_response("user1", "twilio", "full long response text here")
        session = store.get_or_create("user1", "twilio")
        assert session["pending_response"] == "full long response text here"

    def test_shared_native_sender_pending_is_owner_qualified(self, store):
        store.set_pending_response(
            "shared-sender",
            "slack",
            "alice pending",
            requester_id="slack:user:alice",
            owner_id="alice",
        )
        store.set_pending_response(
            "shared-sender",
            "slack",
            "bob pending",
            requester_id="slack:user:bob",
            owner_id="bob",
        )
        assert (
            store.get_pending_response(
                "shared-sender",
                "slack",
                requester_id="slack:user:alice",
                owner_id="alice",
            )
            == "alice pending"
        )
        assert (
            store.get_pending_response(
                "shared-sender",
                "slack",
                requester_id="slack:user:bob",
                owner_id="bob",
            )
            == "bob pending"
        )

    def test_clear_pending(self, store):
        store.get_or_create("user1", "twilio")
        store.set_pending_response("user1", "twilio", "some text")
        store.clear_pending_response("user1", "twilio")
        session = store.get_or_create("user1", "twilio")
        assert session["pending_response"] is None


class TestExpireSessions:
    def test_expire_clears_old_history(self, store):
        store.get_or_create("user1", "twilio")
        store.append_message("user1", "twilio", "user", "old message")
        # Force the updated_at to be old
        store._db.execute(
            "UPDATE channel_sessions SET updated_at = datetime('now', '-25 hours')"
        )
        store._db.commit()
        store.expire_sessions(max_age_hours=24)
        session = store.get_or_create("user1", "twilio")
        assert session["conversation_history"] == []


class TestLastActiveChannel:
    def test_returns_most_recent(self, store):
        store.get_or_create("user1", "twilio")
        store.get_or_create("user1", "slack")
        store.append_message("user1", "slack", "user", "latest")
        result = store.get_last_active_channel("user1")
        assert result == "slack"

    def test_returns_none_for_unknown_user(self, store):
        assert store.get_last_active_channel("nobody") is None


class TestInMemoryDatabase:
    """``:memory:`` is a SQLite sentinel, not a path — it must not be created.

    ``secure_create`` treats it as a filename, which fails outright on Windows
    (``:`` is illegal there) and litters the working directory elsewhere.
    """

    def test_in_memory_store_is_usable(self):
        s = SessionStore(db_path=":memory:")
        try:
            session = s.get_or_create("user1", "twilio")
            assert session["sender_id"] == "user1"
        finally:
            s.close()

    def test_in_memory_store_creates_no_file(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        before = set(tmp_path.iterdir())
        s = SessionStore(db_path=":memory:")
        try:
            assert set(tmp_path.iterdir()) == before
            assert not (tmp_path / ":memory:").exists()
        finally:
            s.close()
