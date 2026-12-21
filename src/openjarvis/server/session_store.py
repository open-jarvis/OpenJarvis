"""SQLite-backed session store for channel conversations."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from functools import wraps
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from openjarvis.core.paths import get_config_dir

logger = logging.getLogger(__name__)

_MAX_HISTORY_TURNS = 20
_MAX_NOTIFICATION_ATTEMPTS = 3
_CHANNEL_REQUEST_RETENTION_DAYS = 7

# -- delivery ledger -----------------------------------------------------------
# A durable, per-correlation-id record of what happened to one inbound channel
# update: received -> processing -> reply_generated -> send_attempted ->
# delivered | delivery_failed | delivery_unknown, plus ``interrupted`` (the
# process died before a reply existed) and ``ignored`` (authorised update that
# legitimately produced no reply).
#
# Delivery semantics (this is what the states MEAN; nothing is exactly-once):
#
# * ``delivered``        -- the Telegram Bot API answered HTTP 2xx with ``ok:
#                           true`` for EVERY chunk of the reply, returning
#                           message ids.  The ONLY evidence that sets this state
#                           is an API acknowledgement.
# * ``delivery_failed``  -- definitely NOT accepted: no token/recipient, a 4xx
#                           other than flood control, 429 after the bounded
#                           retries, or a connection error before any request
#                           bytes left.  Retried only inside the adapter's
#                           bounded retry budget; once final, nothing retries it
#                           later (the reply stays in the session history).
# * ``delivery_unknown`` -- ambiguous: read/write timeout or any error after the
#                           request may have reached Telegram, a 5xx at any point
#                           of a chunk, a 2xx without ``ok: true``, a crash while
#                           sending, or a multi-chunk reply of which only some
#                           chunks were accepted.  NEVER resent automatically (a
#                           blind resend could double-post).
#
# Net effect: at-least-once for definitely-not-accepted failures within the
# bounded retries, at-most-once (no automatic resend) for unknown outcomes.
DELIVERY_STATES: tuple[str, ...] = (
    "received",
    "processing",
    "reply_generated",
    "send_attempted",
    "delivered",
    "delivery_failed",
    "delivery_unknown",
    "interrupted",
    "ignored",
)
DELIVERY_NON_TERMINAL_STATES: tuple[str, ...] = (
    "received",
    "processing",
    "reply_generated",
    "send_attempted",
)
DELIVERY_TERMINAL_STATES = frozenset(DELIVERY_STATES) - frozenset(
    DELIVERY_NON_TERMINAL_STATES
)
# Explicit transition table.  A state absent from the keys is terminal and can
# never change again (terminal states never regress).
_DELIVERY_TRANSITIONS: Dict[str, frozenset[str]] = {
    "received": frozenset({"processing", "ignored", "interrupted", "delivery_failed"}),
    "processing": frozenset(
        {"reply_generated", "ignored", "interrupted", "delivery_failed"}
    ),
    "reply_generated": frozenset({"send_attempted", "interrupted", "delivery_failed"}),
    "send_attempted": frozenset({"delivered", "delivery_failed", "delivery_unknown"}),
}
# Column name -> DDL fragment.  One source of truth for CREATE TABLE and for the
# ADD COLUMN migration of a ledger table created by an older build.  Routing
# columns (chat_id, requester_id, owner_id, session_key, reply_to_message_id)
# exist only so crash recovery can reach the right chat; they are never
# returned by the public accessors and never logged.
_LEDGER_COLUMNS: tuple[tuple[str, str], ...] = (
    ("update_id", "TEXT NOT NULL DEFAULT ''"),
    ("chat_id", "TEXT NOT NULL DEFAULT ''"),
    ("chat_ref", "TEXT NOT NULL DEFAULT ''"),
    ("requester_id", "TEXT NOT NULL DEFAULT ''"),
    ("requester_ref", "TEXT NOT NULL DEFAULT ''"),
    ("owner_id", "TEXT NOT NULL DEFAULT ''"),
    ("session_key", "TEXT NOT NULL DEFAULT ''"),
    ("reply_to_message_id", "TEXT NOT NULL DEFAULT ''"),
    ("boot_id", "TEXT NOT NULL DEFAULT ''"),
    ("attempts", "INTEGER NOT NULL DEFAULT 0"),
    ("accepted_chunks", "INTEGER NOT NULL DEFAULT 0"),
    ("total_chunks", "INTEGER NOT NULL DEFAULT 0"),
    ("message_ids", "TEXT NOT NULL DEFAULT '[]'"),
    ("error_class", "TEXT NOT NULL DEFAULT ''"),
    ("http_status", "INTEGER"),
    ("retry_after", "REAL"),
    ("reason", "TEXT NOT NULL DEFAULT ''"),
    ("recovery_action", "TEXT NOT NULL DEFAULT ''"),
    ("created_at", "REAL NOT NULL DEFAULT 0"),
    ("updated_at", "REAL NOT NULL DEFAULT 0"),
)
# Columns a public accessor may return (everything else is routing/internal).
_LEDGER_PUBLIC_COLUMNS: tuple[str, ...] = (
    "channel_type",
    "correlation_id",
    "update_id",
    "state",
    "chat_ref",
    "requester_ref",
    "attempts",
    "accepted_chunks",
    "total_chunks",
    "message_ids",
    "error_class",
    "http_status",
    "retry_after",
    "reason",
    "recovery_action",
    "created_at",
    "updated_at",
)
_LEDGER_RETENTION_DAYS = 30
# Same window as the duplicate-update receipts (``claim_update``): after this
# long an update id is treated as new again, so its old terminal row is replaced.
_LEDGER_ID_REUSE_DAYS = 7
_BOT_TOKEN_SHAPE_RE = re.compile(r"\d{5,}:[A-Za-z0-9_-]{20,}")
_BOT_URL_SHAPE_RE = re.compile(r"(/(?:file/)?bot)[^/\s\"'?#]+")


def _ledger_label(value: Any, limit: int = 64) -> str:
    """Reduce ``value`` to a short, secret-free label (class names, slugs).

    The ledger only ever stores identifiers such as exception class names; this
    is the last line of defence so that a token or URL can never reach the
    table even if a caller passes free text by mistake.
    """
    text = str(value or "")
    try:
        from openjarvis.channels.telegram import redact_telegram_secrets

        text = redact_telegram_secrets(text)
    except Exception:  # pragma: no cover - adapter import is best effort
        pass
    text = _BOT_URL_SHAPE_RE.sub(r"\1[REDACTED]", text)
    text = _BOT_TOKEN_SHAPE_RE.sub("[REDACTED]", text)
    text = re.sub(r"[^A-Za-z0-9_.:\[\]-]", "_", text)
    return text[:limit]


def _ledger_ref(value: str) -> str:
    """Stable pseudonymous handle for an identity (12 hex chars of a hash).

    Not a secret: a Telegram user id has few enough digits to brute-force, so
    the handle only keeps raw ids out of casual output; it is not encryption.
    """
    value = str(value or "").strip()
    if not value:
        return ""
    return "h:" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def _ledger_chat_ref(chat_id: str) -> str:
    """Last four characters only, in the same ``*NNNN`` form as the logs."""
    chat_id = str(chat_id or "").strip()
    return f"*{chat_id[-4:]}" if chat_id else ""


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
        self._db_path = str(db_path)
        # Ensure the parent directory exists (skip for :memory:)
        if db_path != ":memory:":
            from openjarvis.security.file_utils import secure_create

            secure_create(Path(db_path))
        self._db_lock = threading.RLock()
        # Identifies THIS process lifetime.  Ledger rows remember the boot that
        # wrote them so crash recovery can tell "abandoned by a dead process"
        # from "still being handled by this one".
        self._boot_id = uuid.uuid4().hex
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._create_tables()

    @property
    def boot_id(self) -> str:
        """Opaque id of this store instance (one per process lifetime)."""
        return self._boot_id

    @property
    def db_path(self) -> str:
        """SQLite path for same-process resource restart."""
        return str(self._db_path)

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
            CREATE TABLE IF NOT EXISTS channel_request_jobs (
                correlation_id TEXT PRIMARY KEY,
                channel_type TEXT NOT NULL,
                chat_id TEXT NOT NULL DEFAULT '',
                sender_id TEXT NOT NULL DEFAULT '',
                requester_id TEXT NOT NULL DEFAULT '',
                owner_id TEXT NOT NULL DEFAULT '',
                session_key TEXT NOT NULL DEFAULT '',
                update_id TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL
                    CHECK(state IN (
                        'queued', 'progress', 'completed',
                        'timed_out', 'cancelled', 'interrupted'
                    )),
                progress_sent INTEGER NOT NULL DEFAULT 0,
                absolute_deadline REAL NOT NULL,
                boot_id TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_channel_request_jobs_state
                ON channel_request_jobs(state, updated_at);
            CREATE INDEX IF NOT EXISTS idx_channel_request_jobs_deadline
                ON channel_request_jobs(absolute_deadline);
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
        if "send_attempted" not in delivery_columns:
            self._db.execute(
                "ALTER TABLE channel_notification_deliveries "
                "ADD COLUMN send_attempted INTEGER NOT NULL DEFAULT 0"
            )
        self._db.commit()
        self._create_delivery_ledger()
        # An interrupted send attempt may have reached Telegram.  It is
        # terminally fenced: restart must never blind-replay it.
        self._db.execute(
            "UPDATE channel_notification_deliveries "
            "SET status = 'failed', attempts = ?, last_error = "
            "'send_attempt_interrupted', "
            "next_attempt_at = '9999-12-31 23:59:59', "
            "updated_at = datetime('now') "
            "WHERE send_attempted = 1",
            (_MAX_NOTIFICATION_ATTEMPTS,),
        )
        self._db.commit()
        # Pending/failed work is durable across server lifetimes. Rebind it
        # only when the prior process is no longer alive; a live second process
        # must never steal the row from the first owner.
        current_process_id = f"process:{os.getpid()}"
        rows = self._db.execute(
            "SELECT dedup_key, process_id "
            "FROM channel_notification_deliveries "
            "WHERE status IN ('pending', 'failed') "
            "AND send_attempted = 0 "
            "AND process_id IS NOT NULL"
        ).fetchall()
        for row in rows:
            old_process_id = str(row["process_id"] or "").strip()
            if old_process_id == current_process_id:
                continue
            old_pid = ""
            if old_process_id.startswith("process:"):
                old_pid = old_process_id[len("process:") :].strip()
            process_alive = False
            if old_pid.isdigit():
                try:
                    os.kill(int(old_pid), 0)
                    process_alive = True
                except PermissionError:
                    process_alive = True
                except (ProcessLookupError, OSError):
                    process_alive = False
            if process_alive:
                continue
            self._db.execute(
                "UPDATE channel_notification_deliveries "
                "SET process_id = ?, updated_at = datetime('now') "
                "WHERE dedup_key = ?",
                (current_process_id, str(row["dedup_key"] or "").strip()),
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

        # Jobs left queued/progressing by a previous process lifetime are
        # never replayed.  They become interrupted and must be answered only
        # by the existing crash-recovery/resend safeguards.
        stamp = time.time()
        self._db.execute(
            "UPDATE channel_request_jobs "
            "SET state = 'interrupted', reason = 'process_restart', "
            "updated_at = ? "
            "WHERE state IN ('queued', 'progress') AND boot_id != ?",
            (stamp, self._boot_id),
        )
        self._db.commit()

    @_db_locked
    def _create_delivery_ledger(self) -> None:
        """Create (or upgrade) the delivery ledger without touching other tables.

        Purely additive and idempotent, so an existing live database keeps
        working: ``CREATE TABLE IF NOT EXISTS`` for a fresh table, then
        ``ADD COLUMN`` for any column a table written by an older build lacks.
        """
        states = ", ".join(f"'{state}'" for state in DELIVERY_STATES)
        columns = ", ".join(f"{name} {ddl}" for name, ddl in _LEDGER_COLUMNS)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS channel_delivery_ledger ("
            "channel_type TEXT NOT NULL, "
            "correlation_id TEXT NOT NULL, "
            f"state TEXT NOT NULL CHECK(state IN ({states})), "
            f"{columns}, "
            "PRIMARY KEY (channel_type, correlation_id))"
        )
        existing = {
            row[1]
            for row in self._db.execute(
                "PRAGMA table_info(channel_delivery_ledger)"
            ).fetchall()
        }
        for name, ddl in _LEDGER_COLUMNS:
            if name not in existing:
                self._db.execute(
                    f"ALTER TABLE channel_delivery_ledger ADD COLUMN {name} {ddl}"
                )
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_delivery_ledger_state "
            "ON channel_delivery_ledger (state, updated_at)"
        )
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_delivery_ledger_update "
            "ON channel_delivery_ledger (channel_type, update_id)"
        )
        self._db.commit()

    @_db_locked
    def mark_delivery_progress(
        self,
        channel_type: str,
        correlation_id: str,
        *,
        progress_text: str = "",
        now: Optional[float] = None,
    ) -> bool:
        """Record progress without moving the delivery state or storing text."""
        stamp = time.time() if now is None else float(now)
        cursor = self._db.execute(
            "UPDATE channel_delivery_ledger "
            "SET recovery_action = 'progress_queued', updated_at = ? "
            "WHERE channel_type = ? AND correlation_id = ? "
            "AND state = 'processing'",
            (stamp, str(channel_type or "").strip(), str(correlation_id or "").strip()),
        )
        self._db.commit()
        return cursor.rowcount == 1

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
    def begin_channel_request(
        self,
        correlation_id: str,
        *,
        channel_type: str,
        chat_id: str,
        sender_id: str = "",
        requester_id: str = "",
        owner_id: str = "",
        session_key: str = "",
        update_id: str = "",
        absolute_deadline: float,
        now: Optional[float] = None,
    ) -> bool:
        """Persist one bounded channel request job (idempotent)."""
        correlation_id = str(correlation_id or "").strip()
        channel_type = str(channel_type or "").strip()
        chat_id = str(chat_id or "").strip()
        absolute_deadline = float(absolute_deadline)
        if (
            not correlation_id
            or not channel_type
            or not chat_id
            or absolute_deadline <= 0
        ):
            return False
        stamp = time.time() if now is None else float(now)
        terminal_states = ("completed", "timed_out", "cancelled", "interrupted")
        self.prune_channel_requests(
            older_than_days=_CHANNEL_REQUEST_RETENTION_DAYS,
            now=stamp,
        )
        existing = self._db.execute(
            "SELECT state FROM channel_request_jobs WHERE correlation_id = ?",
            (correlation_id,),
        ).fetchone()
        if existing is not None and str(existing["state"] or "") in terminal_states:
            self._db.execute(
                "DELETE FROM channel_request_jobs WHERE correlation_id = ?",
                (correlation_id,),
            )
        cursor = self._db.execute(
            "INSERT OR IGNORE INTO channel_request_jobs "
            "(correlation_id, channel_type, chat_id, sender_id, requester_id, "
            " owner_id, session_key, update_id, state, progress_sent, "
            " absolute_deadline, boot_id, reason, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', 0, ?, ?, '', ?, ?)",
            (
                correlation_id,
                channel_type,
                chat_id,
                str(sender_id or "").strip(),
                str(requester_id or "").strip(),
                str(owner_id or "").strip() or str(requester_id or "").strip(),
                str(session_key or "").strip(),
                str(update_id or "").strip(),
                absolute_deadline,
                self._boot_id,
                stamp,
                stamp,
            ),
        )
        self._db.commit()
        return cursor.rowcount == 1

    @_db_locked
    def advance_channel_request(
        self,
        correlation_id: str,
        new_state: str,
        *,
        expected_from: Optional[str] = None,
        progress_sent: Optional[bool] = None,
        reason: str = "",
        now: Optional[float] = None,
    ) -> bool:
        """Apply a bounded channel-job state transition with CAS semantics."""
        correlation_id = str(correlation_id or "").strip()
        new_state = str(new_state or "").strip()
        allowed = {
            "queued": frozenset({"progress", "completed", "timed_out", "cancelled", "interrupted"}),
            "progress": frozenset({"completed", "timed_out", "cancelled", "interrupted"}),
        }
        terminal = {"completed", "timed_out", "cancelled", "interrupted"}
        if not correlation_id or new_state not in {
            "queued", "progress", "completed", "timed_out", "cancelled", "interrupted"
        }:
            return False
        row = self._db.execute(
            "SELECT state FROM channel_request_jobs WHERE correlation_id = ?",
            (correlation_id,),
        ).fetchone()
        if row is None:
            return False
        current = str(row["state"] or "")
        if current in terminal:
            return False
        if expected_from is not None and current != expected_from:
            return False
        if new_state not in allowed.get(current, frozenset()):
            return False
        stamp = time.time() if now is None else float(now)
        assignments = ["state = ?", "updated_at = ?", "reason = ?"]
        params: List[Any] = [
            new_state,
            stamp,
            str(reason or "").strip(),
        ]
        if progress_sent is not None:
            assignments.append("progress_sent = ?")
            params.append(1 if progress_sent else 0)
        cursor = self._db.execute(
            "UPDATE channel_request_jobs SET "
            + ", ".join(assignments)
            + " WHERE correlation_id = ? AND state = ?",
            (*params, correlation_id, current),
        )
        self._db.commit()
        return cursor.rowcount == 1

    @_db_locked
    def get_channel_request(self, correlation_id: str) -> Optional[Dict[str, Any]]:
        correlation_id = str(correlation_id or "").strip()
        if not correlation_id:
            return None
        row = self._db.execute(
            "SELECT * FROM channel_request_jobs WHERE correlation_id = ?",
            (correlation_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    @_db_locked
    def prune_channel_requests(
        self,
        *,
        older_than_days: int = _CHANNEL_REQUEST_RETENTION_DAYS,
        now: Optional[float] = None,
    ) -> int:
        """Delete only old terminal channel jobs; active jobs are preserved."""
        cutoff_days = max(1, min(365, int(older_than_days)))
        stamp = time.time() if now is None else float(now)
        terminal_states = ("completed", "timed_out", "cancelled", "interrupted")
        placeholders = ",".join("?" for _ in terminal_states)
        cursor = self._db.execute(
            f"DELETE FROM channel_request_jobs "
            f"WHERE state IN ({placeholders}) AND updated_at < ?",
            (*terminal_states, stamp - cutoff_days * 86400),
        )
        self._db.commit()
        return cursor.rowcount

    @_db_locked
    def get_active_channel_request(
        self,
        *,
        chat_id: str,
        requester_id: str = "",
        owner_id: str = "",
    ) -> Optional[Dict[str, Any]]:
        chat_id = str(chat_id or "").strip()
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        if not chat_id:
            return None
        params: List[Any] = [chat_id]
        sql = (
            "SELECT * FROM channel_request_jobs "
            "WHERE chat_id = ? AND state IN ('queued', 'progress')"
        )
        if requester_id:
            sql += " AND requester_id = ?"
            params.append(requester_id)
        if owner_id:
            sql += " AND owner_id = ?"
            params.append(owner_id)
        sql += " ORDER BY created_at DESC LIMIT 1"
        row = self._db.execute(sql, tuple(params)).fetchone()
        return dict(row) if row is not None else None

    @_db_locked
    def mark_channel_requests_interrupted(
        self,
        *,
        boot_id: str = "",
        reason: str = "process_restart",
        now: Optional[float] = None,
    ) -> int:
        """Mark active jobs abandoned by a specific process lifetime."""
        stamp = time.time() if now is None else float(now)
        params: List[Any] = [str(reason or "process_restart").strip(), stamp]
        sql = (
            "UPDATE channel_request_jobs SET state = 'interrupted', "
            "reason = ?, updated_at = ? "
            "WHERE state IN ('queued', 'progress')"
        )
        if boot_id:
            sql += " AND boot_id = ?"
            params.append(str(boot_id).strip())
        cursor = self._db.execute(sql, tuple(params))
        self._db.commit()
        return cursor.rowcount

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
            "send_attempted = 0, "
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
    def mark_notification_send_attempt(
        self,
        dedup_key: str,
    ) -> bool:
        """Persist the first-adapter-request seam for restart fencing."""
        dedup_key = str(dedup_key or "").strip()
        if not dedup_key:
            return False
        cursor = self._db.execute(
            "UPDATE channel_notification_deliveries "
            "SET send_attempted = 1, "
            "updated_at = datetime('now') "
            "WHERE dedup_key = ? "
            "AND status IN ('pending', 'failed') "
            "AND send_attempted = 0",
            (dedup_key,),
        )
        self._db.commit()
        return cursor.rowcount == 1

    @_db_locked
    def mark_stale_notification_failed(
        self,
        dedup_key: str,
        *,
        error: str = "",
        retry_delay_seconds: int = 30,
    ) -> bool:
        """Retain a stale-process notification while preventing its send."""
        dedup_key = str(dedup_key or "").strip()
        if not dedup_key:
            return False
        delay = max(1, min(300, int(retry_delay_seconds)))
        cursor = self._db.execute(
            "UPDATE channel_notification_deliveries "
            "SET status = 'failed', attempts = attempts + 1, "
            "last_error = ?, next_attempt_at = datetime('now', ?), "
            "updated_at = datetime('now') "
            "WHERE dedup_key = ? AND status IN ('pending', 'failed')",
            (
                str(error or "").strip()[:512],
                f"+{delay} seconds",
                dedup_key,
            ),
        )
        self._db.commit()
        return cursor.rowcount == 1

    @_db_locked
    def claim_notification(
        self,
        dedup_key: str,
        process_id: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
        recipient: str = "",
    ) -> bool:
        """Atomically claim a pending notification for one process lifetime."""
        dedup_key = str(dedup_key or "").strip()
        process_id = str(process_id or "").strip()
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        recipient = str(recipient or "").strip()
        if not dedup_key or not process_id:
            return False
        row = self._db.execute(
            "SELECT status, process_id, requester_id, owner_id, recipient "
            "FROM channel_notification_deliveries WHERE dedup_key = ?",
            (dedup_key,),
        ).fetchone()
        if row is None:
            return False
        row_status = str(row["status"] or "").strip()
        row_process = str(row["process_id"] or "").strip()
        row_requester = str(row["requester_id"] or "").strip()
        row_owner = str(row["owner_id"] or "").strip()
        row_recipient = str(row["recipient"] or "").strip()
        if row_status not in {"pending", "failed"}:
            return False
        if row_process and row_process != process_id:
            return False
        if recipient and row_recipient != recipient:
            return False
        if requester_id and row_requester and row_requester != requester_id:
            return False
        if owner_id and row_owner and row_owner != owner_id:
            return False
        cursor = self._db.execute(
            "UPDATE channel_notification_deliveries "
            "SET process_id = ?, updated_at = datetime('now') "
            "WHERE dedup_key = ? AND status IN ('pending', 'failed') "
            "AND (process_id IS NULL OR process_id = '' OR process_id = ?)",
            (process_id, dedup_key, process_id),
        )
        self._db.commit()
        return cursor.rowcount == 1

    @_db_locked
    def mark_notification_unknown(self, dedup_key: str, *, error: str = "") -> bool:
        """Retire a notification whose delivery outcome is ambiguous.

        The channel may already have delivered it, so a retry could post it
        twice.  The table only allows pending/sent/failed, so the row stays
        ``failed`` with its attempts exhausted: no drain will pick it up again,
        and ``last_error`` records why.
        """
        dedup_key = str(dedup_key or "").strip()
        if not dedup_key:
            return False
        cursor = self._db.execute(
            "UPDATE channel_notification_deliveries "
            "SET status = 'failed', attempts = ?, last_error = ?, "
            "send_attempted = 0, "
            "updated_at = datetime('now') "
            "WHERE dedup_key = ? AND status != 'sent'",
            (_MAX_NOTIFICATION_ATTEMPTS, str(error or "")[:1000], dedup_key),
        )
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
        """Get notifications due for a retry, excluding exhausted entries.

        Rows retired by :meth:`mark_notification_unknown` have their attempts
        exhausted, so an ambiguous delivery is never retried.
        """
        limit = max(1, min(500, int(limit)))
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        process_id = str(process_id or "").strip()
        recipient = str(recipient or "").strip()
        conditions = [
            "status != 'sent'",
            "attempts < ?",
            "send_attempted = 0",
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
            "send_attempted, "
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

    # ------------------------------------------------------------------
    # Delivery ledger (per-correlation-id delivery state, crash recovery)
    # ------------------------------------------------------------------

    @staticmethod
    def _ledger_internal(row: sqlite3.Row) -> Dict[str, Any]:
        """Full row INCLUDING routing identifiers.  Internal use only."""
        item = dict(row)
        try:
            ids = json.loads(item.get("message_ids") or "[]")
        except (TypeError, ValueError):
            ids = []
        item["message_ids"] = [
            value
            for value in ids
            if isinstance(value, int) and not isinstance(value, bool)
        ]
        return item

    @classmethod
    def _ledger_public(cls, row: sqlite3.Row) -> Dict[str, Any]:
        """Sanitised view: no chat/requester/owner ids, no session keys."""
        internal = cls._ledger_internal(row)
        return {name: internal.get(name) for name in _LEDGER_PUBLIC_COLUMNS}

    @_db_locked
    def begin_delivery(
        self,
        channel_type: str,
        correlation_id: str,
        *,
        update_id: str = "",
        chat_id: str = "",
        requester_id: str = "",
        owner_id: str = "",
        session_key: str = "",
        reply_to_message_id: str = "",
        now: Optional[float] = None,
    ) -> bool:
        """Create the ledger row in state ``received`` (idempotent).

        Returns ``True`` only for the call that created the row, so a duplicate
        inbound update can never produce a second row.  The full ``chat_id``,
        ``requester_id`` and ``owner_id`` are kept solely so crash recovery can
        reach the right chat through the notification queue's ownership checks;
        the public accessors expose only ``chat_ref`` (last four characters)
        and ``requester_ref`` (hash prefix).

        Housekeeping rides along (like ``claim_update``): terminal rows past
        the retention window are pruned, and a terminal row for the same id
        older than the duplicate-receipt window is replaced -- Telegram may
        reuse an update id after a long quiet period, and that is a new update.
        """
        channel_type = str(channel_type or "").strip()
        correlation_id = str(correlation_id or "").strip()
        if not channel_type or not correlation_id:
            return False
        chat_id = str(chat_id or "").strip()
        requester_id = str(requester_id or "").strip()
        stamp = time.time() if now is None else float(now)
        terminal = ",".join("?" for _ in DELIVERY_TERMINAL_STATES)
        terminal_states = sorted(DELIVERY_TERMINAL_STATES)
        self._db.execute(
            f"DELETE FROM channel_delivery_ledger WHERE state IN ({terminal}) "
            "AND updated_at < ?",
            (*terminal_states, stamp - _LEDGER_RETENTION_DAYS * 86400.0),
        )
        self._db.execute(
            "DELETE FROM channel_delivery_ledger "
            f"WHERE channel_type = ? AND correlation_id = ? AND state IN ({terminal}) "
            "AND updated_at < ?",
            (
                channel_type,
                correlation_id,
                *terminal_states,
                stamp - _LEDGER_ID_REUSE_DAYS * 86400.0,
            ),
        )
        cursor = self._db.execute(
            "INSERT OR IGNORE INTO channel_delivery_ledger "
            "(channel_type, correlation_id, state, update_id, chat_id, chat_ref, "
            " requester_id, requester_ref, owner_id, session_key, "
            " reply_to_message_id, boot_id, created_at, updated_at) "
            "VALUES (?, ?, 'received', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                channel_type,
                correlation_id,
                _ledger_label(update_id),
                chat_id,
                _ledger_chat_ref(chat_id),
                requester_id,
                _ledger_ref(requester_id),
                str(owner_id or "").strip(),
                str(session_key or "").strip(),
                _ledger_label(reply_to_message_id),
                self._boot_id,
                stamp,
                stamp,
            ),
        )
        self._db.commit()
        return cursor.rowcount == 1

    @_db_locked
    def advance_delivery(
        self,
        channel_type: str,
        correlation_id: str,
        new_state: str,
        *,
        expected_from: Optional[str] = None,
        attempts: Optional[int] = None,
        accepted_chunks: Optional[int] = None,
        total_chunks: Optional[int] = None,
        message_ids: Optional[Iterable[int]] = None,
        error_class: Optional[str] = None,
        http_status: Optional[int] = None,
        retry_after: Optional[float] = None,
        reason: Optional[str] = None,
        recovery_action: Optional[str] = None,
        now: Optional[float] = None,
    ) -> bool:
        """Apply one validated state transition; never regress a terminal state.

        Returns ``True`` when the transition was applied.  An unknown row, an
        illegal transition (including any move out of a terminal state or a
        repeat of the current state) and a failed ``expected_from`` guard all
        return ``False`` and change nothing.  The update is a compare-and-swap
        on the previously read state, so two writers cannot both win.
        ``error_class``/``reason``/``recovery_action`` are reduced to short
        secret-free labels; message bodies and URLs cannot be stored.
        """
        new_state = str(new_state or "").strip()
        if new_state not in DELIVERY_STATES:
            raise ValueError(f"unknown delivery state: {new_state!r}")
        channel_type = str(channel_type or "").strip()
        correlation_id = str(correlation_id or "").strip()
        row = self._db.execute(
            "SELECT state FROM channel_delivery_ledger "
            "WHERE channel_type = ? AND correlation_id = ?",
            (channel_type, correlation_id),
        ).fetchone()
        if row is None:
            return False
        current = str(row["state"])
        if expected_from is not None and current != expected_from:
            return False
        if new_state not in _DELIVERY_TRANSITIONS.get(current, frozenset()):
            return False
        stamp = time.time() if now is None else float(now)
        assignments = ["state = ?", "updated_at = ?"]
        params: List[Any] = [new_state, stamp]
        if attempts is not None:
            assignments.append("attempts = ?")
            params.append(max(0, int(attempts)))
        if accepted_chunks is not None:
            assignments.append("accepted_chunks = ?")
            params.append(max(0, int(accepted_chunks)))
        if total_chunks is not None:
            assignments.append("total_chunks = ?")
            params.append(max(0, int(total_chunks)))
        if message_ids is not None:
            ids = [
                int(value)
                for value in message_ids
                if isinstance(value, int) and not isinstance(value, bool)
            ]
            assignments.append("message_ids = ?")
            params.append(json.dumps(ids))
        if error_class is not None:
            assignments.append("error_class = ?")
            params.append(_ledger_label(error_class))
        if http_status is not None:
            assignments.append("http_status = ?")
            params.append(int(http_status))
        if retry_after is not None:
            assignments.append("retry_after = ?")
            params.append(float(retry_after))
        if reason is not None:
            assignments.append("reason = ?")
            params.append(_ledger_label(reason))
        if recovery_action is not None:
            assignments.append("recovery_action = ?")
            params.append(_ledger_label(recovery_action))
        cursor = self._db.execute(
            "UPDATE channel_delivery_ledger SET "
            + ", ".join(assignments)
            + " WHERE channel_type = ? AND correlation_id = ? AND state = ?",
            (*params, channel_type, correlation_id, current),
        )
        self._db.commit()
        return cursor.rowcount == 1

    @_db_locked
    def mark_delivery_recovery(
        self,
        channel_type: str,
        correlation_id: str,
        action: str,
        *,
        now: Optional[float] = None,
    ) -> bool:
        """Record what crash recovery did for a row (no state change)."""
        stamp = time.time() if now is None else float(now)
        cursor = self._db.execute(
            "UPDATE channel_delivery_ledger SET recovery_action = ?, "
            "updated_at = ? WHERE channel_type = ? AND correlation_id = ?",
            (
                _ledger_label(action),
                stamp,
                str(channel_type or "").strip(),
                str(correlation_id or "").strip(),
            ),
        )
        self._db.commit()
        return cursor.rowcount == 1

    @_db_locked
    def get_delivery(
        self,
        correlation_id: str,
        channel_type: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Sanitised delivery record for diagnostics, or ``None``.

        Contains the state, attempt/chunk accounting, the Telegram message ids
        the API returned for accepted chunks, the error class name and
        timestamps.  It never contains full chat/requester/owner ids, session
        keys, tokens, URLs or message bodies.
        """
        correlation_id = str(correlation_id or "").strip()
        if not correlation_id:
            return None
        sql = "SELECT * FROM channel_delivery_ledger WHERE correlation_id = ?"
        params: List[Any] = [correlation_id]
        channel_type = str(channel_type or "").strip()
        if channel_type:
            sql += " AND channel_type = ?"
            params.append(channel_type)
        sql += " ORDER BY updated_at DESC LIMIT 1"
        row = self._db.execute(sql, tuple(params)).fetchone()
        return self._ledger_public(row) if row is not None else None

    @_db_locked
    def list_deliveries(
        self,
        limit: int = 50,
        states: Optional[Iterable[str]] = None,
        channel_type: str = "",
    ) -> List[Dict[str, Any]]:
        """Most recent sanitised delivery records, optionally filtered."""
        limit = max(1, min(int(limit), 500))
        sql = "SELECT * FROM channel_delivery_ledger"
        conditions: List[str] = []
        params: List[Any] = []
        if states is not None:
            wanted = [
                state
                for state in (str(value).strip() for value in states)
                if state in DELIVERY_STATES
            ]
            if not wanted:
                return []
            conditions.append("state IN (" + ",".join("?" for _ in wanted) + ")")
            params.extend(wanted)
        channel_type = str(channel_type or "").strip()
        if channel_type:
            conditions.append("channel_type = ?")
            params.append(channel_type)
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        sql += " ORDER BY updated_at DESC, created_at DESC LIMIT ?"
        params.append(limit)
        return [
            self._ledger_public(row)
            for row in self._db.execute(sql, tuple(params)).fetchall()
        ]

    @_db_locked
    def delivery_counts(self, channel_type: str = "") -> Dict[str, int]:
        """Row count per delivery state (every state present, zeros included)."""
        sql = "SELECT state, COUNT(*) AS n FROM channel_delivery_ledger"
        params: List[Any] = []
        channel_type = str(channel_type or "").strip()
        if channel_type:
            sql += " WHERE channel_type = ?"
            params.append(channel_type)
        sql += " GROUP BY state"
        counts = {state: 0 for state in DELIVERY_STATES}
        for row in self._db.execute(sql, tuple(params)).fetchall():
            counts[str(row["state"])] = int(row["n"])
        return counts

    @_db_locked
    def get_delivery_routing(
        self,
        channel_type: str,
        *,
        correlation_id: str = "",
        update_id: str = "",
    ) -> Optional[Dict[str, Any]]:
        """INTERNAL: full ledger row incl. chat/requester/owner ids.

        Used by the bridge for recovery routing and ownership revalidation.
        Callers must never log or return this dict.
        """
        channel_type = str(channel_type or "").strip()
        correlation_id = str(correlation_id or "").strip()
        update_id = str(update_id or "").strip()
        if not channel_type or not (correlation_id or update_id):
            return None
        if correlation_id:
            row = self._db.execute(
                "SELECT * FROM channel_delivery_ledger "
                "WHERE channel_type = ? AND correlation_id = ?",
                (channel_type, correlation_id),
            ).fetchone()
        else:
            row = self._db.execute(
                "SELECT * FROM channel_delivery_ledger "
                "WHERE channel_type = ? AND (update_id = ? OR correlation_id = ?) "
                "ORDER BY created_at DESC LIMIT 1",
                (channel_type, update_id, update_id),
            ).fetchone()
        return self._ledger_internal(row) if row is not None else None

    @_db_locked
    def claim_orphaned_deliveries(
        self,
        channel_type: str = "telegram",
        *,
        stale_after_seconds: float = 60.0,
        include_current_boot: bool = False,
        limit: int = 100,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Atomically reclassify rows abandoned by a crashed/restarted process.

        A row is *orphaned* when it is still non-terminal, was last touched at
        least ``stale_after_seconds`` ago and (unless ``include_current_boot``)
        was written by a different process lifetime -- rows this process is
        still handling are never touched.  In one transaction:

        * ``received``/``processing``  -> ``interrupted`` (no reply existed);
          ``recovery_action`` becomes ``notice_pending``.
        * ``send_attempted``           -> ``delivery_unknown`` (the request may
          or may not have reached Telegram; never resent automatically).
        * ``reply_generated``          -> left unchanged and returned for the
          caller to resolve with :meth:`advance_delivery` (``expected_from``).

        Re-running is idempotent: reclassified rows are terminal and no longer
        match.  Rows ``interrupted`` earlier whose notice was never queued
        (``notice_pending``) are returned again so a crash between the claim
        and the enqueue cannot lose the notice.  Returns internal rows (with
        routing ids) in ``interrupted`` / ``unknown`` / ``reply_generated`` /
        ``notice_pending`` plus the count of ``deferred`` (too fresh) rows.
        """
        try:
            return self._claim_orphaned(
                channel_type, stale_after_seconds, include_current_boot, limit, now
            )
        except Exception:
            self._db.rollback()
            raise

    def _claim_orphaned(
        self,
        channel_type: str,
        stale_after_seconds: float,
        include_current_boot: bool,
        limit: int,
        now: Optional[float],
    ) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "interrupted": [],
            "unknown": [],
            "reply_generated": [],
            "notice_pending": [],
            "deferred": 0,
        }
        channel_type = str(channel_type or "").strip()
        if not channel_type:
            return result
        stamp = time.time() if now is None else float(now)
        cutoff = stamp - max(0.0, float(stale_after_seconds))
        limit = max(1, min(int(limit), 500))
        sql = (
            "SELECT * FROM channel_delivery_ledger WHERE channel_type = ? AND "
            "state IN (" + ",".join("?" for _ in DELIVERY_NON_TERMINAL_STATES) + ")"
        )
        params: List[Any] = [channel_type, *DELIVERY_NON_TERMINAL_STATES]
        if not include_current_boot:
            sql += " AND boot_id != ?"
            params.append(self._boot_id)
        sql += " ORDER BY created_at ASC, correlation_id ASC LIMIT ?"
        params.append(limit)
        claimed: set[str] = set()
        for row in self._db.execute(sql, tuple(params)).fetchall():
            if float(row["updated_at"]) > cutoff:
                result["deferred"] += 1
                continue
            state = str(row["state"])
            cid = str(row["correlation_id"])
            if state == "reply_generated":
                result["reply_generated"].append(self._ledger_internal(row))
                continue
            if state == "send_attempted":
                target, bucket = "delivery_unknown", "unknown"
                reason, action = "crash_during_send", "no_auto_resend"
            else:
                target, bucket = "interrupted", "interrupted"
                reason, action = "crash_before_reply", "notice_pending"
            cursor = self._db.execute(
                "UPDATE channel_delivery_ledger SET state = ?, updated_at = ?, "
                "reason = ?, recovery_action = ? "
                "WHERE channel_type = ? AND correlation_id = ? AND state = ?",
                (target, stamp, reason, action, channel_type, cid, state),
            )
            if cursor.rowcount != 1:
                continue
            claimed.add(cid)
            fresh = self._db.execute(
                "SELECT * FROM channel_delivery_ledger "
                "WHERE channel_type = ? AND correlation_id = ?",
                (channel_type, cid),
            ).fetchone()
            result[bucket].append(self._ledger_internal(fresh))
        for row in self._db.execute(
            "SELECT * FROM channel_delivery_ledger "
            "WHERE channel_type = ? AND recovery_action = 'notice_pending' "
            "AND state IN ('interrupted', 'delivery_failed') "
            "ORDER BY created_at ASC, correlation_id ASC LIMIT ?",
            (channel_type, limit),
        ).fetchall():
            if str(row["correlation_id"]) not in claimed:
                result["notice_pending"].append(self._ledger_internal(row))
        self._db.commit()
        return result

    @_db_locked
    def prune_deliveries(
        self,
        older_than_days: int = _LEDGER_RETENTION_DAYS,
        *,
        now: Optional[float] = None,
    ) -> int:
        """Delete TERMINAL ledger rows older than ``older_than_days``."""
        stamp = time.time() if now is None else float(now)
        cutoff = stamp - max(1, int(older_than_days)) * 86400.0
        placeholders = ",".join("?" for _ in DELIVERY_TERMINAL_STATES)
        cursor = self._db.execute(
            "DELETE FROM channel_delivery_ledger "
            f"WHERE state IN ({placeholders}) AND updated_at < ?",
            (*sorted(DELIVERY_TERMINAL_STATES), cutoff),
        )
        self._db.commit()
        return cursor.rowcount

    @_db_locked
    def get_assistant_reply(
        self,
        sender_id: str,
        channel_type: str,
        correlation_id: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
    ) -> Optional[str]:
        """Stored assistant text for ``correlation_id`` (read-only, owner-scoped).

        Used by crash recovery to re-send a reply that was generated but never
        handed to the channel; the ledger itself deliberately keeps no bodies.
        Returns ``None`` when there is no such session/message or the owner
        does not match.  Never creates or migrates a session row.
        """
        sender_id = str(sender_id or "").strip()
        channel_type = str(channel_type or "").strip()
        correlation_id = str(correlation_id or "").strip()
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        if not sender_id or not channel_type or not correlation_id:
            return None
        if requester_id and not self._requester_may_own_session(requester_id):
            return None
        if owner_id and not self._requester_may_own_session(owner_id):
            return None
        try:
            internal_sender_id = (
                _owned_sender_key(sender_id, channel_type, requester_id, owner_id)
                if requester_id or owner_id
                else sender_id
            )
        except PermissionError:
            return None
        row = self._db.execute(
            "SELECT conversation_history, owner_id FROM channel_sessions "
            "WHERE sender_id = ? AND channel_type = ?",
            (internal_sender_id, channel_type),
        ).fetchone()
        if row is None:
            return None
        existing_owner = str(row["owner_id"] or "").strip()
        if existing_owner and owner_id and existing_owner != owner_id:
            return None
        try:
            history = json.loads(row["conversation_history"] or "[]")
        except (TypeError, ValueError):
            return None
        for entry in reversed(history):
            if (
                isinstance(entry, dict)
                and entry.get("role") == "assistant"
                and str(entry.get("correlation_id") or "") == correlation_id
            ):
                text = str(entry.get("content") or "").strip()
                return text or None
        return None

    @_db_locked
    def close(self) -> None:
        try:
            stamp = time.time()
            self._db.execute(
                "UPDATE channel_request_jobs "
                "SET state = 'interrupted', reason = 'process_closed', "
                "updated_at = ? "
                "WHERE state IN ('queued', 'progress') AND boot_id = ?",
                (stamp, self._boot_id),
            )
            self._db.commit()
        except sqlite3.ProgrammingError:
            pass
        self._db.close()
