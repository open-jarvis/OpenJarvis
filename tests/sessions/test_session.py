"""Tests for session management (Phase 15.4)."""

from __future__ import annotations

import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from openjarvis.sessions.session import (
    Session,
    SessionIdentity,
    SessionStore,
)


class TestSession:
    def test_create_session(self):
        session = Session(session_id="s1")
        assert session.session_id == "s1"
        assert len(session.messages) == 0

    def test_add_message(self):
        session = Session(session_id="s1")
        session.add_message("user", "Hello")
        assert len(session.messages) == 1
        assert session.messages[0].role == "user"
        assert session.messages[0].content == "Hello"
        assert session.last_activity > 0


class TestSessionIdentity:
    def test_create_identity(self):
        identity = SessionIdentity(
            user_id="u1",
            display_name="Alice",
            channel_ids={"telegram": "t123"},
        )
        assert identity.user_id == "u1"
        assert identity.channel_ids["telegram"] == "t123"


class TestSessionStore:
    def _make_store(self, tmp_path, **kwargs):
        return SessionStore(db_path=tmp_path / "sessions.db", **kwargs)

    def test_create_session(self, tmp_path):
        store = self._make_store(tmp_path)
        session = store.get_or_create("user1", display_name="Alice")
        assert session.session_id != ""
        assert session.identity is not None
        assert session.identity.user_id == "user1"
        store.close()

    def test_legacy_session_fails_closed_without_explicit_owner(self, tmp_path):
        store = self._make_store(tmp_path)
        with store._db_lock:
            store._conn.execute(
                "INSERT INTO sessions "
                "(session_id, user_id, owner_id, display_name, channel_ids, "
                " created_at, last_activity, metadata) "
                "VALUES (?, ?, NULL, '', '{}', ?, ?, '{}')",
                ("legacy-session", "alice", 1.0, 1.0),
            )
            store._conn.commit()

        assert store.get_for_requester("legacy-session", "alice") is None
        assert all(
            item.session_id != "legacy-session"
            for item in store.list_for_requester("alice")
        )
        store.close()

    def test_get_existing_session(self, tmp_path):
        store = self._make_store(tmp_path)
        s1 = store.get_or_create("user1")
        s2 = store.get_or_create("user1")
        assert s1.session_id == s2.session_id
        store.close()

    def test_owner_mismatch_rejected_for_get_and_append(self, tmp_path):
        store = self._make_store(tmp_path)
        session = store.get_or_create(
            "alice",
            owner_id="alice",
        )

        assert store.get(session.session_id, requester_id="bob") is None
        assert (
            store.get(
                session.session_id,
                owner_id="bob",
            )
            is None
        )
        with pytest.raises(PermissionError):
            store.save_message(
                session.session_id,
                "user",
                "cross-owner",
                requester_id="bob",
            )
        store.close()

    def test_save_message(self, tmp_path):
        store = self._make_store(tmp_path)
        session = store.get_or_create("user1")
        store.save_message(session.session_id, "user", "Hello")
        store.save_message(session.session_id, "assistant", "Hi there!")

        # Reload session
        reloaded = store.get_or_create("user1")
        assert len(reloaded.messages) == 2
        assert reloaded.messages[0].content == "Hello"
        assert reloaded.messages[1].content == "Hi there!"
        store.close()

    def test_link_channel(self, tmp_path):
        store = self._make_store(tmp_path)
        session = store.get_or_create("user1")
        store.link_channel(session.session_id, "telegram", "t123")
        store.link_channel(session.session_id, "discord", "d456")

        reloaded = store.get_or_create("user1")
        assert reloaded.identity.channel_ids.get("telegram") == "t123"
        assert reloaded.identity.channel_ids.get("discord") == "d456"
        store.close()

    def test_session_expiry(self, tmp_path):
        store = self._make_store(tmp_path, max_age_hours=0.0001)  # ~0.36 seconds
        s1 = store.get_or_create("user1")
        time.sleep(0.5)
        s2 = store.get_or_create("user1")
        assert s1.session_id != s2.session_id
        store.close()

    def test_decay(self, tmp_path):
        store = self._make_store(tmp_path, max_age_hours=0.0001)
        store.get_or_create("user1")
        time.sleep(0.5)
        removed = store.decay()
        assert removed >= 1
        store.close()

    def test_list_sessions(self, tmp_path):
        store = self._make_store(tmp_path)
        store.get_or_create("user1")
        store.get_or_create("user2")
        sessions = store.list_sessions()
        assert len(sessions) == 2
        store.close()

    def test_consolidation(self, tmp_path):
        from unittest.mock import patch

        now = time.time()
        with patch("openjarvis.sessions.session.time.time", return_value=now):
            store = self._make_store(tmp_path, consolidation_threshold=5)
            session = store.get_or_create("user1")
            for i in range(6):
                store.save_message(session.session_id, "user", f"msg {i}")

        reloaded = store.get_or_create("user1")
        assert len(reloaded.messages) == 4
        assert reloaded.messages[0].role == "system"
        assert "msg 0" in reloaded.messages[0].content
        assert "msg 2" in reloaded.messages[0].content
        assert [m.content for m in reloaded.messages[1:]] == [
            "msg 3",
            "msg 4",
            "msg 5",
        ]
        store.close()

    def test_consolidation_places_summary_before_kept_messages_and_repeats(
        self, tmp_path
    ):
        from unittest.mock import patch

        base = time.time() - 100.0
        ts = iter([base + i for i in range(30)])
        with patch(
            "openjarvis.sessions.session.time.time", side_effect=lambda: next(ts)
        ):
            store = self._make_store(tmp_path, consolidation_threshold=4)
            session = store.get_or_create("user1")
            for i in range(5):
                store.save_message(session.session_id, "user", f"msg {i}")

            reloaded = store.get_or_create("user1")
            assert len(reloaded.messages) == 4
            assert reloaded.messages[0].role == "system"
            assert reloaded.messages[0].timestamp < reloaded.messages[1].timestamp
            assert [m.content for m in reloaded.messages[1:]] == [
                "msg 2",
                "msg 3",
                "msg 4",
            ]

            store.save_message(session.session_id, "user", "msg 5")
            reloaded2 = store.get_or_create("user1")
            assert len(reloaded2.messages) == 4
            assert reloaded2.messages[0].role == "system"
            assert reloaded2.messages[0].timestamp < reloaded2.messages[1].timestamp
            assert [m.content for m in reloaded2.messages[1:]] == [
                "msg 3",
                "msg 4",
                "msg 5",
            ]
        store.close()

    def test_consolidation_rolls_back_when_summary_cannot_be_saved(self, tmp_path):
        store = SessionStore(tmp_path / "sessions.db", consolidation_threshold=10)
        session = store.get_or_create("test-user")
        messages = [f"message {i}" for i in range(6)]
        for text in messages:
            store.save_message(session.session_id, "user", text)
        store._conn.execute(
            "CREATE TEMP TRIGGER reject_summary BEFORE INSERT ON session_messages "
            "WHEN NEW.role = 'system' BEGIN SELECT RAISE(ABORT, 'fixture failure'); END"
        )

        with pytest.raises(sqlite3.IntegrityError, match="fixture failure"):
            store.consolidate(session.session_id)

        store.save_message(session.session_id, "user", "later message")
        store.close()
        reopened = SessionStore(tmp_path / "sessions.db")
        assert [m.content for m in reopened.get_or_create("test-user").messages] == [
            *messages,
            "later message",
        ]
        reopened.close()

    def test_consolidation_orders_summary_before_legacy_null_times(self, tmp_path):
        store = SessionStore(tmp_path / "sessions.db", consolidation_threshold=10)
        session = store.get_or_create("test-user")
        for i in range(6):
            store.save_message(session.session_id, "user", f"message {i}")
        with store._conn:
            store._conn.execute(
                "UPDATE session_messages SET timestamp = NULL WHERE session_id = ?",
                (session.session_id,),
            )

        store.consolidate(session.session_id)

        summary, *kept = store.get_or_create("test-user").messages
        assert summary.role == "system"
        assert [m.content for m in kept] == ["message 3", "message 4", "message 5"]
        store.close()

    def test_concurrent_saves_consolidate_only_once(self, tmp_path, monkeypatch):
        path = tmp_path / "sessions.db"
        first = SessionStore(path, consolidation_threshold=8)
        second = SessionStore(path, consolidation_threshold=8)
        session = first.get_or_create("test-user")
        for i in range(8):
            first.save_message(session.session_id, "user", f"message {i}")
        barrier = Barrier(2, timeout=5)

        def wait_for_both(consolidate):
            def run(session_id, *, threshold):
                barrier.wait()
                consolidate(session_id, threshold=threshold)

            return run

        for store in (first, second):
            monkeypatch.setattr(
                store, "_consolidate", wait_for_both(store._consolidate)
            )

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = [
                    pool.submit(store.save_message, session.session_id, "user", text)
                    for store, text in ((first, "new first"), (second, "new second"))
                ]
                for result in results:
                    result.result()
            summary, *kept = first.get_or_create("test-user").messages
            assert summary.role == "system"
            kept_text = [message.content for message in kept]
            assert kept_text[:3] == ["message 5", "message 6", "message 7"]
            assert set(kept_text[3:]) == {"new first", "new second"}
        finally:
            first.close()
            second.close()

    def test_cross_channel_session(self, tmp_path):
        store = self._make_store(tmp_path)
        s1 = store.get_or_create("user1", channel="telegram", channel_user_id="t1")
        store.save_message(s1.session_id, "user", "From Telegram", channel="telegram")
        store.link_channel(s1.session_id, "discord", "d1")
        store.save_message(s1.session_id, "user", "From Discord", channel="discord")

        reloaded = store.get_or_create("user1")
        assert len(reloaded.messages) == 2
        assert reloaded.messages[0].channel == "telegram"
        assert reloaded.messages[1].channel == "discord"
        store.close()
