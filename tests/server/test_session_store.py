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
        assert legacy["conversation_history"][0]["content"] == (
            "legacy group history"
        )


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


class TestPendingResponse:
    def test_set_and_get(self, store):
        store.get_or_create("user1", "twilio")
        store.set_pending_response("user1", "twilio", "full long response text here")
        session = store.get_or_create("user1", "twilio")
        assert session["pending_response"] == "full long response text here"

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
