"""Tests for iMessage AppleScript daemon."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path


def _create_fake_chat_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
        CREATE TABLE chat (
            ROWID INTEGER PRIMARY KEY,
            chat_identifier TEXT, display_name TEXT
        );
        CREATE TABLE chat_message_join (
            chat_id INTEGER, message_id INTEGER
        );
        CREATE TABLE message (
            ROWID INTEGER PRIMARY KEY, text TEXT,
            handle_id INTEGER, date INTEGER, is_from_me INTEGER
        );
    """)
    conn.execute("INSERT INTO handle VALUES (1, '+15551234567')")
    conn.execute("INSERT INTO chat VALUES (1, '+15551234567', 'Test Chat')")
    conn.execute("INSERT INTO chat_message_join VALUES (1, 1)")
    conn.execute(
        "INSERT INTO message VALUES (1, 'Hello agent', 1, 700000000000000000, 0)"
    )
    conn.commit()
    conn.close()


def test_poll_new_messages(tmp_path: Path) -> None:
    from openjarvis.channels.imessage_daemon import poll_new_messages

    db_path = tmp_path / "chat.db"
    _create_fake_chat_db(db_path)
    messages = poll_new_messages(
        db_path=str(db_path),
        last_rowid=0,
        chat_identifier="+15551234567",
    )
    assert len(messages) == 1
    assert messages[0]["text"] == "Hello agent"
    assert messages[0]["rowid"] == 1


def test_poll_skips_old_messages(tmp_path: Path) -> None:
    from openjarvis.channels.imessage_daemon import poll_new_messages

    db_path = tmp_path / "chat.db"
    _create_fake_chat_db(db_path)
    messages = poll_new_messages(
        db_path=str(db_path),
        last_rowid=1,
        chat_identifier="+15551234567",
    )
    assert len(messages) == 0


def test_poll_filters_by_chat(tmp_path: Path) -> None:
    from openjarvis.channels.imessage_daemon import poll_new_messages

    db_path = tmp_path / "chat.db"
    _create_fake_chat_db(db_path)
    messages = poll_new_messages(
        db_path=str(db_path),
        last_rowid=0,
        chat_identifier="+15559999999",
    )
    assert len(messages) == 0


def test_poll_skips_own_messages(tmp_path: Path) -> None:
    from openjarvis.channels.imessage_daemon import poll_new_messages

    db_path = tmp_path / "chat.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
        CREATE TABLE chat (
            ROWID INTEGER PRIMARY KEY,
            chat_identifier TEXT, display_name TEXT
        );
        CREATE TABLE chat_message_join (
            chat_id INTEGER, message_id INTEGER
        );
        CREATE TABLE message (
            ROWID INTEGER PRIMARY KEY, text TEXT,
            handle_id INTEGER, date INTEGER, is_from_me INTEGER
        );
    """)
    conn.execute("INSERT INTO handle VALUES (1, '+15551234567')")
    conn.execute("INSERT INTO chat VALUES (1, '+15551234567', 'Test')")
    conn.execute("INSERT INTO chat_message_join VALUES (1, 1)")
    conn.execute(
        "INSERT INTO message VALUES (1, 'My own msg', 1, 700000000000000000, 1)"
    )
    conn.commit()
    conn.close()
    messages = poll_new_messages(
        db_path=str(db_path),
        last_rowid=0,
        chat_identifier="+15551234567",
    )
    assert len(messages) == 0


def test_run_daemon_preserves_native_requester_and_owner(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from openjarvis.channels import imessage_daemon

    pid_file = tmp_path / "imessage.pid"
    monkeypatch.setattr(imessage_daemon, "_PID_FILE", str(pid_file))
    monkeypatch.setattr(
        imessage_daemon,
        "_get_max_rowid",
        lambda db_path: 0,
    )
    monkeypatch.setattr(
        imessage_daemon,
        "poll_new_messages",
        lambda **kwargs: [{"rowid": 1, "text": "hello"}],
    )
    monkeypatch.setattr(
        imessage_daemon,
        "send_imessage",
        lambda chat, message: True,
    )
    captured = {}

    def handler(text: str) -> str:
        from openjarvis.tools.request_context import (
            get_chat_id,
            get_correlation_id,
            get_execution_deadline,
            get_owner_id,
            get_requester_id,
        )

        captured.update(
            {
                "requester": get_requester_id(),
                "owner": get_owner_id(),
                "chat": get_chat_id(),
                "correlation": get_correlation_id(),
                "text": text,
                "pid": pid_file.read_text().strip(),
                "deadline": get_execution_deadline(),
            }
        )
        return "done"

    imessage_daemon.run_daemon(
        chat_identifier="+15551234567",
        db_path=str(tmp_path / "chat.db"),
        handler=handler,
        poll_interval=0,
        max_iterations=1,
        daemon_pid=999999,
        owner_id="alice",
    )

    assert captured["requester"] == "imessage:user:+15551234567"
    assert captured["owner"] == "alice"
    assert captured["chat"] == "+15551234567"
    assert captured["correlation"]
    assert captured["pid"] == str(__import__("os").getpid())
    deadline = captured["deadline"]
    assert deadline is not None
    assert 0 < deadline - time.monotonic() <= 120.0


def test_send_imessage_rejects_recipient_injection(monkeypatch) -> None:
    from openjarvis.channels import imessage_daemon

    monkeypatch.setattr(
        imessage_daemon.subprocess,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("osascript must not run")
        ),
    )
    assert (
        imessage_daemon.send_imessage(
            '+15551234567" end tell\nset x to 1',
            "Hello",
        )
        is False
    )


def test_run_daemon_logs_failed_imessage_delivery(
    tmp_path: Path,
    monkeypatch,
    caplog,
) -> None:
    from openjarvis.channels import imessage_daemon

    pid_file = tmp_path / "imessage.pid"
    monkeypatch.setattr(imessage_daemon, "_PID_FILE", str(pid_file))
    monkeypatch.setattr(
        imessage_daemon,
        "poll_new_messages",
        lambda **kwargs: [{"rowid": 1, "text": "hello"}],
    )
    send_calls = []

    def send_false(chat, message):
        send_calls.append((chat, message))
        return False

    monkeypatch.setattr(imessage_daemon, "send_imessage", send_false)

    imessage_daemon.run_daemon(
        chat_identifier="+15551234567",
        db_path=str(tmp_path / "chat.db"),
        handler=lambda text: "done",
        poll_interval=0,
        max_iterations=1,
        daemon_pid=999999,
        owner_id="alice",
    )

    assert send_calls == [("+15551234567", "done")]
    assert "iMessage delivery failed" in caplog.text
