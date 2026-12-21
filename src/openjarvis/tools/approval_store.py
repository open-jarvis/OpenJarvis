"""ApprovalStore — SQLite-backed store for proactive agent action approvals.

Two tables:
- ``pending_actions``: actions proposed by the proactive agent awaiting user decision
- ``permission_memory``: remembered user decisions keyed by action pattern

Permission key format: ``"{action_type}:{fingerprint}"``
e.g. ``"email_delete:domain:noreply.github.com"``
     ``"sms_draft_reply:contact:+15551234567"``
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from openjarvis.core.paths import get_config_dir


def _is_disallowed_requester(requester_id: str) -> bool:
    try:
        from openjarvis.tools.request_context import is_shared_personal_principal

        return is_shared_personal_principal(requester_id)
    except Exception:
        normalized = str(requester_id or "").strip().lower()
        return (
            normalized.startswith("rest:key:")
            or normalized == "household:shared"
            or normalized in ("shared", "rest:shared", "namespace:shared")
            or normalized.startswith(
                ("shared:", "household:", "rest:shared:", "namespace:shared:")
            )
            or normalized.startswith("synthetic:")
            or normalized.startswith("process:")
            or normalized.startswith("daemon:")
            or normalized.startswith("worker:")
        )


def looks_like_homeassistant_payload(payload: Any) -> bool:
    """Fail closed if a generic queued action appears to carry an HA write."""
    if not isinstance(payload, dict):
        return False
    tool_name = str(payload.get("tool_name", "")).strip().lower()
    tool_arguments = payload.get("tool_arguments")
    if tool_name.startswith(("ha_", "hass")) or tool_name == "ha_call_service":
        return True
    if isinstance(tool_arguments, dict):
        nested_name = str(tool_arguments.get("name", "")).strip().lower()
        if nested_name.startswith(("ha_", "hass")) or nested_name == "ha_call_service":
            return True
    keys = {str(key).strip().lower() for key in payload.keys() if isinstance(key, str)}
    ha_domains = {
        "light",
        "switch",
        "climate",
        "lock",
        "alarm_control_panel",
        "cover",
        "fan",
        "media_player",
        "scene",
        "script",
        "automation",
        "camera",
        "button",
    }
    return bool(
        {"tool_name", "tool_arguments"} & keys
        or (
            {"domain", "service", "entity_id"} <= keys
            and str(payload.get("domain", "")).strip().lower() in ha_domains
        )
    )


# ---------------------------------------------------------------------------
# Decision constants
# ---------------------------------------------------------------------------

DECISION_ALWAYS_APPROVE = "always_approve"
DECISION_ALWAYS_DENY = "always_deny"
DECISION_ASK = "ask"

STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_EXECUTING = "executing"
STATUS_DENIED = "denied"
STATUS_EXPIRED = "expired"
STATUS_EXECUTED = "executed"
# Terminal outcomes of an execution attempt. None of them is ever retried
# automatically and none can return to pending/approved:
STATUS_NOT_EXECUTED = "not_executed"  # proven: nothing was dispatched
STATUS_FAILED = "failed"  # the target explicitly reported failure
STATUS_UNCERTAIN = "uncertain"  # the side effect may (partly) have happened

OUTCOME_EXECUTED = "executed"
OUTCOME_NOT_EXECUTED = "not_executed"
OUTCOME_FAILED = "failed"
OUTCOME_UNCERTAIN = "uncertain"

_OUTCOME_TO_STATUS = {
    OUTCOME_EXECUTED: STATUS_EXECUTED,
    OUTCOME_NOT_EXECUTED: STATUS_NOT_EXECUTED,
    OUTCOME_FAILED: STATUS_FAILED,
    OUTCOME_UNCERTAIN: STATUS_UNCERTAIN,
}
_OUTCOME_AUDIT_EVENT = {
    OUTCOME_EXECUTED: "executed",
    OUTCOME_NOT_EXECUTED: "not_executed",
    OUTCOME_FAILED: "execution_failed",
    OUTCOME_UNCERTAIN: "execution_uncertain",
}

# The complete state machine. A state absent from this table is terminal.
ALLOWED_TRANSITIONS: Dict[str, frozenset] = {
    STATUS_PENDING: frozenset({STATUS_APPROVED, STATUS_DENIED, STATUS_EXPIRED}),
    STATUS_APPROVED: frozenset({STATUS_EXECUTING, STATUS_EXPIRED}),
    STATUS_EXECUTING: frozenset(
        {STATUS_EXECUTED, STATUS_NOT_EXECUTED, STATUS_FAILED, STATUS_UNCERTAIN}
    ),
}
TERMINAL_STATUSES = frozenset(
    {
        STATUS_DENIED,
        STATUS_EXPIRED,
        STATUS_EXECUTED,
        STATUS_NOT_EXECUTED,
        STATUS_FAILED,
        STATUS_UNCERTAIN,
    }
)

# An ``executing`` lease older than this was abandoned (crash/hang). The side
# effect may have happened, so it becomes ``uncertain`` — never retryable.
EXECUTION_LEASE_SECONDS = 300

# Tiers govern default ask behavior
TIER_TRIVIAL = "trivial"  # Execute immediately, no ask
TIER_LOW = "low"  # Ask once, then remember
TIER_MEDIUM = "medium"  # Ask each time unless remembered
TIER_HIGH = "high"  # Always ask, never auto-remember

# Approvals must be answered soon after they are requested.
MAX_APPROVAL_TTL_MINUTES = 15


def payload_digest(payload: Dict[str, Any]) -> str:
    """Stable digest binding an approval to the exact action payload."""
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


GENERIC_APPROVAL_ACTION_TYPES = frozenset(
    {
        "local_action",
        "email_delete",
        "email_archive",
        "sms_send",
        "sms_draft_reply",
        "calendar_decline",
        "calendar_accept",
    }
)


def derive_generic_approval_metadata(
    action_type: str,
    payload: Dict[str, Any],
) -> tuple[Dict[str, Any], str, str, str]:
    """Normalize generic payload and derive server-owned approval metadata."""
    action_type = str(action_type or "").strip()
    normalized = dict(payload) if isinstance(payload, dict) else {}

    if action_type == "local_action":
        payload_text = json.dumps(
            normalized,
            sort_keys=True,
            default=str,
            ensure_ascii=False,
        )
        return (
            normalized,
            f"Execute local action with payload {payload_text}",
            f"local_action:payload:{payload_digest(normalized)}",
            "",
        )

    if action_type == "email_delete":
        message_id = normalized.get("message_id")
        if not isinstance(message_id, str) or not message_id.strip():
            return normalized, "", "", "Missing message_id in payload"
        message_id = message_id.strip()
        normalized["message_id"] = message_id
        return (
            normalized,
            f"Delete email message {message_id}",
            f"email_delete:message_id:{message_id}",
            "",
        )

    if action_type == "email_archive":
        message_id = normalized.get("message_id")
        if not isinstance(message_id, str) or not message_id.strip():
            return normalized, "", "", "Missing message_id in payload"
        message_id = message_id.strip()
        normalized["message_id"] = message_id
        normalized.pop("msg_id", None)
        return (
            normalized,
            f"Archive email message {message_id}",
            f"email_archive:message_id:{message_id}",
            "",
        )

    if action_type in ("sms_send", "sms_draft_reply"):
        contact = normalized.get("contact")
        body = normalized.get("body")
        if not isinstance(contact, str) or not contact.strip():
            return normalized, "", "", "Missing contact in payload"
        if not isinstance(body, str) or not body.strip():
            return normalized, "", "", "Missing body in payload"
        contact = contact.strip()
        body = body.strip()
        normalized["contact"] = contact
        normalized["body"] = body
        action_label = (
            "Send iMessage" if action_type == "sms_send" else "Draft iMessage"
        )
        return (
            normalized,
            f"{action_label} to {contact}: {body}",
            f"{action_type}:contact:{contact}",
            "",
        )

    if action_type in ("calendar_decline", "calendar_accept"):
        event_id = normalized.get("event_id")
        if not isinstance(event_id, str) or not event_id.strip():
            return normalized, "", "", "Missing event_id in payload"
        event_id = event_id.strip()
        calendar_id = normalized.get("calendar_id")
        if not isinstance(calendar_id, str) or not calendar_id.strip():
            calendar_id = "primary"
        else:
            calendar_id = calendar_id.strip()
        normalized["event_id"] = event_id
        normalized["calendar_id"] = calendar_id
        action_label = "Decline" if action_type == "calendar_decline" else "Accept"
        return (
            normalized,
            f"{action_label} calendar event {event_id} in calendar {calendar_id}",
            f"{action_type}:event:{event_id}:calendar:{calendar_id}",
            "",
        )

    payload_text = json.dumps(
        normalized,
        sort_keys=True,
        default=str,
        ensure_ascii=False,
    )
    return (
        normalized,
        f"Execute {action_type} with payload {payload_text}",
        f"{action_type}:payload:{payload_digest(normalized)}",
        "",
    )


def _canonicalize_approval_request(
    action_type: str,
    payload: Dict[str, Any],
) -> tuple[str, Dict[str, Any]]:
    """Canonicalize one queued request exactly as ``queue_action`` persists it."""
    action_type = str(action_type or "").strip()
    is_ha_action = action_type.lower().startswith("homeassistant_")
    looks_ha_payload = looks_like_homeassistant_payload(payload)
    if is_ha_action:
        tool_name = str(payload.get("tool_name", "")).strip()
        tool_arguments = payload.get("tool_arguments")
        if tool_name or tool_arguments is not None:
            canonical_action_type = f"homeassistant_{tool_name}"
            if (
                not tool_name
                or not isinstance(tool_arguments, dict)
                or action_type.lower() != canonical_action_type.lower()
            ):
                raise ValueError(
                    "Home Assistant actions require a canonical "
                    "server-owned action type and payload."
                )
        else:
            payload = {
                "tool_name": "ha_call_write_tool",
                "tool_arguments": {
                    "name": "ha_call_service",
                    "arguments": dict(payload),
                },
            }
            action_type = "homeassistant_ha_call_write_tool"
    elif looks_ha_payload:
        raise ValueError(
            "Home Assistant payload cannot be queued under a generic action type."
        )
    else:
        normalized, _description, _permission_key, error = (
            derive_generic_approval_metadata(action_type, payload)
        )
        if error:
            normalized = dict(payload) if isinstance(payload, dict) else {}
        action_type = str(action_type or "").strip()
        payload = normalized
    return action_type, payload


@dataclass
class PendingAction:
    """An action proposed by the proactive agent."""

    id: str
    action_type: str
    description: str
    payload: Dict[str, Any]
    permission_key: str
    tier: str
    status: str = STATUS_PENDING
    created_at: str = ""
    expires_at: str = ""
    notification_sent: bool = False
    decision_at: Optional[str] = None
    requester_id: str = ""
    chat_id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "action_type": self.action_type,
            "description": self.description,
            "payload": json.dumps(self.payload),
            "permission_key": self.permission_key,
            "tier": self.tier,
            "status": self.status,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "notification_sent": int(self.notification_sent),
            "decision_at": self.decision_at,
            "requester_id": self.requester_id,
            "chat_id": self.chat_id,
        }

    @classmethod
    def from_row(cls, row: tuple) -> PendingAction:
        (
            id_,
            action_type,
            description,
            payload_json,
            permission_key,
            tier,
            status,
            created_at,
            expires_at,
            notification_sent,
            decision_at,
            requester_id,
            chat_id,
        ) = row
        return cls(
            id=id_,
            action_type=action_type,
            description=description,
            payload=json.loads(payload_json) if payload_json else {},
            permission_key=permission_key,
            tier=tier,
            status=status,
            created_at=created_at or "",
            expires_at=expires_at or "",
            notification_sent=bool(notification_sent),
            decision_at=decision_at,
            requester_id=requester_id or "",
            chat_id=chat_id or "",
        )


@dataclass
class PermissionRule:
    """A remembered user decision for a permission pattern."""

    permission_key: str
    decision: str  # always_approve | always_deny
    times_approved: int = 0
    times_denied: int = 0
    last_updated: str = ""
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "permission_key": self.permission_key,
            "decision": self.decision,
            "times_approved": self.times_approved,
            "times_denied": self.times_denied,
            "last_updated": self.last_updated,
            "notes": self.notes,
        }

    @classmethod
    def from_row(cls, row: tuple) -> PermissionRule:
        (
            permission_key,
            decision,
            times_approved,
            times_denied,
            last_updated,
            notes,
        ) = row
        return cls(
            permission_key=permission_key,
            decision=decision,
            times_approved=times_approved,
            times_denied=times_denied,
            last_updated=last_updated or "",
            notes=notes or "",
        )


class ApprovalStore:
    """SQLite store for proactive agent action approvals and permission memory."""

    def __init__(self, db_path: str = "") -> None:
        if not db_path:
            db_path = str(get_config_dir() / "approvals.db")
        self._db_path = db_path
        if db_path != ":memory:":
            from openjarvis.security.file_utils import secure_create

            secure_create(Path(db_path), mode=0o600)
        self._conn = sqlite3.connect(db_path, check_same_thread=False, timeout=30.0)
        self._conn.execute("PRAGMA journal_mode=WAL")
        if db_path != ":memory:":
            import os

            for suffix in ("", "-wal", "-shm"):
                sidecar = Path(f"{db_path}{suffix}")
                if sidecar.exists():
                    os.chmod(sidecar, 0o600)
        self._lock = threading.RLock()
        self._create_tables()
        self._conn.commit()

    def _create_tables(self) -> None:
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS pending_actions (
                id TEXT PRIMARY KEY,
                action_type TEXT NOT NULL,
                description TEXT NOT NULL,
                payload TEXT NOT NULL,
                permission_key TEXT NOT NULL,
                tier TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                notification_sent INTEGER NOT NULL DEFAULT 0,
                decision_at TEXT,
                requester_id TEXT NOT NULL DEFAULT '',
                    payload_sha256 TEXT NOT NULL DEFAULT '',
                    chat_id TEXT NOT NULL DEFAULT '',
                    lease_payload TEXT NOT NULL DEFAULT '',
                    lease_payload_sha256 TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS approval_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                action_id TEXT NOT NULL,
                requester_id TEXT NOT NULL,
                event TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS permission_memory (
                permission_key TEXT PRIMARY KEY,
                decision TEXT NOT NULL,
                times_approved INTEGER NOT NULL DEFAULT 0,
                times_denied INTEGER NOT NULL DEFAULT 0,
                last_updated TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS requester_permission_memory (
                requester_id TEXT NOT NULL,
                permission_key TEXT NOT NULL,
                decision TEXT NOT NULL,
                times_approved INTEGER NOT NULL DEFAULT 0,
                times_denied INTEGER NOT NULL DEFAULT 0,
                last_updated TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (requester_id, permission_key)
            );
            CREATE TABLE IF NOT EXISTS approval_batches (
                batch_id TEXT PRIMARY KEY,
                requester_id TEXT NOT NULL,
                chat_id TEXT NOT NULL DEFAULT '',
                action_ids TEXT NOT NULL,
                payload_sha256s TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active'
            );
            CREATE TABLE IF NOT EXISTS approval_presentations (
                action_id TEXT PRIMARY KEY,
                requester_id TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                payload_sha256 TEXT NOT NULL,
                presented_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active'
            );
        """)
        columns = {
            row[1]
            for row in self._conn.execute(
                "PRAGMA table_info(pending_actions)"
            ).fetchall()
        }
        if "requester_id" not in columns:
            self._conn.execute(
                "ALTER TABLE pending_actions "
                "ADD COLUMN requester_id TEXT NOT NULL DEFAULT ''"
            )
        if "payload_sha256" not in columns:
            self._conn.execute(
                "ALTER TABLE pending_actions "
                "ADD COLUMN payload_sha256 TEXT NOT NULL DEFAULT ''"
            )
        if "chat_id" not in columns:
            self._conn.execute(
                "ALTER TABLE pending_actions "
                "ADD COLUMN chat_id TEXT NOT NULL DEFAULT ''"
            )
        if "lease_payload" not in columns:
            self._conn.execute(
                "ALTER TABLE pending_actions "
                "ADD COLUMN lease_payload TEXT NOT NULL DEFAULT ''"
            )
        if "lease_payload_sha256" not in columns:
            self._conn.execute(
                "ALTER TABLE pending_actions "
                "ADD COLUMN lease_payload_sha256 TEXT NOT NULL DEFAULT ''"
            )
        # Old databases may have no payload_sha256 column at all.  ALTER TABLE
        # adds the column with a legacy default of '', so backfill it immediately
        # before this store performs approval or execution verification.  Only
        # legacy/empty digests are backfilled: a mismatched non-empty digest is
        # evidence of tampering and must never be silently rewritten.
        rows = self._conn.execute(
            "SELECT id, payload, payload_sha256 FROM pending_actions"
        ).fetchall()
        for action_id, payload_json, stored_digest in rows:
            if str(stored_digest or "").strip():
                continue
            try:
                payload = json.loads(payload_json) if payload_json else {}
                digest = payload_digest(payload)
            except (json.JSONDecodeError, TypeError, ValueError):
                continue
            self._conn.execute(
                "UPDATE pending_actions SET payload_sha256 = ? "
                "WHERE id = ? AND (payload_sha256 IS NULL "
                "OR TRIM(payload_sha256) = '')",
                (digest, action_id),
            )
        batch_columns = {
            row[1]
            for row in self._conn.execute(
                "PRAGMA table_info(approval_batches)"
            ).fetchall()
        }
        if batch_columns and "chat_id" not in batch_columns:
            self._conn.execute(
                "ALTER TABLE approval_batches "
                "ADD COLUMN chat_id TEXT NOT NULL DEFAULT ''"
            )

    def _audit(
        self,
        action_id: str,
        requester_id: str,
        event: str,
        detail: str = "",
    ) -> None:
        """Append an audit record; the caller commits."""
        self._conn.execute(
            "INSERT INTO approval_audit "
            "(ts, action_id, requester_id, event, detail) VALUES (?, ?, ?, ?, ?)",
            (
                datetime.now(timezone.utc).isoformat(),
                action_id,
                requester_id,
                event,
                detail[:200],
            ),
        )

    def list_audit(self, action_id: str) -> List[Dict[str, str]]:
        """Return the audit trail for one action, oldest first."""
        rows = self._conn.execute(
            "SELECT ts, requester_id, event, detail FROM approval_audit "
            "WHERE action_id = ? ORDER BY id",
            (action_id,),
        ).fetchall()
        return [
            {"ts": r[0], "requester_id": r[1], "event": r[2], "detail": r[3]}
            for r in rows
        ]

    # -- Pending actions -------------------------------------------------------

    def queue_action(
        self,
        action_type: str,
        description: str,
        payload: Dict[str, Any],
        permission_key: str,
        tier: str,
        ttl_hours: Optional[int] = None,
        requester_id: str = "",
        chat_id: str = "",
        ttl_minutes: int = MAX_APPROVAL_TTL_MINUTES,
    ) -> PendingAction:
        """Create and persist a new pending action.

        The approval window never exceeds ``MAX_APPROVAL_TTL_MINUTES``.
        """
        action_type, payload = _canonicalize_approval_request(action_type, payload)
        if not action_type.lower().startswith("homeassistant_"):
            payload, server_description, server_permission_key, error = (
                derive_generic_approval_metadata(action_type, payload)
            )
            if error:
                server_description = f"Invalid {action_type} payload"
                server_permission_key = f"{action_type}:invalid"
                payload = dict(payload)
            description = server_description
            permission_key = server_permission_key
        if ttl_hours is not None:
            ttl_minutes = int(ttl_hours) * 60
        ttl_minutes = max(0, min(int(ttl_minutes), MAX_APPROVAL_TTL_MINUTES))
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            requester_id = "rest:local"
        if _is_disallowed_requester(requester_id):
            raise ValueError(
                "Shared or synthetic principals cannot queue personal approvals"
            )
        chat_id = str(chat_id or "").strip()
        now = datetime.now(timezone.utc)
        action = PendingAction(
            id=uuid.uuid4().hex[:12],
            action_type=action_type,
            description=description,
            payload=payload,
            permission_key=permission_key,
            tier=tier,
            status=STATUS_PENDING,
            created_at=now.isoformat(),
            expires_at=(now + timedelta(minutes=ttl_minutes)).isoformat(),
            requester_id=requester_id,
            chat_id=chat_id,
        )
        digest = payload_digest(action.payload)
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO pending_actions
                    (id, action_type, description, payload, permission_key,
                     tier, status, created_at, expires_at, notification_sent,
                     decision_at, requester_id, payload_sha256, chat_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action.id,
                    action.action_type,
                    action.description,
                    json.dumps(action.payload),
                    action.permission_key,
                    action.tier,
                    action.status,
                    action.created_at,
                    action.expires_at,
                    int(action.notification_sent),
                    action.decision_at,
                    action.requester_id,
                    digest,
                    action.chat_id,
                ),
            )
            self._audit(
                action.id,
                requester_id,
                "queued",
                f"{action_type}/{tier}/sha256:{digest[:16]}",
            )
            self._conn.commit()
        return action

    def create_approval_batch(
        self,
        requester_id: str,
        action_ids: List[str],
        chat_id: str = "",
    ) -> Optional[str]:
        """Persist the exact T2 set and payload hashes presented for bulk approval."""
        requester_id = str(requester_id or "").strip()
        chat_id = str(chat_id or "").strip()
        if not requester_id or _is_disallowed_requester(requester_id):
            return None
        with self._lock:
            self._conn.execute(
                "UPDATE approval_batches SET status = 'expired' "
                "WHERE requester_id = ? AND status = 'active'",
                (requester_id,),
            )
            self._conn.commit()
        unique_ids = list(
            dict.fromkeys(
                str(action_id).strip() for action_id in action_ids if action_id
            )
        )
        if not unique_ids:
            return None
        with self._lock:
            actions = [self.get_action(action_id) for action_id in unique_ids]
            if any(action is None for action in actions):
                return None
            actions = [action for action in actions if action is not None]
            if any(action.requester_id != requester_id for action in actions):
                return None
            if any(action.status != STATUS_PENDING for action in actions):
                return None
            if any(action.tier != TIER_MEDIUM for action in actions):
                return None
            if chat_id:
                if any(
                    not action.chat_id or action.chat_id != chat_id
                    for action in actions
                ):
                    return None
            current_medium_ids = {
                action.id
                for action in self.list_pending(
                    requester_id=requester_id,
                    chat_id=chat_id,
                )
                if action.tier == TIER_MEDIUM
            }
            if current_medium_ids != set(unique_ids):
                return None

            batch_id = uuid.uuid4().hex[:12]
            now = datetime.now(timezone.utc)
            expires = min(
                (
                    datetime.fromisoformat(action.expires_at)
                    if action.expires_at
                    else now
                )
                for action in actions
            )
            payload_sha256s = {
                action.id: payload_digest(action.payload) for action in actions
            }
            self._conn.execute(
                "UPDATE approval_batches SET status = 'expired' "
                "WHERE requester_id = ? AND status = 'active'",
                (requester_id,),
            )
            self._conn.execute(
                "INSERT INTO approval_batches "
                "(batch_id, requester_id, chat_id, action_ids, payload_sha256s, "
                "created_at, expires_at, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'active')",
                (
                    batch_id,
                    requester_id,
                    chat_id,
                    json.dumps(unique_ids, sort_keys=True),
                    json.dumps(payload_sha256s, sort_keys=True),
                    now.isoformat(),
                    expires.isoformat(),
                ),
            )
            self._audit(
                batch_id,
                requester_id,
                "approval_batch_presented",
                f"{len(unique_ids)} T2 action(s)",
            )
            self._conn.commit()
            return batch_id

    def get_live_approval_batch(self, requester_id: str) -> Optional[Dict[str, Any]]:
        requester_id = str(requester_id or "").strip()
        if not requester_id or _is_disallowed_requester(requester_id):
            return None
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            row = self._conn.execute(
                "SELECT batch_id, requester_id, chat_id, action_ids, payload_sha256s, "
                "created_at, expires_at, status "
                "FROM approval_batches "
                "WHERE requester_id = ? AND status = 'active' "
                "AND expires_at > ? "
                "ORDER BY created_at DESC LIMIT 1",
                (requester_id, now),
            ).fetchone()
        if row is None:
            return None
        try:
            action_ids = json.loads(row[3])
            payload_sha256s = json.loads(row[4])
        except (json.JSONDecodeError, TypeError):
            return None
        if not isinstance(action_ids, list) or not isinstance(payload_sha256s, dict):
            return None
        return {
            "batch_id": row[0],
            "requester_id": row[1],
            "chat_id": row[2],
            "action_ids": [str(action_id) for action_id in action_ids],
            "payload_sha256s": payload_sha256s,
            "created_at": row[5],
            "expires_at": row[6],
            "status": row[7],
        }

    def verify_approval_batch(
        self,
        batch_id: str,
        requester_id: str,
        chat_id: str = "",
    ) -> Optional[List[PendingAction]]:
        """Verify exact requester/action/payload set before bulk approval."""
        requester_id = str(requester_id or "").strip()
        batch_id = str(batch_id or "").strip()
        chat_id = str(chat_id or "").strip()
        if (
            not chat_id
            or not batch_id
            or not requester_id
            or _is_disallowed_requester(requester_id)
        ):
            return None
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            row = self._conn.execute(
                "SELECT requester_id, chat_id, action_ids, payload_sha256s, "
                "expires_at, status "
                "FROM approval_batches WHERE batch_id = ?",
                (batch_id,),
            ).fetchone()
            if row is None:
                return None
            (
                batch_requester,
                batch_chat_id,
                action_ids_json,
                hashes_json,
                expires_at,
                status,
            ) = row
            batch_chat_id = str(batch_chat_id or "").strip()
            if (
                str(batch_requester) != requester_id
                or not batch_chat_id
                or batch_chat_id != chat_id
                or status != "active"
                or str(expires_at) <= now
            ):
                return None
            try:
                action_ids = json.loads(action_ids_json)
                expected_hashes = json.loads(hashes_json)
            except (json.JSONDecodeError, TypeError):
                return None
            if not isinstance(action_ids, list) or not isinstance(
                expected_hashes, dict
            ):
                return None

            pending_medium = [
                action
                for action in self.list_pending(
                    requester_id=requester_id,
                    chat_id=chat_id,
                )
                if action.tier == TIER_MEDIUM
            ]
            actual_ids = {action.id for action in pending_medium}
            expected_ids = {str(action_id) for action_id in action_ids}
            if actual_ids != expected_ids:
                return None
            for action in pending_medium:
                if action.requester_id != requester_id:
                    return None
                if action.tier != TIER_MEDIUM:
                    return None
                if (
                    not action.chat_id
                    or action.chat_id != chat_id
                    or batch_chat_id != action.chat_id
                ):
                    return None
                if expected_hashes.get(action.id) != payload_digest(action.payload):
                    return None
                presentation = self._conn.execute(
                    "SELECT requester_id, chat_id, payload_sha256, "
                    "expires_at, status "
                    "FROM approval_presentations WHERE action_id = ?",
                    (action.id,),
                ).fetchone()
                if presentation is not None:
                    (
                        presentation_requester,
                        presentation_chat,
                        presentation_digest,
                        presentation_expires,
                        presentation_status,
                    ) = presentation
                    if (
                        str(presentation_requester) != requester_id
                        or str(presentation_chat).strip() != chat_id
                        or str(presentation_digest) != payload_digest(action.payload)
                        or str(presentation_expires) <= now
                        or str(presentation_status) != "active"
                    ):
                        return None
            return pending_medium

    def consume_approval_batch(self, batch_id: str, requester_id: str) -> bool:
        requester_id = str(requester_id or "").strip()
        batch_id = str(batch_id or "").strip()
        if not batch_id or not requester_id:
            return False
        with self._lock:
            cur = self._conn.execute(
                "UPDATE approval_batches SET status = 'used' "
                "WHERE batch_id = ? AND requester_id = ? AND status = 'active'",
                (batch_id, requester_id),
            )
            self._conn.commit()
            return cur.rowcount == 1

    def queue_or_get_pending(
        self,
        *,
        action_type: str,
        description: str,
        payload: Dict[str, Any],
        permission_key: str,
        tier: str,
        requester_id: str,
        chat_id: str = "",
        ttl_minutes: int = MAX_APPROVAL_TTL_MINUTES,
    ) -> PendingAction:
        """Atomically return the live exact pending action.

        Concurrent identical requests (parallel tool calls) therefore share one
        pending action instead of creating duplicates.  The SQLite write
        transaction is intentional: in-process locks do not serialize separate
        store connections, so the deduplication must be serialized by the
        database before either connection inserts a row.
        """
        requester_id = str(requester_id or "").strip()
        chat_id = str(chat_id or "").strip()
        action_type, payload = _canonicalize_approval_request(action_type, payload)
        if not action_type.lower().startswith("homeassistant_"):
            payload, description, permission_key, error = (
                derive_generic_approval_metadata(action_type, payload)
            )
            if error:
                description = f"Invalid {action_type} payload"
                permission_key = f"{action_type}:invalid"
                payload = dict(payload)
        digest = payload_digest(payload)
        tier = str(tier or "").strip()
        if not requester_id:
            raise ValueError("A requester identity is required")
        if _is_disallowed_requester(requester_id):
            raise ValueError(
                "Shared or synthetic principals cannot queue personal approvals"
            )
        with self._lock:
            if self._conn.in_transaction:
                self._conn.commit()
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                now = datetime.now(timezone.utc).isoformat()
                rows = self._conn.execute(
                    "SELECT id, action_type, description, payload, permission_key, "
                    "tier, status, created_at, expires_at, notification_sent, "
                    "decision_at, requester_id, chat_id "
                    "FROM pending_actions "
                    "WHERE status = ? AND expires_at > ? "
                    "AND requester_id = ? AND action_type = ? "
                    "AND tier = ? AND chat_id = ? "
                    "ORDER BY created_at",
                    (
                        STATUS_PENDING,
                        now,
                        requester_id,
                        action_type,
                        tier,
                        chat_id,
                    ),
                ).fetchall()
                for row in rows:
                    existing = PendingAction.from_row(row)
                    binding = self._conn.execute(
                        "SELECT payload_sha256 FROM pending_actions WHERE id = ?",
                        (existing.id,),
                    ).fetchone()
                    stored_digest = str(binding[0] or "").strip() if binding else ""
                    if (
                        existing.action_type == action_type
                        and stored_digest == digest
                        and payload_digest(existing.payload) == digest
                        and existing.payload == payload
                        and existing.tier == tier
                        and existing.requester_id == requester_id
                        and existing.chat_id == chat_id
                    ):
                        self._conn.commit()
                        return existing

                ttl_minutes = max(
                    0,
                    min(int(ttl_minutes), MAX_APPROVAL_TTL_MINUTES),
                )
                now_dt = datetime.now(timezone.utc)
                action = PendingAction(
                    id=uuid.uuid4().hex[:12],
                    action_type=action_type,
                    description=description,
                    payload=payload,
                    permission_key=permission_key,
                    tier=tier,
                    status=STATUS_PENDING,
                    created_at=now_dt.isoformat(),
                    expires_at=(now_dt + timedelta(minutes=ttl_minutes)).isoformat(),
                    requester_id=requester_id,
                    chat_id=chat_id,
                )
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO pending_actions
                        (id, action_type, description, payload, permission_key,
                         tier, status, created_at, expires_at, notification_sent,
                         decision_at, requester_id, payload_sha256, chat_id,
                         lease_payload, lease_payload_sha256)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        action.id,
                        action.action_type,
                        action.description,
                        json.dumps(action.payload),
                        action.permission_key,
                        action.tier,
                        action.status,
                        action.created_at,
                        action.expires_at,
                        int(action.notification_sent),
                        action.decision_at,
                        action.requester_id,
                        digest,
                        action.chat_id,
                        "",
                        "",
                    ),
                )
                self._audit(
                    action.id,
                    requester_id,
                    "queued",
                    f"{action_type}/{tier}/sha256:{digest[:16]}",
                )
                self._conn.commit()
                return action
            except Exception:
                if self._conn.in_transaction:
                    self._conn.rollback()
                raise

    def present_action(
        self,
        action_id: str,
        *,
        requester_id: str,
        chat_id: str,
    ) -> bool:
        """Bind a pending action to the server presentation chat and requester."""
        action_id = str(action_id or "").strip()
        requester_id = str(requester_id or "").strip()
        chat_id = str(chat_id or "").strip()
        if not action_id or not requester_id or not chat_id:
            return False
        if _is_disallowed_requester(requester_id):
            return False
        with self._lock:
            action = self.get_action(action_id)
            if (
                action is None
                or action.status != STATUS_PENDING
                or action.requester_id != requester_id
                or (action.chat_id and action.chat_id != chat_id)
            ):
                return False
            if not action.chat_id:
                cur = self._conn.execute(
                    "UPDATE pending_actions SET chat_id = ? "
                    "WHERE id = ? AND requester_id = ? AND status = ? "
                    "AND (chat_id = '' OR chat_id = ?)",
                    (
                        chat_id,
                        action_id,
                        requester_id,
                        STATUS_PENDING,
                        chat_id,
                    ),
                )
                if cur.rowcount != 1:
                    return False
            now = datetime.now(timezone.utc).isoformat()
            self._conn.execute(
                "INSERT OR REPLACE INTO approval_presentations "
                "(action_id, requester_id, chat_id, payload_sha256, "
                "presented_at, expires_at, status) "
                "VALUES (?, ?, ?, ?, ?, ?, 'active')",
                (
                    action_id,
                    requester_id,
                    chat_id,
                    payload_digest(action.payload),
                    now,
                    action.expires_at,
                ),
            )
            self._audit(
                action_id,
                requester_id,
                "presented",
                f"chat:{chat_id}",
            )
            self._conn.commit()
            return True

    def verify_presented_action(
        self,
        action_id: str,
        *,
        requester_id: str,
        chat_id: str,
    ) -> bool:
        """Verify an exact action has a live persisted presentation for this context."""
        action_id = str(action_id or "").strip()
        requester_id = str(requester_id or "").strip()
        chat_id = str(chat_id or "").strip()
        if not action_id or not requester_id or not chat_id:
            return False
        if _is_disallowed_requester(requester_id):
            return False
        with self._lock:
            action = self.get_action(action_id)
            row = self._conn.execute(
                "SELECT requester_id, chat_id, payload_sha256, expires_at, status "
                "FROM approval_presentations WHERE action_id = ?",
                (action_id,),
            ).fetchone()
            if action is None or row is None:
                return False
            presentation_requester, presentation_chat, digest, expires_at, status = row
            now = datetime.now(timezone.utc).isoformat()
            if (
                action.status != STATUS_PENDING
                or action.requester_id != requester_id
                or action.chat_id != chat_id
                or str(presentation_requester) != requester_id
                or str(presentation_chat) != chat_id
                or str(status) != "active"
                or str(expires_at) <= now
                or str(digest) != payload_digest(action.payload)
            ):
                return False
            return True

    def list_presented_actions(
        self,
        *,
        requester_id: str,
        chat_id: str,
    ) -> set[str]:
        """Return live presented exact action IDs for a requester/chat context."""
        requester_id = str(requester_id or "").strip()
        chat_id = str(chat_id or "").strip()
        if not requester_id or not chat_id:
            return set()
        if _is_disallowed_requester(requester_id):
            return set()
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            rows = self._conn.execute(
                "SELECT action_id FROM approval_presentations "
                "WHERE requester_id = ? AND chat_id = ? "
                "AND status = 'active' AND expires_at > ?",
                (requester_id, chat_id, now),
            ).fetchall()
        presented: set[str] = set()
        for row in rows:
            action_id = str(row[0] or "").strip()
            if action_id and self.verify_presented_action(
                action_id,
                requester_id=requester_id,
                chat_id=chat_id,
            ):
                presented.add(action_id)
        return presented

    def get_action(self, action_id: str) -> Optional[PendingAction]:
        row = self._conn.execute(
            "SELECT id, action_type, description, payload, permission_key, "
            "tier, status, created_at, expires_at, notification_sent, "
            "decision_at, requester_id, chat_id "
            "FROM pending_actions WHERE id = ?",
            (action_id,),
        ).fetchone()
        return PendingAction.from_row(row) if row else None

    def claim_action(
        self,
        action_id: str,
        status: str,
        *,
        requester_id: str = "",
        chat_id: str = "",
    ) -> bool:
        """Atomically claim a live pending action for one decision."""
        if status not in (STATUS_APPROVED, STATUS_DENIED):
            return False
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            return False
        if _is_disallowed_requester(requester_id):
            return False
        chat_id = str(chat_id or "").strip()
        with self._lock:
            action = self.get_action(action_id)
            if (
                action is None
                or not action.requester_id
                or action.requester_id != requester_id
                or (chat_id and action.chat_id and action.chat_id != chat_id)
            ):
                self._audit(
                    action_id,
                    requester_id,
                    "decision_rejected",
                    "unknown action, requester or chat mismatch",
                )
                self._conn.commit()
                return False
            row = self._conn.execute(
                "SELECT payload, payload_sha256 FROM pending_actions WHERE id = ?",
                (action_id,),
            ).fetchone()
            if row is None:
                self._audit(
                    action_id,
                    requester_id,
                    "decision_rejected",
                    "missing payload binding",
                )
                self._conn.commit()
                return False
            stored_payload, stored_digest = row
            try:
                verified = stored_digest == payload_digest(
                    json.loads(stored_payload) if stored_payload else {}
                )
            except (json.JSONDecodeError, TypeError, ValueError):
                verified = False
            if not verified:
                self._audit(
                    action_id,
                    requester_id,
                    "decision_rejected",
                    "payload digest mismatch",
                )
                self._conn.commit()
                return False
            now = datetime.now(timezone.utc).isoformat()
            expired = self._conn.execute(
                "UPDATE pending_actions SET status = ?, decision_at = ? "
                "WHERE id = ? AND status = ? AND expires_at <= ?",
                (STATUS_EXPIRED, now, action_id, STATUS_PENDING, now),
            )
            if expired.rowcount:
                self._audit(action_id, requester_id, "expired")
            cur = self._conn.execute(
                "UPDATE pending_actions SET status = ?, decision_at = ? "
                "WHERE id = ? AND status = ? AND expires_at > ?",
                (status, now, action_id, STATUS_PENDING, now),
            )
            if cur.rowcount == 1:
                self._conn.execute(
                    "UPDATE approval_presentations SET status = 'used' "
                    "WHERE action_id = ?",
                    (action_id,),
                )
            self._audit(
                action_id,
                requester_id,
                status if cur.rowcount == 1 else "decision_rejected",
                "" if cur.rowcount == 1 else f"not pending (was {action.status})",
            )
            self._conn.commit()
            return cur.rowcount == 1

    def claim_action_for_execution(
        self,
        action_id: str,
        *,
        requester_id: str = "",
    ) -> Optional[PendingAction]:
        """Atomically lease one approved action and return the exact payload.

        The returned action is the row whose payload digest was verified and
        whose state changed to ``executing`` in ONE conditional UPDATE (the
        payload text is part of the WHERE clause), so the caller executes
        precisely what the human approved. ``None`` means nothing was leased
        (unknown id, wrong requester, not approved, expired, replay, tampered
        payload, or another worker already holds the lease).
        """
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            return None
        if _is_disallowed_requester(requester_id):
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT payload, payload_sha256 FROM pending_actions WHERE id = ?",
                (action_id,),
            ).fetchone()
            action = self.get_action(action_id)
            if (
                action is None
                or row is None
                or not action.requester_id
                or action.requester_id != requester_id
            ):
                self._audit(
                    action_id,
                    requester_id,
                    "execution_rejected",
                    "unknown action or requester mismatch",
                )
                self._conn.commit()
                return None
            stored_payload, stored_digest = row
            try:
                verified = stored_digest == payload_digest(
                    json.loads(stored_payload) if stored_payload else {}
                )
            except (json.JSONDecodeError, TypeError, ValueError):
                verified = False
            if not verified:
                self._audit(
                    action_id, requester_id, "execution_rejected", "payload mismatch"
                )
                self._conn.commit()
                return None
            now = datetime.now(timezone.utc).isoformat()
            cur = self._conn.execute(
                "UPDATE pending_actions SET status = ?, decision_at = ?, "
                "lease_payload = ?, lease_payload_sha256 = ? "
                "WHERE id = ? AND status = ? AND expires_at > ? "
                "AND requester_id = ? AND payload = ? AND payload_sha256 = ?",
                (
                    STATUS_EXECUTING,
                    now,
                    stored_payload,
                    stored_digest,
                    action_id,
                    STATUS_APPROVED,
                    now,
                    requester_id,
                    stored_payload,
                    stored_digest,
                ),
            )
            claimed = cur.rowcount == 1
            self._audit(
                action_id,
                requester_id,
                "executing" if claimed else "execution_rejected",
                "" if claimed else f"not approved/live (was {action.status})",
            )
            self._conn.commit()
            if not claimed:
                return None
            action.status = STATUS_EXECUTING
            action.decision_at = now
            return action

    def claim_for_execution(
        self,
        action_id: str,
        *,
        requester_id: str = "",
    ) -> bool:
        """Boolean form of :meth:`claim_action_for_execution`."""
        return (
            self.claim_action_for_execution(action_id, requester_id=requester_id)
            is not None
        )

    def _settle_execution_uncertain_locked(
        self,
        action_id: str,
        *,
        requester_id: str,
        detail: str = "",
    ) -> bool:
        """Best-effort atomic uncertain fallback; caller owns the lock/commit."""
        row = self._conn.execute(
            "SELECT status, requester_id, payload, payload_sha256, "
            "decision_at, lease_payload, lease_payload_sha256 "
            "FROM pending_actions WHERE id = ?",
            (action_id,),
        ).fetchone()
        if row is None:
            self._audit(
                action_id,
                requester_id,
                "execution_rejected",
                "uncertain fallback: action row missing",
            )
            return False

        (
            status,
            owner,
            stored_payload,
            stored_digest,
            decision_at,
            lease_payload,
            lease_payload_sha256,
        ) = row
        if str(owner or "").strip() != requester_id:
            self._audit(
                action_id,
                requester_id,
                "execution_rejected",
                "uncertain fallback: requester mismatch",
            )
            return False

        if status == STATUS_UNCERTAIN:
            return True
        if status != STATUS_EXECUTING:
            self._audit(
                action_id,
                requester_id,
                "late_outcome_ignored",
                f"uncertain fallback (was {status}): {detail}",
            )
            return False

        now = datetime.now(timezone.utc).isoformat()
        cur = self._conn.execute(
            "UPDATE pending_actions SET status = ?, decision_at = ? "
            "WHERE id = ? AND status = ? AND requester_id = ? "
            "AND payload = ? AND payload_sha256 = ? "
            "AND lease_payload = ? AND lease_payload_sha256 = ? "
            "AND decision_at IS ?",
            (
                STATUS_UNCERTAIN,
                now,
                action_id,
                STATUS_EXECUTING,
                requester_id,
                stored_payload,
                stored_digest,
                lease_payload,
                lease_payload_sha256,
                decision_at,
            ),
        )
        if cur.rowcount == 1:
            fallback_detail = str(detail or "").strip()
            self._audit(
                action_id,
                requester_id,
                "execution_uncertain",
                fallback_detail or "settlement fallback; outcome unknown",
            )
            return True

        self._audit(
            action_id,
            requester_id,
            "execution_rejected",
            "uncertain fallback lost lease/payload binding",
        )
        return False

    def settle_execution_uncertain(
        self,
        action_id: str,
        *,
        requester_id: str,
        detail: str = "",
    ) -> bool:
        """Atomically persist an executing row as terminal uncertain.

        This fallback is deliberately independent of :meth:`finish_execution`
        so an exception or a rejected settlement race can still commit the
        conservative state.  The conditional UPDATE preserves the exact
        requester, payload, payload digest, lease payload and lease timestamp.
        """
        requester_id = str(requester_id or "").strip()
        if not requester_id or _is_disallowed_requester(requester_id):
            return False
        with self._lock:
            settled = self._settle_execution_uncertain_locked(
                action_id,
                requester_id=requester_id,
                detail=detail,
            )
            self._conn.commit()
            return settled

    def finish_execution(
        self,
        action_id: str,
        *,
        requester_id: str,
        outcome: str,
        detail: str = "",
    ) -> bool:
        """Record the outcome of a leased execution; terminal and one-shot.

        ``outcome`` is one of the ``OUTCOME_*`` values; anything unrecognized
        is treated as ``uncertain`` (fail safe). A finished action never goes
        back to ``pending``/``approved``: a failed or uncertain execution must
        never become eligible for a blind retry, because the side effect may
        have been applied (the target cannot guarantee exactly-once).
        """
        requester_id = str(requester_id or "").strip()
        if not requester_id or _is_disallowed_requester(requester_id):
            return False
        outcome = outcome if outcome in _OUTCOME_TO_STATUS else OUTCOME_UNCERTAIN
        with self._lock:
            row = self._conn.execute(
                "SELECT status, requester_id, payload, payload_sha256, "
                "decision_at, lease_payload, lease_payload_sha256 "
                "FROM pending_actions WHERE id = ?",
                (action_id,),
            ).fetchone()
            if row is None or str(row[1] or "").strip() != requester_id:
                return False
            (
                status,
                _owner,
                stored_payload,
                stored_digest,
                decision_at,
                lease_payload,
                lease_payload_sha256,
            ) = row
            if status != STATUS_EXECUTING:
                # e.g. the lease was already settled as "uncertain" (abandoned).
                # Keep the conservative state, but leave a trace of the late result.
                self._audit(
                    action_id,
                    requester_id,
                    "late_outcome_ignored",
                    f"{outcome} (was {status}): {detail}",
                )
                self._conn.commit()
                return False

            now_dt = datetime.now(timezone.utc)
            now = now_dt.isoformat()
            cutoff_dt = now_dt - timedelta(seconds=EXECUTION_LEASE_SECONDS)
            cutoff = cutoff_dt.isoformat()

            # Reverify the exact payload binding from the row at settlement.
            try:
                stored_payload_object = (
                    json.loads(stored_payload) if stored_payload else {}
                )
                payload_verified = bool(str(stored_digest or "").strip()) and (
                    str(stored_digest).strip() == payload_digest(stored_payload_object)
                )
            except (json.JSONDecodeError, TypeError, ValueError):
                payload_verified = False

            lease_verified = False
            if lease_payload and lease_payload_sha256:
                try:
                    lease_payload_object = json.loads(lease_payload)
                    lease_verified = (
                        str(lease_payload_sha256).strip()
                        == payload_digest(lease_payload_object)
                        and str(lease_payload_sha256).strip()
                        == str(stored_digest).strip()
                        and lease_payload == stored_payload
                    )
                except (json.JSONDecodeError, TypeError, ValueError):
                    lease_verified = False

            if not payload_verified or not lease_verified:
                cur = self._conn.execute(
                    "UPDATE pending_actions SET status = ?, decision_at = ? "
                    "WHERE id = ? AND status = ? AND requester_id = ? "
                    "AND payload = ? AND payload_sha256 = ? "
                    "AND lease_payload = ? AND lease_payload_sha256 = ?",
                    (
                        STATUS_UNCERTAIN,
                        now,
                        action_id,
                        STATUS_EXECUTING,
                        requester_id,
                        stored_payload,
                        stored_digest,
                        lease_payload,
                        lease_payload_sha256,
                    ),
                )
                if cur.rowcount == 1:
                    self._audit(
                        action_id,
                        requester_id,
                        "execution_uncertain",
                        "payload mismatch at settlement; outcome unknown",
                    )
                else:
                    self._audit(
                        action_id,
                        requester_id,
                        "execution_rejected",
                        "payload mismatch or lease changed at settlement",
                    )
                self._conn.commit()
                return False

            lease_live = False
            if decision_at:
                try:
                    lease_dt = datetime.fromisoformat(str(decision_at))
                    if lease_dt.tzinfo is None:
                        lease_dt = lease_dt.replace(tzinfo=timezone.utc)
                    lease_live = lease_dt > cutoff_dt
                except (TypeError, ValueError):
                    lease_live = False

            if not lease_live:
                cur = self._conn.execute(
                    "UPDATE pending_actions SET status = ?, decision_at = ? "
                    "WHERE id = ? AND status = ? AND requester_id = ? "
                    "AND payload = ? AND payload_sha256 = ? "
                    "AND lease_payload = ? AND lease_payload_sha256 = ? "
                    "AND decision_at IS ?",
                    (
                        STATUS_UNCERTAIN,
                        now,
                        action_id,
                        STATUS_EXECUTING,
                        requester_id,
                        stored_payload,
                        stored_digest,
                        lease_payload,
                        lease_payload_sha256,
                        decision_at,
                    ),
                )
                if cur.rowcount == 1:
                    self._audit(
                        action_id,
                        requester_id,
                        "execution_uncertain",
                        "lease expired; outcome unknown",
                    )
                else:
                    self._audit(
                        action_id,
                        requester_id,
                        "late_outcome_ignored",
                        f"{outcome} (lease or state changed)",
                    )
                self._conn.commit()
                return False

            cur = self._conn.execute(
                "UPDATE pending_actions SET status = ?, decision_at = ? "
                "WHERE id = ? AND status = ? AND requester_id = ? "
                "AND payload = ? AND payload_sha256 = ? "
                "AND lease_payload = ? AND lease_payload_sha256 = ? "
                "AND decision_at IS NOT NULL AND decision_at > ?",
                (
                    _OUTCOME_TO_STATUS[outcome],
                    now,
                    action_id,
                    STATUS_EXECUTING,
                    requester_id,
                    stored_payload,
                    stored_digest,
                    lease_payload,
                    lease_payload_sha256,
                    cutoff,
                ),
            )
            if cur.rowcount == 1:
                self._audit(
                    action_id,
                    requester_id,
                    _OUTCOME_AUDIT_EVENT[outcome],
                    detail,
                )
                self._conn.commit()
                return True

            # The conditional update lost a race or the lease/payload changed
            # after we read it.  Settle stale/tampered executing rows
            # conservatively, and never report success for a late result.
            fresh = self._conn.execute(
                "SELECT status, payload, payload_sha256, decision_at, "
                "lease_payload, lease_payload_sha256 "
                "FROM pending_actions WHERE id = ? AND requester_id = ?",
                (action_id, requester_id),
            ).fetchone()
            if fresh is not None and fresh[0] == STATUS_EXECUTING:
                (
                    _fresh_status,
                    fresh_payload,
                    fresh_digest,
                    fresh_decision_at,
                    fresh_lease_payload,
                    fresh_lease_sha,
                ) = fresh
                try:
                    fresh_payload_object = (
                        json.loads(fresh_payload) if fresh_payload else {}
                    )
                    fresh_payload_verified = bool(
                        str(fresh_digest or "").strip()
                    ) and str(fresh_digest).strip() == payload_digest(
                        fresh_payload_object
                    )
                    fresh_lease_object = json.loads(fresh_lease_payload)
                    fresh_lease_verified = (
                        str(fresh_lease_sha).strip()
                        == payload_digest(fresh_lease_object)
                        and str(fresh_lease_sha).strip() == str(fresh_digest).strip()
                        and fresh_lease_payload == fresh_payload
                    )
                except (json.JSONDecodeError, TypeError, ValueError):
                    fresh_payload_verified = False
                    fresh_lease_verified = False

                fresh_live = False
                if fresh_decision_at:
                    try:
                        fresh_dt = datetime.fromisoformat(str(fresh_decision_at))
                        if fresh_dt.tzinfo is None:
                            fresh_dt = fresh_dt.replace(tzinfo=timezone.utc)
                        fresh_live = fresh_dt > cutoff_dt
                    except (TypeError, ValueError):
                        fresh_live = False

                if not fresh_payload_verified or not fresh_lease_verified:
                    settle = self._conn.execute(
                        "UPDATE pending_actions SET status = ?, decision_at = ? "
                        "WHERE id = ? AND status = ? AND requester_id = ? "
                        "AND payload = ? AND payload_sha256 = ? "
                        "AND lease_payload = ? AND lease_payload_sha256 = ?",
                        (
                            STATUS_UNCERTAIN,
                            now,
                            action_id,
                            STATUS_EXECUTING,
                            requester_id,
                            fresh_payload,
                            fresh_digest,
                            fresh_lease_payload,
                            fresh_lease_sha,
                        ),
                    )
                    if settle.rowcount == 1:
                        self._audit(
                            action_id,
                            requester_id,
                            "execution_uncertain",
                            "payload mismatch at settlement; outcome unknown",
                        )
                elif not fresh_live:
                    settle = self._conn.execute(
                        "UPDATE pending_actions SET status = ?, decision_at = ? "
                        "WHERE id = ? AND status = ? AND requester_id = ? "
                        "AND payload = ? AND payload_sha256 = ? "
                        "AND lease_payload = ? AND lease_payload_sha256 = ? "
                        "AND decision_at IS ?",
                        (
                            STATUS_UNCERTAIN,
                            now,
                            action_id,
                            STATUS_EXECUTING,
                            requester_id,
                            fresh_payload,
                            fresh_digest,
                            fresh_lease_payload,
                            fresh_lease_sha,
                            fresh_decision_at,
                        ),
                    )
                    if settle.rowcount == 1:
                        self._audit(
                            action_id,
                            requester_id,
                            "execution_uncertain",
                            "lease expired; outcome unknown",
                        )
                else:
                    self._settle_execution_uncertain_locked(
                        action_id,
                        requester_id=requester_id,
                        detail=(
                            f"live settlement race rejected {outcome}: "
                            f"{str(detail).strip()}"
                        ),
                    )
            elif fresh is not None:
                self._audit(
                    action_id,
                    requester_id,
                    "late_outcome_ignored",
                    f"{outcome} (was {fresh[0]}): {detail}",
                )
            else:
                self._audit(
                    action_id,
                    requester_id,
                    "late_outcome_ignored",
                    f"{outcome} (lease missing)",
                )
            self._conn.commit()
            return False

    def complete_execution(
        self,
        action_id: str,
        *,
        requester_id: str,
        detail: str = "",
    ) -> bool:
        """Record a successful execution (side effect completed/verified)."""
        return self.finish_execution(
            action_id,
            requester_id=requester_id,
            outcome=OUTCOME_EXECUTED,
            detail=detail,
        )

    def fail_execution(
        self,
        action_id: str,
        *,
        requester_id: str,
        outcome: str = OUTCOME_UNCERTAIN,
        detail: str = "",
    ) -> bool:
        """Record a failed execution as a terminal state (never retried).

        The default outcome is ``uncertain``: unless the executor proved that
        nothing was dispatched (``not_executed``) or that the target reported
        an explicit failure (``failed``), the side effect may have happened.
        """
        if outcome not in (OUTCOME_NOT_EXECUTED, OUTCOME_FAILED):
            outcome = OUTCOME_UNCERTAIN
        return self.finish_execution(
            action_id,
            requester_id=requester_id,
            outcome=outcome,
            detail=detail,
        )

    def list_pending(
        self,
        requester_id: str = "",
        chat_id: str = "",
    ) -> List[PendingAction]:
        """Return all non-expired pending actions."""
        now = datetime.now(timezone.utc).isoformat()
        requester_id = str(requester_id or "").strip()
        chat_id = str(chat_id or "").strip()
        if not requester_id:
            return []
        if _is_disallowed_requester(requester_id):
            return []
        with self._lock:
            if chat_id:
                rows = self._conn.execute(
                    "SELECT id, action_type, description, payload, permission_key, "
                    "tier, status, created_at, expires_at, notification_sent, "
                    "decision_at, requester_id, chat_id "
                    "FROM pending_actions WHERE status = ? AND expires_at > ? "
                    "AND requester_id = ? AND chat_id = ? ORDER BY created_at",
                    (STATUS_PENDING, now, requester_id, chat_id),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT id, action_type, description, payload, permission_key, "
                    "tier, status, created_at, expires_at, notification_sent, "
                    "decision_at, requester_id, chat_id "
                    "FROM pending_actions WHERE status = ? AND expires_at > ? "
                    "AND requester_id = ? ORDER BY created_at",
                    (STATUS_PENDING, now, requester_id),
                ).fetchall()
        return [PendingAction.from_row(r) for r in rows]

    def list_approved(
        self,
        requester_id: str = "",
        chat_id: str = "",
    ) -> List[PendingAction]:
        """Return approved-but-not-yet-executed actions."""
        now = datetime.now(timezone.utc).isoformat()
        requester_id = str(requester_id or "").strip()
        chat_id = str(chat_id or "").strip()
        if not requester_id:
            return []
        if _is_disallowed_requester(requester_id):
            return []
        with self._lock:
            if chat_id:
                rows = self._conn.execute(
                    "SELECT id, action_type, description, payload, permission_key, "
                    "tier, status, created_at, expires_at, notification_sent, "
                    "decision_at, requester_id, chat_id "
                    "FROM pending_actions WHERE status = ? AND expires_at > ? "
                    "AND requester_id = ? AND chat_id = ? ORDER BY created_at",
                    (STATUS_APPROVED, now, requester_id, chat_id),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT id, action_type, description, payload, permission_key, "
                    "tier, status, created_at, expires_at, notification_sent, "
                    "decision_at, requester_id, chat_id "
                    "FROM pending_actions WHERE status = ? AND expires_at > ? "
                    "AND requester_id = ? ORDER BY created_at",
                    (STATUS_APPROVED, now, requester_id),
                ).fetchall()
        return [PendingAction.from_row(r) for r in rows]

    def update_status(
        self,
        action_id: str,
        status: str,
        *,
        notification_sent: Optional[bool] = None,
        requester_id: str,
    ) -> None:
        """Apply one *valid* state-machine transition (never a regression).

        Only transitions listed in ``ALLOWED_TRANSITIONS`` are applied, and a
        decision (approve/deny) still needs a live, unexpired pending action.
        Terminal states can never change, so this cannot be used to replay or
        re-open an executed/failed/uncertain action. Execution outcomes are
        recorded through :meth:`finish_execution` instead.
        """
        requester_id = str(requester_id or "").strip()
        if not requester_id or _is_disallowed_requester(requester_id):
            return
        action = self.get_action(action_id)
        if action is None or action.requester_id != requester_id:
            return
        if status not in ALLOWED_TRANSITIONS.get(action.status, frozenset()):
            return
        if status in (STATUS_APPROVED, STATUS_DENIED):
            self.claim_action(action_id, status, requester_id=requester_id)
            if notification_sent is not None:
                self.mark_notification_sent(
                    action_id, notification_sent, requester_id=requester_id
                )
            return
        if status == STATUS_EXPIRED:
            with self._lock:
                now = datetime.now(timezone.utc).isoformat()
                cur = self._conn.execute(
                    "UPDATE pending_actions SET status = ?, decision_at = ? "
                    "WHERE id = ? AND requester_id = ? AND status IN (?, ?)",
                    (
                        STATUS_EXPIRED,
                        now,
                        action_id,
                        requester_id,
                        STATUS_PENDING,
                        STATUS_APPROVED,
                    ),
                )
                if cur.rowcount == 1:
                    self._audit(action_id, requester_id, "expired", "closed manually")
                self._conn.commit()
            return
        # executing/executed/... must go through claim_action_for_execution /
        # finish_execution so the payload digest, lease and audit apply.
        return

    def mark_notification_sent(
        self,
        action_id: str,
        notification_sent: bool = True,
        *,
        requester_id: str,
    ) -> None:
        requester_id = str(requester_id or "").strip()
        if not requester_id or _is_disallowed_requester(requester_id):
            return
        action = self.get_action(action_id)
        if action is None or action.requester_id != requester_id:
            return
        """Update only notification metadata, never an approval status."""
        with self._lock:
            self._conn.execute(
                "UPDATE pending_actions SET notification_sent = ? "
                "WHERE id = ? AND requester_id = ?",
                (int(notification_sent), action_id, requester_id),
            )
            self._conn.commit()

    def expire_stale(self) -> int:
        """Expire past-TTL pending/approved actions; settle abandoned leases.

        An ``executing`` lease older than :data:`EXECUTION_LEASE_SECONDS` was
        abandoned (crash or hang). It becomes ``uncertain`` — not ``expired``
        and not retryable — because the side effect may have been applied.
        Returns the number of rows changed.
        """
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE pending_actions SET status = ? "
                "WHERE status IN (?, ?) AND expires_at <= ?",
                (
                    STATUS_EXPIRED,
                    STATUS_PENDING,
                    STATUS_APPROVED,
                    now,
                ),
            )
            interrupted = self._settle_abandoned_leases_locked()
            self._conn.commit()
            return cur.rowcount + len(interrupted)

    def _settle_abandoned_leases_locked(
        self, lease_seconds: int = EXECUTION_LEASE_SECONDS
    ) -> List[PendingAction]:
        now_dt = datetime.now(timezone.utc)
        cutoff_dt = now_dt - timedelta(seconds=lease_seconds)
        rows = self._conn.execute(
            "SELECT id, requester_id, payload, payload_sha256, "
            "lease_payload, lease_payload_sha256, decision_at "
            "FROM pending_actions WHERE status = ?",
            (STATUS_EXECUTING,),
        ).fetchall()
        settled: List[PendingAction] = []
        now = now_dt.isoformat()
        for (
            action_id,
            requester_id,
            stored_payload,
            stored_digest,
            lease_payload,
            lease_payload_sha256,
            decision_at,
        ) in rows:
            stale = True
            if decision_at:
                try:
                    lease_dt = datetime.fromisoformat(str(decision_at))
                    if lease_dt.tzinfo is None:
                        lease_dt = lease_dt.replace(tzinfo=timezone.utc)
                    stale = lease_dt <= cutoff_dt
                except (TypeError, ValueError):
                    stale = True
            if not stale:
                continue
            cur = self._conn.execute(
                "UPDATE pending_actions SET status = ?, decision_at = ? "
                "WHERE id = ? AND status = ? "
                "AND payload = ? AND payload_sha256 = ? "
                "AND lease_payload = ? AND lease_payload_sha256 = ? "
                "AND decision_at IS ?",
                (
                    STATUS_UNCERTAIN,
                    now,
                    action_id,
                    STATUS_EXECUTING,
                    stored_payload,
                    stored_digest,
                    lease_payload,
                    lease_payload_sha256,
                    decision_at,
                ),
            )
            if cur.rowcount == 1:
                self._audit(
                    action_id,
                    requester_id,
                    "execution_uncertain",
                    "lease abandoned (interrupted); outcome unknown",
                )
                action = self.get_action(action_id)
                if action is not None:
                    settled.append(action)
        return settled

    def recover_interrupted(
        self, lease_seconds: int = EXECUTION_LEASE_SECONDS
    ) -> List[PendingAction]:
        """Settle abandoned ``executing`` leases as ``uncertain`` (startup hook).

        Never retries anything. Returns the settled actions so callers can log
        or surface them; running it twice settles nothing the second time.
        """
        with self._lock:
            settled = self._settle_abandoned_leases_locked(lease_seconds)
            self._conn.commit()
            return settled

    def list_uncertain(
        self,
        requester_id: str = "",
        within_hours: int = 24,
        chat_id: str = "",
    ) -> List[PendingAction]:
        """Executions whose outcome is unknown and needs a human check."""
        requester_id = str(requester_id or "").strip()
        chat_id = str(chat_id or "").strip()
        if not requester_id or _is_disallowed_requester(requester_id):
            return []
        self.expire_stale()
        cutoff = (
            datetime.now(timezone.utc) - timedelta(hours=within_hours)
        ).isoformat()
        with self._lock:
            if chat_id:
                rows = self._conn.execute(
                    "SELECT id, action_type, description, payload, permission_key, "
                    "tier, status, created_at, expires_at, notification_sent, "
                    "decision_at, requester_id, chat_id "
                    "FROM pending_actions WHERE status = ? AND requester_id = ? "
                    "AND chat_id = ? AND decision_at >= ? ORDER BY decision_at",
                    (STATUS_UNCERTAIN, requester_id, chat_id, cutoff),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT id, action_type, description, payload, permission_key, "
                    "tier, status, created_at, expires_at, notification_sent, "
                    "decision_at, requester_id, chat_id "
                    "FROM pending_actions WHERE status = ? AND requester_id = ? "
                    "AND decision_at >= ? ORDER BY decision_at",
                    (STATUS_UNCERTAIN, requester_id, cutoff),
                ).fetchall()
        return [PendingAction.from_row(r) for r in rows]

    # -- Permission memory -----------------------------------------------------

    def get_permission(
        self,
        permission_key: str,
        requester_id: str = "",
    ) -> Optional[PermissionRule]:
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            return None
        if _is_disallowed_requester(requester_id):
            return None
        row = self._conn.execute(
            "SELECT permission_key, decision, times_approved, "
            "times_denied, last_updated, notes "
            "FROM requester_permission_memory "
            "WHERE requester_id = ? AND permission_key = ?",
            (requester_id, permission_key),
        ).fetchone()
        return PermissionRule.from_row(row) if row else None

    def set_permission(
        self,
        permission_key: str,
        decision: str,
        *,
        approved: bool = False,
        notes: str = "",
        requester_id: str = "",
    ) -> None:
        """Upsert a permission rule, incrementing the relevant counter."""
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            raise ValueError("requester_id is required for permission memory")
        if _is_disallowed_requester(requester_id):
            raise ValueError(
                "Shared or synthetic principals cannot store personal permission memory"
            )
        now = datetime.now(timezone.utc).isoformat()
        approved_increment = 1 if approved else 0
        denied_increment = 0 if approved else 1
        with self._lock:
            self._conn.execute(
                "INSERT INTO requester_permission_memory "
                "(requester_id, permission_key, decision, "
                "times_approved, times_denied, last_updated, notes) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(requester_id, permission_key) "
                "DO UPDATE SET "
                "decision=excluded.decision, "
                "times_approved="
                "requester_permission_memory.times_approved"
                "+excluded.times_approved, "
                "times_denied="
                "requester_permission_memory.times_denied"
                "+excluded.times_denied, "
                "last_updated=excluded.last_updated, "
                "notes=CASE WHEN excluded.notes='' "
                "THEN requester_permission_memory.notes "
                "ELSE excluded.notes END",
                (
                    requester_id,
                    permission_key,
                    decision,
                    approved_increment,
                    denied_increment,
                    now,
                    notes,
                ),
            )
            self._conn.commit()

    def clear_permission(
        self,
        permission_key: str,
        requester_id: str = "",
    ) -> None:
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            raise ValueError("requester_id is required for permission memory")
        if _is_disallowed_requester(requester_id):
            raise ValueError(
                "Shared or synthetic principals cannot clear personal permission memory"
            )
        self._conn.execute(
            "DELETE FROM requester_permission_memory "
            "WHERE requester_id = ? AND permission_key = ?",
            (requester_id, permission_key),
        )
        self._conn.commit()

    def list_permissions(self, requester_id: str = "") -> List[PermissionRule]:
        requester_id = str(requester_id or "").strip()
        if not requester_id or _is_disallowed_requester(requester_id):
            return []
        rows = self._conn.execute(
            "SELECT permission_key, decision, times_approved, times_denied, "
            "last_updated, notes FROM requester_permission_memory "
            "WHERE requester_id = ? ORDER BY last_updated DESC",
            (requester_id,),
        ).fetchall()
        return [PermissionRule.from_row(r) for r in rows]

    def get_seen_ids(self, requester_id: str = "") -> set:
        """Return all doc_ids and message_ids previously queued (any status).

        Used by ``ProactiveAgent`` to skip items it has already proposed so
        they don't resurface on every run while still unread/unanswered.
        """
        seen: set = set()
        requester_id = str(requester_id or "").strip()
        if not requester_id or _is_disallowed_requester(requester_id):
            return seen
        rows = self._conn.execute(
            "SELECT payload FROM pending_actions WHERE requester_id = ?",
            (requester_id,),
        ).fetchall()
        for (payload_json,) in rows:
            try:
                payload = json.loads(payload_json) if payload_json else {}
            except json.JSONDecodeError:
                continue
            doc_id = payload.get("doc_id", "")
            if doc_id:
                seen.add(doc_id)
            msg_id = payload.get("message_id", "")
            if msg_id:
                seen.add(f"gmail:{msg_id}")
        return seen

    def close(self) -> None:
        self._conn.close()


__all__ = [
    "ApprovalStore",
    "PendingAction",
    "PermissionRule",
    "DECISION_ALWAYS_APPROVE",
    "DECISION_ALWAYS_DENY",
    "DECISION_ASK",
    "STATUS_PENDING",
    "STATUS_APPROVED",
    "STATUS_EXECUTING",
    "STATUS_DENIED",
    "STATUS_EXPIRED",
    "STATUS_EXECUTED",
    "STATUS_NOT_EXECUTED",
    "STATUS_FAILED",
    "STATUS_UNCERTAIN",
    "OUTCOME_EXECUTED",
    "OUTCOME_NOT_EXECUTED",
    "OUTCOME_FAILED",
    "OUTCOME_UNCERTAIN",
    "ALLOWED_TRANSITIONS",
    "TERMINAL_STATUSES",
    "EXECUTION_LEASE_SECONDS",
    "TIER_TRIVIAL",
    "TIER_LOW",
    "TIER_MEDIUM",
    "TIER_HIGH",
]
