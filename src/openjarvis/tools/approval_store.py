"""ApprovalStore — SQLite-backed store for proactive agent action approvals.

Two tables:
- ``pending_actions``: actions proposed by the proactive agent awaiting user decision
- ``permission_memory``: remembered user decisions keyed by action pattern

Permission key format: ``"{action_type}:{fingerprint}"``
e.g. ``"email_delete:domain:noreply.github.com"``
     ``"sms_draft_reply:contact:+15551234567"``
"""

from __future__ import annotations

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

# Tiers govern default ask behavior
TIER_TRIVIAL = "trivial"  # Execute immediately, no ask
TIER_LOW = "low"  # Ask once, then remember
TIER_MEDIUM = "medium"  # Ask each time unless remembered
TIER_HIGH = "high"  # Always ask, never auto-remember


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
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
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
                requester_id TEXT NOT NULL DEFAULT ''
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

    # -- Pending actions -------------------------------------------------------

    def queue_action(
        self,
        action_type: str,
        description: str,
        payload: Dict[str, Any],
        permission_key: str,
        tier: str,
        ttl_hours: int = 24,
        requester_id: str = "",
    ) -> PendingAction:
        """Create and persist a new pending action."""
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            requester_id = "rest:local"
        if _is_disallowed_requester(requester_id):
            raise ValueError(
                "Shared or synthetic principals cannot queue personal approvals"
            )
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
            expires_at=(now + timedelta(hours=ttl_hours)).isoformat(),
            requester_id=requester_id,
        )
        self._conn.execute(
            """
            INSERT OR REPLACE INTO pending_actions
                (id, action_type, description, payload, permission_key,
                 tier, status, created_at, expires_at, notification_sent,
                 decision_at, requester_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            ),
        )
        self._conn.commit()
        return action

    def get_action(self, action_id: str) -> Optional[PendingAction]:
        row = self._conn.execute(
            "SELECT id, action_type, description, payload, permission_key, "
            "tier, status, created_at, expires_at, notification_sent, "
            "decision_at, requester_id "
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
    ) -> bool:
        """Atomically claim a live pending action for one decision."""
        if status not in (STATUS_APPROVED, STATUS_DENIED):
            return False
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            return False
        if _is_disallowed_requester(requester_id):
            return False
        with self._lock:
            action = self.get_action(action_id)
            if (
                action is None
                or not action.requester_id
                or action.requester_id != requester_id
            ):
                return False
            now = datetime.now(timezone.utc).isoformat()
            self._conn.execute(
                "UPDATE pending_actions SET status = ?, decision_at = ? "
                "WHERE id = ? AND status = ? AND expires_at <= ?",
                (STATUS_EXPIRED, now, action_id, STATUS_PENDING, now),
            )
            cur = self._conn.execute(
                "UPDATE pending_actions SET status = ?, decision_at = ? "
                "WHERE id = ? AND status = ? AND expires_at > ?",
                (status, now, action_id, STATUS_PENDING, now),
            )
            self._conn.commit()
            return cur.rowcount == 1

    def claim_for_execution(
        self,
        action_id: str,
        *,
        requester_id: str = "",
    ) -> bool:
        """Atomically move one approved action to executing before side effects."""
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            return False
        if _is_disallowed_requester(requester_id):
            return False
        with self._lock:
            action = self.get_action(action_id)
            if (
                action is None
                or not action.requester_id
                or action.requester_id != requester_id
            ):
                return False
            now = datetime.now(timezone.utc).isoformat()
            cur = self._conn.execute(
                "UPDATE pending_actions SET status = ?, decision_at = ? "
                "WHERE id = ? AND status = ? AND expires_at > ?",
                (STATUS_EXECUTING, now, action_id, STATUS_APPROVED, now),
            )
            self._conn.commit()
            return cur.rowcount == 1

    def complete_execution(
        self,
        action_id: str,
        *,
        requester_id: str,
    ) -> bool:
        """Complete an executing lease after the side effect succeeded."""
        requester_id = str(requester_id or "").strip()
        if not requester_id or _is_disallowed_requester(requester_id):
            return False
        with self._lock:
            action = self.get_action(action_id)
            if (
                action is None
                or action.requester_id != requester_id
                or action.status != STATUS_EXECUTING
            ):
                return False
            now = datetime.now(timezone.utc).isoformat()
            cur = self._conn.execute(
                "UPDATE pending_actions SET status = ?, decision_at = ? "
                "WHERE id = ? AND status = ? AND requester_id = ?",
                (
                    STATUS_EXECUTED,
                    now,
                    action_id,
                    STATUS_EXECUTING,
                    requester_id,
                ),
            )
            self._conn.commit()
            return cur.rowcount == 1

    def fail_execution(
        self,
        action_id: str,
        *,
        requester_id: str,
    ) -> bool:
        """Restore a live executing lease to pending for retry or expire it."""
        requester_id = str(requester_id or "").strip()
        if not requester_id or _is_disallowed_requester(requester_id):
            return False
        with self._lock:
            action = self.get_action(action_id)
            if (
                action is None
                or action.requester_id != requester_id
                or action.status != STATUS_EXECUTING
            ):
                return False
            now = datetime.now(timezone.utc).isoformat()
            cur = self._conn.execute(
                "UPDATE pending_actions SET status = ?, decision_at = NULL "
                "WHERE id = ? AND status = ? AND requester_id = ? AND expires_at > ?",
                (
                    STATUS_PENDING,
                    action_id,
                    STATUS_EXECUTING,
                    requester_id,
                    now,
                ),
            )
            if cur.rowcount == 0:
                expired_cur = self._conn.execute(
                    "UPDATE pending_actions SET status = ?, decision_at = ? "
                    "WHERE id = ? AND status = ? AND requester_id = ?",
                    (
                        STATUS_EXPIRED,
                        now,
                        action_id,
                        STATUS_EXECUTING,
                        requester_id,
                    ),
                )
                expired_rowcount = expired_cur.rowcount
            else:
                expired_rowcount = 0
            self._conn.commit()
            return cur.rowcount == 1 or expired_rowcount == 1

    def list_pending(self, requester_id: str = "") -> List[PendingAction]:
        """Return all non-expired pending actions."""
        now = datetime.now(timezone.utc).isoformat()
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            return []
        if _is_disallowed_requester(requester_id):
            return []
        if requester_id:
            rows = self._conn.execute(
                "SELECT id, action_type, description, payload, permission_key, "
                "tier, status, created_at, expires_at, notification_sent, "
                "decision_at, requester_id "
                "FROM pending_actions WHERE status = ? AND expires_at > ? "
                "AND requester_id = ? ORDER BY created_at",
                (STATUS_PENDING, now, requester_id),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT id, action_type, description, payload, permission_key, "
                "tier, status, created_at, expires_at, notification_sent, "
                "decision_at, requester_id "
                "FROM pending_actions WHERE status = ? AND expires_at > ? "
                "ORDER BY created_at",
                (STATUS_PENDING, now),
            ).fetchall()
        return [PendingAction.from_row(r) for r in rows]

    def list_approved(self, requester_id: str = "") -> List[PendingAction]:
        """Return approved-but-not-yet-executed actions."""
        now = datetime.now(timezone.utc).isoformat()
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            return []
        if _is_disallowed_requester(requester_id):
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, action_type, description, payload, permission_key, "
                "tier, status, created_at, expires_at, notification_sent, "
                "decision_at, requester_id "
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
        requester_id = str(requester_id or "").strip()
        if not requester_id or _is_disallowed_requester(requester_id):
            return
        action = self.get_action(action_id)
        if action is None or action.requester_id != requester_id:
            return
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            if notification_sent is not None:
                self._conn.execute(
                    "UPDATE pending_actions SET status = ?, decision_at = ?, "
                    "notification_sent = ? WHERE id = ? AND requester_id = ?",
                    (
                        status,
                        now,
                        int(notification_sent),
                        action_id,
                        requester_id,
                    ),
                )
            else:
                self._conn.execute(
                    "UPDATE pending_actions SET status = ?, decision_at = ? "
                    "WHERE id = ? AND requester_id = ?",
                    (status, now, action_id, requester_id),
                )
            self._conn.commit()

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
        """Mark past-TTL pending actions as expired. Returns count."""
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
            lease_cutoff = (
                datetime.now(timezone.utc) - timedelta(minutes=5)
            ).isoformat()
            lease_cur = self._conn.execute(
                "UPDATE pending_actions SET status = ? "
                "WHERE status = ? AND decision_at <= ?",
                (STATUS_EXPIRED, STATUS_EXECUTING, lease_cutoff),
            )
            self._conn.commit()
            return cur.rowcount + lease_cur.rowcount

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
    "TIER_TRIVIAL",
    "TIER_LOW",
    "TIER_MEDIUM",
    "TIER_HIGH",
]
