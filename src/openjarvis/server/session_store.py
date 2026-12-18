"""SQLite-backed session store for channel conversations."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from functools import wraps
from pathlib import Path
from typing import Any, Dict, List, Optional

from openjarvis.core.paths import get_config_dir

logger = logging.getLogger(__name__)

_MAX_HISTORY_TURNS = 20
_MAX_NOTIFICATION_ATTEMPTS = 3


def _parse_owner_qualified_sender_key(
    sender_id: str,
    channel_type: str,
) -> tuple[str, str]:
    """Parse ``<channel>:owner:<owner>:sender:<native>`` keys."""
    sender_id = str(sender_id or "").strip()
    channel_type = str(channel_type or "").strip()
    prefix = f"{channel_type}:owner:"
    if not sender_id.startswith(prefix):
        return "", ""
    owner_rest = sender_id[len(prefix) :]
    existing_owner, separator, native_sender = owner_rest.partition(":sender:")
    if not separator:
        return "", ""
    return str(existing_owner or "").strip(), str(native_sender or "").strip()


def _normalize_telegram_notification_recipient(recipient: str) -> str:
    recipient = str(recipient or "").strip()
    if not recipient:
        return ""
    if ":chat:" in recipient:
        return recipient.rsplit(":chat:", 1)[1].strip()
    if ":sender:" in recipient:
        recipient = recipient.rsplit(":sender:", 1)[1].strip()
    if recipient.startswith("telegram:user:"):
        recipient = recipient.removeprefix("telegram:user:")
    if recipient.startswith("telegram:chat:"):
        recipient = recipient.removeprefix("telegram:chat:")
    if recipient.startswith("telegram:"):
        recipient = recipient.removeprefix("telegram:")
    return recipient.strip()


def _owned_sender_key(
    sender_id: str,
    channel_type: str,
    requester_id: str,
    owner_id: str = "",
) -> str:
    """Resolve an owner-qualified channel session key without double nesting."""
    sender_id = str(sender_id or "").strip()
    channel_type = str(channel_type or "").strip()
    requester_id = str(requester_id or "").strip()
    owner_id = str(owner_id or "").strip() or requester_id
    if not owner_id:
        return sender_id
    existing_owner, native_sender = _parse_owner_qualified_sender_key(
        sender_id,
        channel_type,
    )
    if existing_owner:
        if existing_owner != owner_id:
            raise PermissionError(
                "Channel session sender key owner does not match requester owner"
            )
        if native_sender and requester_id:
            if channel_type == "telegram" and native_sender.startswith(
                "telegram:user:"
            ):
                composite_rest = native_sender[len("telegram:user:") :]
                native_principal = composite_rest.split(":chat:", 1)[0].strip()
                allowed_requesters = {
                    str(owner_id or "").strip(),
                    str(native_principal or "").strip(),
                    f"telegram:user:{native_principal}",
                }
                if native_principal and requester_id not in allowed_requesters:
                    raise PermissionError(
                        "Owner-qualified Telegram native key does not match requester"
                    )
        return sender_id
    prefix = f"{channel_type}:owner:"
    return f"{prefix}{owner_id}:sender:{sender_id}"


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
                requester_id                 TEXT,
                owner_id                     TEXT,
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
            CREATE TABLE IF NOT EXISTS channel_notification_deliveries (
                dedup_key TEXT PRIMARY KEY,
                channel_type TEXT NOT NULL,
                recipient TEXT NOT NULL,
                requester_id TEXT,
                owner_id TEXT,
                process_id TEXT,
                message TEXT NOT NULL,
                status TEXT NOT NULL
                    CHECK(status IN ('pending', 'sent', 'failed')),
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                created_at TIMESTAMP DEFAULT (datetime('now')),
                updated_at TIMESTAMP DEFAULT (datetime('now')),
                next_attempt_at TIMESTAMP DEFAULT (datetime('now'))
            );
            CREATE INDEX IF NOT EXISTS idx_notification_deliveries_status
                ON channel_notification_deliveries(status, next_attempt_at);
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
                "ALTER TABLE channel_sessions ADD COLUMN notification_recipient TEXT"
            )
        if "requester_id" not in columns:
            self._db.execute(
                "ALTER TABLE channel_sessions ADD COLUMN requester_id TEXT"
            )
        if "owner_id" not in columns:
            self._db.execute("ALTER TABLE channel_sessions ADD COLUMN owner_id TEXT")
        delivery_columns = {
            row[1]
            for row in self._db.execute(
                "PRAGMA table_info(channel_notification_deliveries)"
            ).fetchall()
        }
        if "requester_id" not in delivery_columns:
            self._db.execute(
                "ALTER TABLE channel_notification_deliveries "
                "ADD COLUMN requester_id TEXT"
            )
        if "process_id" not in delivery_columns:
            self._db.execute(
                "ALTER TABLE channel_notification_deliveries ADD COLUMN process_id TEXT"
            )
        if "owner_id" not in delivery_columns:
            self._db.execute(
                "ALTER TABLE channel_notification_deliveries ADD COLUMN owner_id TEXT"
            )
        self._db.commit()
        # Pending/failed work is durable across server lifetimes. Rebind it
        # to the new process instead of deleting it, while sent rows stay
        # append-only history.
        current_process_id = f"process:{os.getpid()}"
        self._db.execute(
            "UPDATE channel_notification_deliveries "
            "SET process_id = ?, updated_at = datetime('now') "
            "WHERE status IN ('pending', 'failed') "
            "AND process_id IS NOT NULL AND process_id != ?",
            (current_process_id, current_process_id),
        )
        self._db.commit()

        # Retire sent/stale terminal history only; never pending/failed work.
        self._db.execute(
            "DELETE FROM channel_notification_deliveries "
            "WHERE status = 'sent' "
            "AND process_id IS NOT NULL AND process_id != ?",
            (current_process_id,),
        )
        self._db.commit()

    def _requester_may_own_session(self, requester_id: str) -> bool:
        """Fail closed for shared or synthetic personal-session principals."""
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            return True
        try:
            from openjarvis.tools.request_context import (
                is_shared_personal_principal,
            )

            return not is_shared_personal_principal(requester_id)
        except Exception:
            return not (
                requester_id.startswith("rest:key:")
                or requester_id.lower().startswith("synthetic:")
                or requester_id.lower().startswith("process:")
                or requester_id.lower().startswith("daemon:")
                or requester_id.lower().startswith("worker:")
            )

    def _sender_matches_requester(
        self,
        sender_id: str,
        channel_type: str,
        requester_id: str,
    ) -> bool:
        """Whether an ownerless sender key belongs to the matching requester.

        Native IDs for ordinary channels are intentionally accepted as the
        first claimant of an ownerless row.  Composite Telegram/iMessage/Slack
        sender keys carry an explicit native principal and must match that
        principal exactly before legacy migration is allowed.
        """
        sender_id = str(sender_id or "").strip()
        channel_type = str(channel_type or "").strip()
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            return False
        for prefix in (
            f"{channel_type}:user:",
            "telegram:user:",
            "imessage:user:",
            "slack:user:",
        ):
            if sender_id.startswith(prefix):
                rest = sender_id[len(prefix) :]
                native_id = rest.split(":chat:", 1)[0].strip()
                exact_principal = f"{prefix}{native_id}"
                if exact_principal != requester_id:
                    return False
                return True
        if sender_id.startswith(f"{channel_type}:owner:"):
            owner_rest = sender_id[len(f"{channel_type}:owner:") :].split(
                ":sender:",
                1,
            )[0]
            return owner_rest == requester_id
        # Native sender IDs have no embedded identity.  The first trusted
        # requester to claim an ownerless row is the migration claimant.
        return True

    def _resolve_owned_sender(
        self,
        sender_id: str,
        channel_type: str,
        requester_id: str,
        *,
        create_if_missing: bool = True,
        owner_id: str = "",
    ) -> str:
        """Resolve/migrate an owner-qualified internal sender key.

        Ownerless rows are migrated in-place only for a matching trusted
        requester.  A mismatched requester receives a separate row, never the
        ownerless or another owner's conversation history.
        """
        sender_id = str(sender_id or "").strip()
        channel_type = str(channel_type or "").strip()
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        if requester_id and not self._requester_may_own_session(requester_id):
            raise PermissionError(
                "Shared or synthetic principals cannot own personal channel sessions"
            )
        if owner_id and not self._requester_may_own_session(owner_id):
            raise PermissionError(
                "Shared or synthetic principals cannot own personal channel sessions"
            )
        if not owner_id:
            return sender_id

        internal_sender_id = _owned_sender_key(
            sender_id,
            channel_type,
            requester_id,
            owner_id,
        )
        row = self._db.execute(
            "SELECT sender_id, owner_id, requester_id "
            "FROM channel_sessions "
            "WHERE sender_id = ? AND channel_type = ?",
            (internal_sender_id, channel_type),
        ).fetchone()
        if row is not None:
            existing_owner = str(row["owner_id"] or "").strip()
            existing_requester = str(row["requester_id"] or "").strip()
            if existing_owner and owner_id and existing_owner != owner_id:
                raise PermissionError("Channel session owner does not match requester")
            if (
                existing_requester
                and requester_id
                and existing_requester != requester_id
            ):
                raise PermissionError("Channel session requester does not match owner")
            if existing_owner == owner_id or (
                not existing_owner
                and (
                    existing_requester == owner_id
                    or (requester_id and existing_requester == requester_id)
                )
            ):
                if not existing_owner or not existing_requester:
                    self._db.execute(
                        "UPDATE channel_sessions "
                        "SET requester_id = ?, owner_id = ?, "
                        "updated_at = datetime('now') "
                        "WHERE sender_id = ? AND channel_type = ? "
                        "AND (owner_id IS NULL OR TRIM(owner_id) = '' "
                        "OR requester_id IS NULL OR TRIM(requester_id) = '')",
                        (
                            requester_id,
                            owner_id,
                            internal_sender_id,
                            channel_type,
                        ),
                    )
                    self._db.commit()
                return internal_sender_id

        ownerless = self._db.execute(
            "SELECT sender_id, owner_id, requester_id "
            "FROM channel_sessions "
            "WHERE sender_id = ? AND channel_type = ?",
            (sender_id, channel_type),
        ).fetchone()
        if ownerless is not None:
            existing_owner = str(ownerless["owner_id"] or "").strip()
            existing_requester = str(ownerless["requester_id"] or "").strip()
            if (
                not existing_owner
                and not existing_requester
                and self._sender_matches_requester(
                    sender_id,
                    channel_type,
                    requester_id,
                )
            ):
                collision = self._db.execute(
                    "SELECT sender_id FROM channel_sessions "
                    "WHERE sender_id = ? AND channel_type = ?",
                    (internal_sender_id, channel_type),
                ).fetchone()
                if collision is None:
                    self._db.execute(
                        "UPDATE channel_sessions "
                        "SET sender_id = ?, requester_id = ?, owner_id = ?, "
                        "updated_at = datetime('now') "
                        "WHERE sender_id = ? AND channel_type = ?",
                        (
                            internal_sender_id,
                            requester_id,
                            owner_id,
                            sender_id,
                            channel_type,
                        ),
                    )
                    self._db.commit()
                    return internal_sender_id

        if create_if_missing:
            collision = self._db.execute(
                "SELECT sender_id FROM channel_sessions "
                "WHERE sender_id = ? AND channel_type = ?",
                (internal_sender_id, channel_type),
            ).fetchone()
            if collision is None:
                self._db.execute(
                    "INSERT INTO channel_sessions "
                    "(sender_id, channel_type, requester_id, owner_id) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        internal_sender_id,
                        channel_type,
                        requester_id,
                        owner_id,
                    ),
                )
                self._db.commit()
        return internal_sender_id

    @_db_locked
    def clear_notification_preference(
        self,
        sender_id: str,
        channel_type: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
    ) -> None:
        """Clear the notification destination for a channel session."""
        sender_id = str(sender_id or "").strip()
        channel_type = str(channel_type or "").strip()
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        if not requester_id and sender_id.startswith(f"{channel_type}:owner:"):
            raise PermissionError(
                "Owner-qualified notification preferences require requester ownership"
            )
        internal_sender_id = sender_id
        if requester_id or owner_id:
            internal_sender_id = self._resolve_owned_sender(
                sender_id,
                channel_type,
                requester_id,
                create_if_missing=False,
                owner_id=owner_id,
            )
        self._db.execute(
            "UPDATE channel_sessions "
            "SET preferred_notification_channel = NULL, "
            "notification_recipient = NULL, "
            "updated_at = datetime('now') "
            "WHERE sender_id = ? AND channel_type = ?",
            (internal_sender_id, channel_type),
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
    def queue_notification(
        self,
        dedup_key: str,
        channel_type: str,
        recipient: str,
        message: str,
        *,
        requester_id: str | None = None,
        owner_id: str | None = None,
        process_id: str | None = None,
    ) -> bool:
        """Atomically enqueue one notification delivery for one recipient."""
        dedup_key = str(dedup_key or "").strip()
        channel_type = str(channel_type or "").strip()
        recipient = str(recipient or "").strip()
        message = str(message or "").strip()
        if channel_type.lower() == "telegram":
            recipient = _normalize_telegram_notification_recipient(recipient)
        if not dedup_key or not channel_type or not recipient or not message:
            return False
        try:
            from openjarvis.tools.request_context import (
                is_shared_personal_principal,
            )

            if requester_id and is_shared_personal_principal(str(requester_id)):
                return False
            if owner_id and is_shared_personal_principal(str(owner_id)):
                return False
        except Exception:
            if requester_id and str(requester_id).strip().startswith("rest:key:"):
                return False
            if owner_id and str(owner_id).strip().startswith("rest:key:"):
                return False
        if requester_id and str(requester_id).strip().startswith("rest:key:"):
            if channel_type.lower() == "telegram":
                return False
        if requester_id is None and owner_id is None and process_id is None:
            process_id = f"process:{os.getpid()}"
        requester_id = str(requester_id or "").strip() or None
        owner_id = str(owner_id or "").strip() or None
        process_id = str(process_id or "").strip() or None
        if not requester_id and not owner_id and not process_id:
            return False
        cursor = self._db.execute(
            "INSERT OR IGNORE INTO channel_notification_deliveries "
            "(dedup_key, channel_type, recipient, requester_id, owner_id, process_id, "
            " message, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')",
            (
                dedup_key,
                channel_type,
                recipient,
                requester_id,
                owner_id,
                process_id,
                message[:4096],
            ),
        )
        self._db.commit()
        return cursor.rowcount == 1

    @_db_locked
    def mark_notification_status(
        self,
        dedup_key: str,
        status: str,
        *,
        error: str = "",
        retry_delay_seconds: int = 30,
        requester_id: str = "",
        owner_id: str = "",
        process_id: str = "",
        recipient: str = "",
    ) -> bool:
        """Record a delivery result and bounded retry schedule."""
        dedup_key = str(dedup_key or "").strip()
        status = str(status or "").strip().lower()
        if status not in {"pending", "sent", "failed"} or not dedup_key:
            return False
        retry_delay_seconds = max(
            1,
            min(300, int(retry_delay_seconds)),
        )
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        process_id = str(process_id or "").strip()
        recipient = str(recipient or "").strip()
        if recipient:
            recipient = _normalize_telegram_notification_recipient(recipient)
        row = self._db.execute(
            "SELECT requester_id, owner_id, process_id, recipient "
            "FROM channel_notification_deliveries "
            "WHERE dedup_key = ?",
            (dedup_key,),
        ).fetchone()
        if row is None:
            return False
        row_requester = str(row["requester_id"] or "").strip()
        row_owner = str(row["owner_id"] or "").strip()
        row_process = str(row["process_id"] or "").strip()
        row_recipient = str(row["recipient"] or "").strip()
        if row_process and row_process != f"process:{os.getpid()}":
            return False
        if process_id and row_process and row_process != process_id:
            return False
        if recipient and row_recipient != recipient:
            return False
        if requester_id and row_requester and row_requester != requester_id:
            return False
        if owner_id and row_owner and row_owner != owner_id:
            return False
        sql = (
            "UPDATE channel_notification_deliveries "
            "SET status = ?, attempts = attempts + 1, last_error = ?, "
            "updated_at = datetime('now'), "
            "next_attempt_at = CASE "
            "WHEN ? = 'sent' THEN datetime('now') "
            "WHEN ? = 'pending' THEN datetime('now') "
            "ELSE datetime('now', ? || ' seconds') END "
            "WHERE dedup_key = ?"
        )
        params: List[Any] = [
            status,
            str(error or "")[:1000],
            status,
            status,
            f"+{retry_delay_seconds}",
            dedup_key,
        ]
        if requester_id or owner_id:
            sql += " AND (requester_id = ? OR owner_id = ?)"
            params.extend([requester_id or owner_id, owner_id or requester_id])
        if process_id:
            sql += " AND process_id = ?"
            params.append(process_id)
        if recipient:
            sql += " AND recipient = ?"
            params.append(_normalize_telegram_notification_recipient(recipient))
        cursor = self._db.execute(sql, tuple(params))
        self._db.commit()
        return cursor.rowcount == 1

    @_db_locked
    def get_pending_notifications(
        self,
        limit: int = 100,
        *,
        requester_id: str = "",
        owner_id: str = "",
        process_id: str = "",
        recipient: str = "",
    ) -> List[Dict[str, Any]]:
        """Get notifications due for a retry, excluding exhausted entries."""
        limit = max(1, min(500, int(limit)))
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        process_id = str(process_id or "").strip()
        recipient = str(recipient or "").strip()
        conditions = [
            "status != 'sent'",
            "attempts < ?",
            "next_attempt_at <= datetime('now')",
        ]
        params: List[Any] = [_MAX_NOTIFICATION_ATTEMPTS]
        if requester_id or owner_id:
            conditions.append("(requester_id = ? OR owner_id = ?)")
            params.extend([requester_id or owner_id, owner_id or requester_id])
        if process_id:
            conditions.append("process_id = ?")
            params.append(process_id)
        if recipient:
            recipient = _normalize_telegram_notification_recipient(recipient)
            conditions.append("recipient = ?")
            params.append(recipient)
        rows = self._db.execute(
            "SELECT dedup_key, channel_type, recipient, requester_id, "
            "owner_id, process_id, message, status, "
            "attempts, last_error, next_attempt_at "
            "FROM channel_notification_deliveries WHERE "
            + " AND ".join(conditions)
            + " ORDER BY next_attempt_at ASC, created_at ASC LIMIT ?",
            (*params, limit),
        ).fetchall()
        return [dict(row) for row in rows]

    @_db_locked
    def get_notification_status(
        self,
        dedup_key: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
        process_id: str = "",
        recipient: str = "",
    ) -> Optional[Dict[str, Any]]:
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        sql = (
            "SELECT dedup_key, channel_type, recipient, requester_id, "
            "owner_id, process_id, status, attempts, "
            "last_error, created_at, updated_at, next_attempt_at "
            "FROM channel_notification_deliveries "
            "WHERE dedup_key = ?"
        )
        params: List[Any] = [str(dedup_key or "").strip()]
        if requester_id or owner_id:
            sql += " AND (requester_id = ? OR owner_id = ?)"
            params.extend([requester_id or owner_id, owner_id or requester_id])
        if process_id:
            sql += " AND process_id = ?"
            params.append(process_id)
        if recipient:
            sql += " AND recipient = ?"
            params.append(_normalize_telegram_notification_recipient(recipient))
        row = self._db.execute(
            sql,
            tuple(params),
        ).fetchone()
        return dict(row) if row else None

    @_db_locked
    def discard_notification(
        self,
        dedup_key: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
        process_id: str = "",
        recipient: str = "",
    ) -> bool:
        """Discard a stale or owner-mismatched persisted notification."""
        dedup_key = str(dedup_key or "").strip()
        if not dedup_key:
            return False
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        process_id = str(process_id or "").strip()
        recipient = str(recipient or "").strip()
        sql = "DELETE FROM channel_notification_deliveries WHERE dedup_key = ?"
        params: List[Any] = [dedup_key]
        if requester_id or owner_id:
            sql += " AND (requester_id = ? OR owner_id = ?)"
            params.extend([requester_id or owner_id, owner_id or requester_id])
        if process_id:
            sql += " AND process_id = ?"
            params.append(process_id)
        if recipient:
            sql += " AND recipient = ?"
            params.append(_normalize_telegram_notification_recipient(recipient))
        cursor = self._db.execute(sql, tuple(params))
        self._db.commit()
        return cursor.rowcount == 1

    @_db_locked
    def prune_notification_deliveries(self, older_than_days: int = 30) -> int:
        """Remove old sent and exhausted failed delivery records."""
        older_than_days = max(1, int(older_than_days))
        cursor = self._db.execute(
            "DELETE FROM channel_notification_deliveries "
            "WHERE (status = 'sent' OR (status = 'failed' AND attempts >= ?) ) "
            "AND updated_at < datetime('now', ?)",
            (_MAX_NOTIFICATION_ATTEMPTS, f"-{older_than_days} days"),
        )
        self._db.commit()
        return cursor.rowcount

    @_db_locked
    def discard_stale_process_notifications(self) -> int:
        """Rebind pending/failed delivery rows to the current process lifetime."""
        current_process_id = f"process:{os.getpid()}"
        cursor = self._db.execute(
            "UPDATE channel_notification_deliveries "
            "SET process_id = ?, updated_at = datetime('now') "
            "WHERE status IN ('pending', 'failed') "
            "AND process_id IS NOT NULL AND process_id != ?",
            (current_process_id, current_process_id),
        )
        self._db.commit()
        return cursor.rowcount

    @_db_locked
    def get_or_create(
        self,
        sender_id: str,
        channel_type: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
    ) -> Dict[str, Any]:
        sender_id = str(sender_id or "").strip()
        channel_type = str(channel_type or "").strip()
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        if (
            sender_id.startswith(f"{channel_type}:owner:")
            and not requester_id
            and not owner_id
        ):
            raise PermissionError(
                "Owner-qualified channel sessions require trusted requester ownership"
            )
        if requester_id and not self._requester_may_own_session(requester_id):
            raise PermissionError(
                "Shared or synthetic principals cannot own personal channel sessions"
            )
        if owner_id and not self._requester_may_own_session(owner_id):
            raise PermissionError(
                "Shared or synthetic principals cannot own personal channel sessions"
            )

        internal_sender_id = (
            self._resolve_owned_sender(
                sender_id,
                channel_type,
                requester_id,
                create_if_missing=True,
                owner_id=owner_id,
            )
            if requester_id or owner_id
            else sender_id
        )
        row = self._db.execute(
            "SELECT * FROM channel_sessions WHERE sender_id = ? AND channel_type = ?",
            (internal_sender_id, channel_type),
        ).fetchone()
        if row is None and not requester_id and not owner_id:
            # Backward-compatible single-owner lookup for direct/test callers
            # that omit requester context.  If the same native sender now
            # belongs to multiple owners, fail closed and return no shared row.
            candidate_rows = self._db.execute(
                "SELECT * FROM channel_sessions "
                "WHERE channel_type = ? "
                "AND sender_id LIKE ? "
                "ORDER BY updated_at DESC",
                (
                    channel_type,
                    f"%:sender:{sender_id}",
                ),
            ).fetchall()
            if len(candidate_rows) == 1:
                row = candidate_rows[0]
                internal_sender_id = str(row["sender_id"] or "").strip()
            elif len(candidate_rows) > 1:
                return {
                    "sender_id": sender_id,
                    "channel_type": channel_type,
                    "conversation_history": [],
                    "preferred_notification_channel": None,
                    "notification_recipient": None,
                    "requester_id": None,
                    "owner_id": None,
                    "pending_response": None,
                }
        if row is None:
            self._db.execute(
                "INSERT INTO channel_sessions "
                "(sender_id, channel_type, requester_id, owner_id) "
                "VALUES (?, ?, ?, ?)",
                (
                    internal_sender_id,
                    channel_type,
                    requester_id or None,
                    owner_id or None,
                ),
            )
            self._db.commit()
            return {
                "sender_id": sender_id,
                "channel_type": channel_type,
                "conversation_history": [],
                "preferred_notification_channel": None,
                "notification_recipient": None,
                "requester_id": requester_id or None,
                "owner_id": owner_id or None,
                "pending_response": None,
            }
        requester_id = str(row["requester_id"] or "").strip()
        owner_id = (
            str(row["owner_id"] or "").strip() if "owner_id" in row.keys() else ""
        )
        return {
            "sender_id": sender_id,
            "channel_type": row["channel_type"],
            "conversation_history": json.loads(row["conversation_history"]),
            "preferred_notification_channel": row["preferred_notification_channel"],
            "notification_recipient": row["notification_recipient"],
            "requester_id": requester_id or None,
            "owner_id": owner_id or requester_id or None,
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
        requester_id: str = "",
        owner_id: str = "",
    ) -> None:
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        if requester_id and not self._requester_may_own_session(requester_id):
            return
        if owner_id and not self._requester_may_own_session(owner_id):
            return
        if not requester_id and not owner_id:
            qualified_rows = self._db.execute(
                "SELECT 1 FROM channel_sessions "
                "WHERE channel_type = ? "
                "AND sender_id LIKE ? LIMIT 1",
                (channel_type, f"%:sender:{sender_id}"),
            ).fetchone()
            if qualified_rows is not None:
                return
        internal_sender_id = (
            self._resolve_owned_sender(
                sender_id,
                channel_type,
                requester_id,
                create_if_missing=False,
                owner_id=owner_id,
            )
            if requester_id or owner_id
            else str(sender_id or "").strip()
        )
        self._db.execute("BEGIN IMMEDIATE")
        try:
            row = self._db.execute(
                "SELECT conversation_history FROM channel_sessions "
                "WHERE sender_id = ? AND channel_type = ?",
                (internal_sender_id, channel_type),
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
                (json.dumps(history), internal_sender_id, channel_type),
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
        requester_id: str = "",
        owner_id: str = "",
    ) -> None:
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        if requester_id and not self._requester_may_own_session(requester_id):
            return
        if owner_id and not self._requester_may_own_session(owner_id):
            return
        if not requester_id and not owner_id:
            qualified_rows = self._db.execute(
                "SELECT 1 FROM channel_sessions "
                "WHERE channel_type = ? "
                "AND sender_id LIKE ? LIMIT 1",
                (channel_type, f"%:sender:{sender_id}"),
            ).fetchone()
            if qualified_rows is not None:
                return
        internal_sender_id = (
            self._resolve_owned_sender(
                sender_id,
                channel_type,
                requester_id,
                create_if_missing=True,
                owner_id=owner_id,
            )
            if requester_id or owner_id
            else str(sender_id or "").strip()
        )
        self._db.execute(
            "UPDATE channel_sessions "
            "SET preferred_notification_channel = ?, "
            "notification_recipient = ?, "
            "requester_id = ?, owner_id = ?, "
            "updated_at = datetime('now') "
            "WHERE sender_id = ? AND channel_type = ?",
            (
                preferred,
                recipient or None,
                requester_id or None,
                owner_id or None,
                internal_sender_id,
                channel_type,
            ),
        )
        self._db.commit()

    @_db_locked
    def set_pending_response(
        self,
        sender_id: str,
        channel_type: str,
        response: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
    ) -> None:
        sender_id = str(sender_id or "").strip()
        channel_type = str(channel_type or "").strip()
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        internal_sender_id = sender_id
        if not requester_id and not owner_id:
            qualified_rows = self._db.execute(
                "SELECT 1 FROM channel_sessions "
                "WHERE channel_type = ? "
                "AND sender_id LIKE ? LIMIT 1",
                (channel_type, f"%:sender:{sender_id}"),
            ).fetchone()
            if qualified_rows is not None:
                return
        if requester_id or owner_id:
            if requester_id and not self._requester_may_own_session(requester_id):
                return
            if owner_id and not self._requester_may_own_session(owner_id):
                return
            internal_sender_id = self._resolve_owned_sender(
                sender_id,
                channel_type,
                requester_id,
                create_if_missing=True,
                owner_id=owner_id,
            )
        self._db.execute(
            "UPDATE channel_sessions "
            "SET pending_response = ?, "
            "updated_at = datetime('now') "
            "WHERE sender_id = ? AND channel_type = ?",
            (response, internal_sender_id, channel_type),
        )
        self._db.commit()

    @_db_locked
    def clear_pending_response(
        self,
        sender_id: str,
        channel_type: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
    ) -> None:
        self.set_pending_response(
            sender_id,
            channel_type,
            None,
            requester_id=requester_id,
            owner_id=owner_id,
        )

    @_db_locked
    def get_pending_response(
        self,
        sender_id: str,
        channel_type: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
    ) -> Optional[str]:
        """Read pending text only from the matching owner-qualified session."""
        session = self.get_or_create(
            sender_id,
            channel_type,
            requester_id=requester_id,
            owner_id=owner_id,
        )
        pending = session.get("pending_response")
        return str(pending or "") if pending else None

    @_db_locked
    def get_notification_preference(
        self,
        sender_id: str,
        channel_type: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
    ) -> Dict[str, Any]:
        """Read notification preference only from the matching owner session."""
        session = self.get_or_create(
            sender_id,
            channel_type,
            requester_id=requester_id,
            owner_id=owner_id,
        )
        return {
            "preferred_notification_channel": session.get(
                "preferred_notification_channel"
            ),
            "notification_recipient": session.get("notification_recipient"),
            "requester_id": session.get("requester_id"),
            "owner_id": session.get("owner_id"),
        }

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
    def get_last_active_channel(
        self,
        sender_id: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
    ) -> Optional[str]:
        sender_id = str(sender_id or "").strip()
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        if requester_id or owner_id:
            if requester_id and not self._requester_may_own_session(requester_id):
                return None
            if owner_id and not self._requester_may_own_session(owner_id):
                return None
            row = self._db.execute(
                "SELECT channel_type FROM channel_sessions "
                "WHERE (sender_id = ? OR sender_id LIKE ?) "
                "AND (owner_id = ? OR requester_id = ?) "
                "ORDER BY updated_at DESC LIMIT 1",
                (
                    sender_id,
                    f"%:sender:{sender_id}",
                    owner_id or requester_id,
                    requester_id or owner_id,
                ),
            ).fetchone()
        else:
            row = self._db.execute(
                "SELECT channel_type FROM channel_sessions "
                "WHERE sender_id = ? "
                "ORDER BY updated_at DESC LIMIT 1",
                (sender_id,),
            ).fetchone()
        return row["channel_type"] if row else None

    @_db_locked
    def get_notification_targets(
        self,
        *,
        requester_id: str = "",
        owner_id: str = "",
    ) -> List[Dict[str, str]]:
        """Return all senders with a notification channel."""
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        sql = (
            "SELECT sender_id, channel_type, "
            "preferred_notification_channel, notification_recipient, "
            "requester_id, owner_id "
            "FROM channel_sessions "
            "WHERE preferred_notification_channel IS NOT NULL"
        )
        params: List[Any] = []
        if requester_id or owner_id:
            sql += " AND (owner_id = ? OR requester_id = ?)"
            params.extend([owner_id or requester_id, requester_id or owner_id])
        rows = self._db.execute(sql, tuple(params)).fetchall()
        targets = []
        for row in rows:
            target = dict(row)
            requester_id = str(target.get("requester_id") or "").strip()
            owner_id = str(target.get("owner_id") or "").strip()
            try:
                from openjarvis.tools.request_context import (
                    is_shared_personal_principal,
                )

                if (requester_id and is_shared_personal_principal(requester_id)) or (
                    owner_id and is_shared_personal_principal(owner_id)
                ):
                    continue
            except Exception:
                if requester_id.startswith("rest:key:") or (
                    owner_id and owner_id.startswith("rest:key:")
                ):
                    continue
            target["requester_id"] = requester_id
            target["owner_id"] = owner_id or requester_id or None
            targets.append(target)
        return targets

    @_db_locked
    def list_channel_sessions(
        self,
        channel_type: str,
        *,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """List recent conversation history for one channel."""
        channel_type = str(channel_type or "").strip()
        if not channel_type:
            return []
        limit = max(1, min(int(limit), 200))
        rows = self._db.execute(
            "SELECT sender_id, channel_type, conversation_history, "
            "preferred_notification_channel, notification_recipient, "
            "requester_id, owner_id, pending_response, created_at, updated_at "
            "FROM channel_sessions "
            "WHERE channel_type = ? "
            "ORDER BY updated_at DESC LIMIT ?",
            (channel_type, limit),
        ).fetchall()
        sessions: List[Dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            try:
                item["conversation_history"] = json.loads(
                    item.get("conversation_history") or "[]"
                )
            except (json.JSONDecodeError, TypeError):
                item["conversation_history"] = []
            sessions.append(item)
        return sessions

    @_db_locked
    def close(self) -> None:
        self._db.close()
