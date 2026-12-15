"""SQLite-backed session store for channel conversations."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from functools import wraps
from pathlib import Path
from typing import Any, Dict, List, Optional

from openjarvis.core.paths import get_config_dir

logger = logging.getLogger(__name__)

_MAX_HISTORY_TURNS = 20


def _db_locked(func):
    """Serialize access to a session-store connection shared by worker threads."""

    @wraps(func)
    def wrapped(self, *args, **kwargs):
        with self._db_lock:
            return func(self, *args, **kwargs)

    return wrapped


class SessionStore:
    """Manages per-sender, per-channel conversation sessions.

    Each session tracks conversation history, notification preferences,
    and pending long responses for the ``/more`` command.
    """

    def __init__(self, db_path: str = "") -> None:
        if not db_path:
            db_path = str(get_config_dir() / "sessions.db")
        # Ensure the parent directory exists (skip for :memory:)
        if db_path != ":memory:":
            from openjarvis.security.file_utils import secure_create

            secure_create(Path(db_path))
        self._db_lock = threading.RLock()
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._create_tables()

    # ------------------------------------------------------------------
    # Schema
    # ------------------------------------------------------------------

    @_db_locked
    def _create_tables(self) -> None:
        self._db.executescript(
            """\
            CREATE TABLE IF NOT EXISTS channel_sessions (
                sender_id                    TEXT    NOT NULL,
                channel_type                 TEXT    NOT NULL,
                conversation_history         TEXT    NOT NULL DEFAULT '[]',
                preferred_notification_channel TEXT,
                notification_recipient       TEXT,
                pending_response             TEXT,
                created_at                   TIMESTAMP DEFAULT (datetime('now')),
                updated_at                   TIMESTAMP DEFAULT (datetime('now')),
                PRIMARY KEY (sender_id, channel_type)
            );
            CREATE INDEX IF NOT EXISTS idx_sessions_updated_at
                ON channel_sessions (updated_at);
            CREATE TABLE IF NOT EXISTS channel_update_receipts (
                channel_type TEXT NOT NULL,
                update_id TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT (datetime('now')),
                PRIMARY KEY (channel_type, update_id)
            );
            CREATE INDEX IF NOT EXISTS idx_update_receipts_created_at
                ON channel_update_receipts (created_at);
            """
        )
        columns = {
            row[1]
            for row in self._db.execute(
                "PRAGMA table_info(channel_sessions)"
            ).fetchall()
        }
        if "notification_recipient" not in columns:
            self._db.execute(
                "ALTER TABLE channel_sessions "
                "ADD COLUMN notification_recipient TEXT"
            )
        self._db.commit()

    @_db_locked
    def clear_notification_preference(
        self,
        sender_id: str,
        channel_type: str,
    ) -> None:
        """Clear the notification destination for a channel session."""
        self._db.execute(
            "UPDATE channel_sessions "
            "SET preferred_notification_channel = NULL, "
            "notification_recipient = NULL, "
            "updated_at = datetime('now') "
            "WHERE sender_id = ? AND channel_type = ?",
            (sender_id, channel_type),
        )
        self._db.commit()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @_db_locked
    def claim_update(self, channel_type: str, update_id: str) -> bool:
        """Atomically claim a channel update ID for one-time processing."""
        channel_type = str(channel_type or "").strip()
        update_id = str(update_id or "").strip()
        if not channel_type or not update_id:
            return True
        self._db.execute(
            "DELETE FROM channel_update_receipts "
            "WHERE created_at < datetime('now', '-7 days')"
        )
        cursor = self._db.execute(
            "INSERT OR IGNORE INTO channel_update_receipts "
            "(channel_type, update_id) VALUES (?, ?)",
            (channel_type, update_id),
        )
        self._db.commit()
        return cursor.rowcount == 1

    @_db_locked
    def get_or_create(self, sender_id: str, channel_type: str) -> Dict[str, Any]:
        row = self._db.execute(
            "SELECT * FROM channel_sessions WHERE sender_id = ? AND channel_type = ?",
            (sender_id, channel_type),
        ).fetchone()
        if row is None:
            self._db.execute(
                "INSERT INTO channel_sessions (sender_id, channel_type) VALUES (?, ?)",
                (sender_id, channel_type),
            )
            self._db.commit()
            return {
                "sender_id": sender_id,
                "channel_type": channel_type,
                "conversation_history": [],
                "preferred_notification_channel": None,
                "notification_recipient": None,
                "pending_response": None,
            }
        return {
            "sender_id": row["sender_id"],
            "channel_type": row["channel_type"],
            "conversation_history": json.loads(row["conversation_history"]),
            "preferred_notification_channel": row["preferred_notification_channel"],
            "notification_recipient": row["notification_recipient"],
            "pending_response": row["pending_response"],
        }

    @_db_locked
    def append_message(
        self,
        sender_id: str,
        channel_type: str,
        role: str,
        content: str,
        *,
        correlation_id: str = "",
        action_outcome: str = "",
    ) -> None:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            row = self._db.execute(
                "SELECT conversation_history FROM channel_sessions "
                "WHERE sender_id = ? AND channel_type = ?",
                (sender_id, channel_type),
            ).fetchone()
            if row is None:
                self._db.rollback()
                return
            history: List[Dict[str, str]] = json.loads(row["conversation_history"])
            entry: Dict[str, str] = {
                "role": role,
                "content": content,
            }
            if correlation_id:
                entry["correlation_id"] = correlation_id
            if action_outcome:
                entry["action_outcome"] = action_outcome
            history.append(entry)
            if len(history) > _MAX_HISTORY_TURNS:
                history = history[-_MAX_HISTORY_TURNS:]
            self._db.execute(
                "UPDATE channel_sessions "
                "SET conversation_history = ?, "
                "updated_at = datetime('now') "
                "WHERE sender_id = ? AND channel_type = ?",
                (json.dumps(history), sender_id, channel_type),
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

    @_db_locked
    def set_notification_preference(
        self,
        sender_id: str,
        channel_type: str,
        preferred: str,
        recipient: str = "",
    ) -> None:
        self._db.execute(
            "UPDATE channel_sessions "
            "SET preferred_notification_channel = ?, "
            "notification_recipient = ?, "
            "updated_at = datetime('now') "
            "WHERE sender_id = ? AND channel_type = ?",
            (preferred, recipient or None, sender_id, channel_type),
        )
        self._db.commit()

    @_db_locked
    def set_pending_response(
        self,
        sender_id: str,
        channel_type: str,
        response: str,
    ) -> None:
        self._db.execute(
            "UPDATE channel_sessions "
            "SET pending_response = ?, "
            "updated_at = datetime('now') "
            "WHERE sender_id = ? AND channel_type = ?",
            (response, sender_id, channel_type),
        )
        self._db.commit()

    @_db_locked
    def clear_pending_response(self, sender_id: str, channel_type: str) -> None:
        self.set_pending_response(sender_id, channel_type, None)

    @_db_locked
    def expire_sessions(self, max_age_hours: int = 24) -> int:
        cur = self._db.execute(
            "UPDATE channel_sessions "
            "SET conversation_history = '[]', "
            "pending_response = NULL "
            "WHERE updated_at < datetime('now', ? || ' hours')",
            (f"-{max_age_hours}",),
        )
        self._db.commit()
        return cur.rowcount

    @_db_locked
    def get_last_active_channel(self, sender_id: str) -> Optional[str]:
        row = self._db.execute(
            "SELECT channel_type FROM channel_sessions "
            "WHERE sender_id = ? "
            "ORDER BY updated_at DESC LIMIT 1",
            (sender_id,),
        ).fetchone()
        return row["channel_type"] if row else None

    @_db_locked
    def get_notification_targets(self) -> List[Dict[str, str]]:
        """Return all senders with a notification channel."""
        rows = self._db.execute(
            "SELECT sender_id, channel_type, "
            "preferred_notification_channel, notification_recipient "
            "FROM channel_sessions "
            "WHERE preferred_notification_channel IS NOT NULL"
        ).fetchall()
        return [dict(r) for r in rows]

    @_db_locked
    def close(self) -> None:
        self._db.close()
