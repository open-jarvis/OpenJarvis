"""Session management — cross-channel persistent sessions.

Supports consolidation and decay.
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from openjarvis.core.config import DEFAULT_CONFIG_DIR
from openjarvis.tools.request_context import is_synthetic_principal


@dataclass(slots=True)
class SessionIdentity:
    """Canonical user identity across channels."""

    user_id: str
    display_name: str = ""
    # channel_type -> channel_user_id
    channel_ids: Dict[str, str] = field(
        default_factory=dict,
    )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "user_id": self.user_id,
            "display_name": self.display_name,
            "channel_ids": dict(self.channel_ids),
        }


@dataclass(slots=True)
class SessionMessage:
    """A single message within a session."""

    role: str  # "user" | "assistant" | "system"
    content: str
    channel: str = ""
    timestamp: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "role": self.role,
            "content": self.content,
            "channel": self.channel,
            "timestamp": self.timestamp,
            "metadata": dict(self.metadata),
        }


@dataclass
class Session:
    """A conversation session with cross-channel message history."""

    session_id: str = ""
    identity: Optional[SessionIdentity] = None
    messages: List[SessionMessage] = field(default_factory=list)
    created_at: float = 0.0
    last_activity: float = 0.0
    metadata: Dict[str, Any] = field(default_factory=dict)

    def add_message(self, role: str, content: str, *, channel: str = "") -> None:
        self.messages.append(
            SessionMessage(
                role=role,
                content=content,
                channel=channel,
                timestamp=time.time(),
            )
        )
        self.last_activity = time.time()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "identity": self.identity.to_dict() if self.identity else None,
            "messages": [message.to_dict() for message in self.messages],
            "created_at": self.created_at,
            "last_activity": self.last_activity,
            "metadata": dict(self.metadata),
        }


def _db_locked(method):
    """Serialize operations on the connection shared by channel callbacks."""

    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._db_lock:
            return method(self, *args, **kwargs)

    return wrapped


class SessionStore:
    """SQLite-backed session persistence with consolidation and decay."""

    def __init__(
        self,
        db_path: Union[str, Path] = DEFAULT_CONFIG_DIR / "sessions.db",
        *,
        max_age_hours: float = 24.0,
        consolidation_threshold: int = 100,
    ) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db_lock = threading.RLock()
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._max_age_hours = max_age_hours
        self._consolidation_threshold = consolidation_threshold
        self._create_tables()

    def _create_tables(self) -> None:
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS sessions (
                session_id    TEXT PRIMARY KEY,
                user_id       TEXT,
                owner_id      TEXT,
                display_name  TEXT DEFAULT '',
                channel_ids   TEXT DEFAULT '{}',
                created_at    REAL,
                last_activity REAL,
                metadata      TEXT DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS session_messages (
                id         INTEGER PRIMARY KEY,
                session_id TEXT NOT NULL,
                role       TEXT NOT NULL,
                content    TEXT NOT NULL,
                channel    TEXT DEFAULT '',
                timestamp  REAL,
                metadata   TEXT DEFAULT '{}',
                FOREIGN KEY (session_id) REFERENCES sessions(session_id)
            );
            CREATE INDEX IF NOT EXISTS idx_messages_session
                ON session_messages(session_id);
            CREATE INDEX IF NOT EXISTS idx_sessions_user
                ON sessions(user_id);
        """)
        session_columns = {
            row[1] for row in self._conn.execute("PRAGMA table_info(sessions)")
        }
        if "owner_id" not in session_columns:
            self._conn.execute("ALTER TABLE sessions ADD COLUMN owner_id TEXT")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sessions_owner ON sessions(owner_id)"
        )
        self._conn.commit()

    @_db_locked
    def get_or_create(
        self,
        user_id: str,
        *,
        channel: str = "",
        channel_user_id: str = "",
        display_name: str = "",
        owner_id: str = "",
    ) -> Session:
        """Get existing session for user or create a new one."""
        user_id = str(user_id or "").strip()
        owner_id = str(owner_id or "").strip() or user_id
        if not user_id:
            raise ValueError("Session user_id is required")
        try:
            from openjarvis.tools.request_context import (
                is_shared_personal_principal,
            )

            if is_shared_personal_principal(owner_id):
                raise PermissionError(
                    "Shared or synthetic principals cannot own personal sessions"
                )
        except PermissionError:
            raise
        except Exception:
            pass
        if owner_id.startswith("rest:key:"):
            raise PermissionError(
                "Shared API-key principals cannot own personal sessions"
            )
        try:
            from openjarvis.tools.request_context import is_synthetic_principal

            if is_synthetic_principal(owner_id):
                raise PermissionError(
                    "Synthetic principals cannot own personal sessions"
                )
        except PermissionError:
            raise
        except Exception:
            pass
        row = self._conn.execute(
            "SELECT session_id, user_id, display_name,"
            " channel_ids, created_at, last_activity,"
            " metadata, owner_id "
            "FROM sessions WHERE user_id = ? AND owner_id = ?"
            " ORDER BY last_activity DESC LIMIT 1",
            (user_id, owner_id),
        ).fetchone()
        if row is None:
            # One-time migration: claim only ownerless legacy rows for the
            # matching owner/request pair.  An ownerless row is never
            # reassigned to a second, different principal.
            if owner_id == user_id:
                ownerless = self._conn.execute(
                    "SELECT session_id, metadata "
                    "FROM sessions "
                    "WHERE user_id = ? "
                    "AND (owner_id IS NULL OR TRIM(owner_id) = '') "
                    "ORDER BY last_activity DESC LIMIT 1",
                    (user_id,),
                ).fetchone()
                if ownerless is not None:
                    session_id = str(ownerless["session_id"] or "").strip()
                    if session_id:
                        metadata = {}
                        try:
                            metadata = (
                                json.loads(ownerless["metadata"])
                                if ownerless["metadata"]
                                else {}
                            )
                        except Exception:
                            metadata = {}
                        metadata["_openjarvis_owner_id"] = owner_id
                        self._conn.execute(
                            "UPDATE sessions "
                            "SET owner_id = ?, metadata = ?, last_activity = ? "
                            "WHERE session_id = ? "
                            "AND (owner_id IS NULL OR TRIM(owner_id) = '')",
                            (
                                owner_id,
                                json.dumps(metadata),
                                time.time(),
                                session_id,
                            ),
                        )
                        self._conn.commit()
                        row = self._conn.execute(
                            "SELECT session_id, user_id, display_name,"
                            " channel_ids, created_at, last_activity,"
                            " metadata, owner_id "
                            "FROM sessions WHERE session_id = ?",
                            (session_id,),
                        ).fetchone()

        if row:
            session_id = row[0]
            # Check age
            age_hours = (time.time() - (row[5] or 0)) / 3600
            if age_hours > self._max_age_hours:
                # Session expired, create new
                return self._create_session(
                    user_id,
                    channel,
                    channel_user_id,
                    display_name,
                    owner_id,
                )

            channel_ids = json.loads(row[3]) if row[3] else {}
            if channel and channel_user_id:
                channel_ids[channel] = channel_user_id
                self._conn.execute(
                    "UPDATE sessions SET channel_ids = ?,"
                    " last_activity = ?"
                    " WHERE session_id = ?",
                    (json.dumps(channel_ids), time.time(), session_id),
                )
                self._conn.commit()

            # Load messages
            messages = self._load_messages(session_id)
            metadata = json.loads(row[6]) if row[6] else {}
            owner_id = str(row[7] or "").strip()
            if owner_id:
                metadata["_openjarvis_owner_id"] = owner_id

            return Session(
                session_id=session_id,
                identity=SessionIdentity(
                    user_id=row[1],
                    display_name=row[2] or display_name,
                    channel_ids=channel_ids,
                ),
                messages=messages,
                created_at=row[4] or 0.0,
                last_activity=row[5] or 0.0,
                metadata=metadata,
            )

        return self._create_session(
            user_id,
            channel,
            channel_user_id,
            display_name,
            owner_id,
        )

    def _create_session(
        self,
        user_id: str,
        channel: str,
        channel_user_id: str,
        display_name: str,
        owner_id: str = "",
    ) -> Session:
        session_id = uuid.uuid4().hex[:16]
        now = time.time()
        owner_id = str(owner_id or "").strip() or user_id
        if not owner_id or owner_id.startswith("rest:key:"):
            raise PermissionError(
                "Shared API-key principals cannot own personal sessions"
            )
        try:
            from openjarvis.tools.request_context import (
                is_shared_personal_principal,
            )

            if is_shared_personal_principal(owner_id):
                raise PermissionError(
                    "Shared or synthetic principals cannot own personal sessions"
                )
        except PermissionError:
            raise
        except Exception:
            pass
        try:
            from openjarvis.tools.request_context import is_synthetic_principal

            if is_synthetic_principal(owner_id):
                raise PermissionError(
                    "Synthetic principals cannot own personal sessions"
                )
        except PermissionError:
            raise
        except Exception:
            pass
        channel_ids = {channel: channel_user_id} if channel and channel_user_id else {}
        self._conn.execute(
            "INSERT INTO sessions (session_id, user_id, owner_id,"
            " display_name, channel_ids,"
            " created_at, last_activity, metadata) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                session_id,
                user_id,
                owner_id,
                display_name,
                json.dumps(channel_ids),
                now,
                now,
                json.dumps({"_openjarvis_owner_id": owner_id}),
            ),
        )
        self._conn.commit()
        return Session(
            session_id=session_id,
            identity=SessionIdentity(
                user_id=user_id,
                display_name=display_name,
                channel_ids=channel_ids,
            ),
            created_at=now,
            last_activity=now,
            metadata={"_openjarvis_owner_id": owner_id},
        )

    @_db_locked
    def save_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        channel: str = "",
        metadata: Optional[Dict[str, Any]] = None,
        requester_id: str = "",
        owner_id: str = "",
    ) -> None:
        """Persist a message to a session."""
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip()
        if requester_id or owner_id:
            session_row = self._conn.execute(
                "SELECT owner_id, metadata FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if session_row is None:
                raise PermissionError("Session not found")
            session_owner_id = str(session_row[0] or "").strip()
            if not session_owner_id:
                try:
                    metadata_row = json.loads(session_row[1]) if session_row[1] else {}
                    session_owner_id = str(
                        metadata_row.get("_openjarvis_owner_id", "") or ""
                    ).strip()
                except Exception:
                    session_owner_id = ""
            if owner_id and owner_id != session_owner_id:
                raise PermissionError("Session owner does not match requester")
            if requester_id:
                if not session_owner_id or not self.is_authorized_for_requester(
                    self.get(session_id),
                    requester_id,
                ):
                    raise PermissionError("Session owner does not match requester")
        self._conn.execute(
            "INSERT INTO session_messages"
            " (session_id, role, content,"
            " channel, timestamp, metadata) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                session_id,
                role,
                content,
                channel,
                time.time(),
                json.dumps(metadata or {}),
            ),
        )
        self._conn.execute(
            "UPDATE sessions SET last_activity = ? WHERE session_id = ?",
            (time.time(), session_id),
        )
        self._conn.commit()

        # Check if consolidation is needed
        count = self._conn.execute(
            "SELECT COUNT(*) FROM session_messages WHERE session_id = ?",
            (session_id,),
        ).fetchone()[0]
        if count > self._consolidation_threshold:
            self._consolidate(session_id, threshold=self._consolidation_threshold)

    @_db_locked
    def consolidate(self, session_id: str) -> None:
        """Consolidate old messages: summarize oldest half, keep recent half."""
        self._consolidate(session_id, threshold=self._consolidation_threshold // 2)

    def _consolidate(self, session_id: str, *, threshold: int) -> None:
        with self._conn:
            # Reserve the writer slot before reading IDs so a separate store
            # cannot consolidate the same rows between selection and deletion.
            self._conn.execute("BEGIN IMMEDIATE")
            rows = self._conn.execute(
                "SELECT id, role, content, COALESCE(timestamp, 0) "
                "FROM session_messages WHERE session_id = ? "
                "ORDER BY COALESCE(timestamp, 0) ASC, id ASC",
                (session_id,),
            ).fetchall()
            if len(rows) <= threshold or len(rows) < 2:
                return

            split = len(rows) // 2
            old_rows = rows[:split]
            summary_parts = [
                f"[{role}] {content[:100]}" for _, role, content, _ in old_rows[:10]
            ]
            summary = "Session history summary:\n" + "\n".join(summary_parts)

            self._conn.executemany(
                "DELETE FROM session_messages WHERE id = ?",
                ((row[0],) for row in old_rows),
            )
            # Keep the summary before the first retained message even if the
            # oldest and retained rows have the same recorded timestamp.
            summary_ts = min(old_rows[0][3], math.nextafter(rows[split][3], -math.inf))
            self._conn.execute(
                "INSERT INTO session_messages"
                " (session_id, role, content, channel, timestamp)"
                " VALUES (?, 'system', ?, '', ?)",
                (session_id, summary, summary_ts),
            )

    @_db_locked
    def decay(self, max_age_hours: Optional[float] = None) -> int:
        """Remove sessions older than max_age_hours. Returns count removed."""
        age = max_age_hours or self._max_age_hours
        cutoff = time.time() - (age * 3600)
        cur = self._conn.execute(
            "SELECT session_id FROM sessions WHERE last_activity < ?",
            (cutoff,),
        )
        session_ids = [row[0] for row in cur.fetchall()]
        for sid in session_ids:
            self._conn.execute(
                "DELETE FROM session_messages WHERE session_id = ?",
                (sid,),
            )
            self._conn.execute(
                "DELETE FROM sessions WHERE session_id = ?",
                (sid,),
            )
        self._conn.commit()
        return len(session_ids)

    @_db_locked
    def link_channel(
        self,
        session_id: str,
        channel: str,
        channel_user_id: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
    ) -> None:
        """Link a channel identity to an existing session."""
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip()
        if owner_id:
            session = self.get(session_id, owner_id=owner_id)
            if session is None:
                raise PermissionError("Session not found")
            session_owner = str(
                session.metadata.get("_openjarvis_owner_id", "") or ""
            ).strip()
            if not session_owner or session_owner != owner_id:
                raise PermissionError("Session owner does not match requester")
        if requester_id:
            session = self.get(session_id)
            if session is None or not self.is_authorized_for_requester(
                session,
                requester_id,
            ):
                raise PermissionError("Session owner does not match requester")
        row = self._conn.execute(
            "SELECT channel_ids FROM sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if row:
            channel_ids = json.loads(row[0]) if row[0] else {}
            channel_ids[channel] = channel_user_id
            self._conn.execute(
                "UPDATE sessions SET channel_ids = ? WHERE session_id = ?",
                (json.dumps(channel_ids), session_id),
            )
            self._conn.commit()

    @_db_locked
    def list_sessions(
        self,
        *,
        active_only: bool = True,
        limit: int = 50,
        offset: int = 0,
        requester_id: str = "",
        owner_id: str = "",
    ) -> List[Session]:
        """List sessions, optionally filtering to active only."""
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip()
        try:
            from openjarvis.tools.request_context import (
                is_shared_personal_principal,
            )

            if (requester_id and is_shared_personal_principal(requester_id)) or (
                owner_id and is_shared_personal_principal(owner_id)
            ):
                return []
        except Exception:
            if requester_id.startswith("rest:key:") or owner_id.startswith("rest:key:"):
                return []
        offset = max(0, int(offset))
        limit = max(0, int(limit))
        if limit == 0:
            return []
        sql = (
            "SELECT session_id, user_id, display_name,"
            " channel_ids, created_at, last_activity,"
            " metadata, owner_id FROM sessions"
        )
        params: list = []
        conditions: list[str] = []
        if active_only:
            cutoff = time.time() - (self._max_age_hours * 3600)
            conditions.append("last_activity >= ?")
            params.append(cutoff)
        if owner_id:
            conditions.append("owner_id = ?")
            params.append(owner_id)
        if requester_id:
            conditions.append(
                "(owner_id = ? "
                "OR ((json_extract(metadata, '$._openjarvis_shared') = 1 "
                "OR json_extract(metadata, '$.shared') = 1 "
                "OR json_extract(metadata, '$.is_shared') = 1 "
                "OR json_extract(metadata, '$.shared_with') IS NOT NULL "
                "OR json_extract(metadata, '$.authorized_requesters') IS NOT NULL "
                "OR json_extract(metadata, "
                "'$._openjarvis_authorized_requesters') IS NOT NULL) "
                "AND EXISTS ("
                "SELECT 1 FROM json_each("
                "CASE "
                "WHEN json_extract(metadata, '$._openjarvis_authorized_requesters') "
                "IS NOT NULL THEN json_extract(metadata, "
                "'$._openjarvis_authorized_requesters') "
                "WHEN json_extract(metadata, '$.authorized_requesters') "
                "IS NOT NULL THEN json_extract(metadata, "
                "'$.authorized_requesters') "
                "ELSE '[]' END"
                ") WHERE value = ?)))"
            )
            params.extend([requester_id, requester_id])
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        sql += " ORDER BY last_activity DESC LIMIT ? OFFSET ?"
        params.append(limit)
        params.append(offset)

        rows = self._conn.execute(sql, params).fetchall()
        sessions = []
        for row in rows:
            metadata = json.loads(row[6]) if row[6] else {}
            owner_id = str(row[7] or "").strip()
            if owner_id:
                metadata["_openjarvis_owner_id"] = owner_id
            sessions.append(
                Session(
                    session_id=row[0],
                    identity=SessionIdentity(
                        user_id=row[1],
                        display_name=row[2] or "",
                        channel_ids=json.loads(row[3]) if row[3] else {},
                    ),
                    created_at=row[4] or 0.0,
                    last_activity=row[5] or 0.0,
                    metadata=metadata,
                )
            )
        return sessions

    @_db_locked
    def get(
        self,
        session_id: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
    ) -> Optional[Session]:
        """Get one session and load its message history."""
        requested_owner_id = str(owner_id or "").strip()
        row = self._conn.execute(
            "SELECT session_id, user_id, display_name,"
            " channel_ids, created_at, last_activity,"
            " metadata, owner_id FROM sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if row is None:
            return None
        metadata = json.loads(row[6]) if row[6] else {}
        owner_id = str(row[7] or "").strip()
        if owner_id:
            metadata["_openjarvis_owner_id"] = owner_id
        session = Session(
            session_id=row[0],
            identity=SessionIdentity(
                user_id=row[1],
                display_name=row[2] or "",
                channel_ids=json.loads(row[3]) if row[3] else {},
            ),
            messages=self._load_messages(row[0]),
            created_at=row[4] or 0.0,
            last_activity=row[5] or 0.0,
            metadata=metadata,
        )
        requester_id = str(requester_id or "").strip()
        owner_id = str(row[7] or "").strip()
        if requested_owner_id:
            session_owner = str(
                session.metadata.get("_openjarvis_owner_id", "") or ""
            ).strip()
            if not session_owner or session_owner != requested_owner_id:
                return None
        if requester_id:
            if not self.is_authorized_for_requester(session, requester_id):
                return None
        return session

    def recent(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        requester_id: str = "",
        owner_id: str = "",
    ) -> List[Session]:
        """Compatibility alias for API and channel consumers."""
        return self.list_sessions(
            active_only=False,
            limit=limit,
            offset=offset,
            requester_id=requester_id,
            owner_id=owner_id,
        )

    @_db_locked
    def set_metadata(
        self,
        session_id: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Merge explicit metadata for a persisted session."""
        row = self._conn.execute(
            "SELECT metadata FROM sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if row is None:
            return False
        current = json.loads(row[0]) if row[0] else {}
        current.update(dict(metadata or {}))
        cursor = self._conn.execute(
            "UPDATE sessions SET metadata = ?, last_activity = ? WHERE session_id = ?",
            (json.dumps(current), time.time(), session_id),
        )
        self._conn.commit()
        return cursor.rowcount == 1

    @_db_locked
    def share_with(
        self,
        session_id: str,
        requester_ids: List[str] | tuple[str, ...] | set[str],
    ) -> bool:
        """Explicitly authorize a session for additional requester principals."""
        authorized_set = set()
        for requester_id in requester_ids:
            principal = str(requester_id or "").strip()
            if not principal or principal.startswith("rest:key:"):
                continue
            if is_synthetic_principal(principal):
                continue
            authorized_set.add(principal)
        authorized = sorted(authorized_set)
        if not authorized:
            return False
        return self.set_metadata(
            session_id,
            {
                "_openjarvis_shared": True,
                "_openjarvis_authorized_requesters": authorized,
            },
        )

    @staticmethod
    def is_authorized_for_requester(
        session: Session,
        requester_id: str,
    ) -> bool:
        """Return whether a requester owns or explicitly shares a session."""
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            return False
        try:
            from openjarvis.tools.request_context import (
                is_shared_personal_principal,
            )

            if is_shared_personal_principal(requester_id):
                return False
        except Exception:
            if requester_id.startswith("rest:key:") or is_synthetic_principal(
                requester_id
            ):
                return False
        metadata = dict(session.metadata or {})
        owner_id = str(metadata.get("_openjarvis_owner_id", "") or "").strip()
        if not owner_id:
            owner_id = str(metadata.get("owner_id", "") or "").strip()
        if owner_id and owner_id == requester_id:
            return True

        authorized: List[str] = []
        for key in (
            "_openjarvis_authorized_requesters",
            "authorized_requesters",
            "shared_with",
        ):
            value = metadata.get(key)
            if isinstance(value, (list, tuple, set)):
                authorized.extend(str(item or "").strip() for item in value)
            elif isinstance(value, str) and value.strip():
                authorized.extend(
                    item.strip() for item in value.split(",") if item.strip()
                )

        explicitly_shared = bool(
            metadata.get("_openjarvis_shared")
            or metadata.get("shared")
            or metadata.get("is_shared")
        )
        if not explicitly_shared:
            explicitly_shared = bool(
                metadata.get("shared_with")
                or metadata.get("authorized_requesters")
                or metadata.get("_openjarvis_authorized_requesters")
            )
        return explicitly_shared and requester_id in authorized

    def list_for_requester(
        self,
        requester_id: str,
        *,
        active_only: bool = False,
        limit: int = 50,
        offset: int = 0,
        owner_id: str = "",
    ) -> List[Session]:
        """List sessions owned by or explicitly shared with a requester."""
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            return []
        try:
            from openjarvis.tools.request_context import (
                is_shared_personal_principal,
            )

            if is_shared_personal_principal(requester_id):
                return []
        except Exception:
            if requester_id.startswith("rest:key:") or is_synthetic_principal(
                requester_id
            ):
                return []
        sessions = self.list_sessions(
            active_only=active_only,
            limit=limit,
            offset=offset,
            requester_id=requester_id,
            owner_id=owner_id,
        )
        return sessions

    def get_for_requester(
        self,
        session_id: str,
        requester_id: str,
        *,
        owner_id: str = "",
    ) -> Optional[Session]:
        """Get a session only when the requester owns or is explicitly shared."""
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            return None
        try:
            from openjarvis.tools.request_context import (
                is_shared_personal_principal,
            )

            if is_shared_personal_principal(requester_id):
                return None
        except Exception:
            if requester_id.startswith("rest:key:") or is_synthetic_principal(
                requester_id
            ):
                return None
        session = self.get(session_id, owner_id=owner_id)
        if session is None:
            return None
        if not self.is_authorized_for_requester(session, requester_id):
            return None
        return session

    def _load_messages(self, session_id: str) -> List[SessionMessage]:
        rows = self._conn.execute(
            "SELECT role, content, channel, timestamp, metadata "
            "FROM session_messages WHERE session_id = ? "
            "ORDER BY COALESCE(timestamp, 0) ASC, id ASC",
            (session_id,),
        ).fetchall()
        return [
            SessionMessage(
                role=row[0],
                content=row[1],
                channel=row[2] or "",
                timestamp=row[3] or 0.0,
                metadata=json.loads(row[4]) if row[4] else {},
            )
            for row in rows
        ]

    @_db_locked
    def close(self) -> None:
        self._conn.close()


__all__ = ["Session", "SessionIdentity", "SessionMessage", "SessionStore"]
