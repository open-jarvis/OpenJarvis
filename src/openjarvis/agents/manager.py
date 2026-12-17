"""Persistent agent lifecycle manager.

Composition layer — stores agent state in SQLite, delegates all computation
to the five existing primitives (Intelligence, Agent, Tools, Engine, Learning).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import uuid
from functools import wraps
from typing import Any, Dict, List, Optional
from uuid import uuid4

from openjarvis.core.paths import get_config_dir
from openjarvis.tools.request_context import is_shared_personal_principal

logger = logging.getLogger(__name__)


def _managed_agent_owner(agent: Dict[str, Any]) -> str:
    """Resolve a managed-agent owner from the row or authoritative config."""
    config = dict(agent.get("config", {}) or {})
    owner_id = str(
        agent.get("owner_id")
        or config.get("_openjarvis_owner_id")
        or config.get("_openjarvis_requester_id")
        or ""
    ).strip()
    return owner_id or "rest:local"


def _managed_agent_authorized(
    agent: Dict[str, Any],
    requester_id: str,
) -> bool:
    """Owner-or-explicit-share authorization for managed-agent operations."""
    requester_id = str(requester_id or "").strip()
    if not requester_id:
        return False
    if is_shared_personal_principal(requester_id):
        return False
    owner_id = _managed_agent_owner(agent)
    if requester_id == owner_id:
        return True
    config = dict(agent.get("config", {}) or {})
    candidates: List[str] = []
    for key in (
        "_openjarvis_authorized_requesters",
        "authorized_requesters",
        "shared_with",
    ):
        value = agent.get(key) if key in agent else config.get(key)
        if isinstance(value, (list, tuple, set)):
            candidates.extend(str(item or "").strip() for item in value)
        elif isinstance(value, str) and value.strip():
            candidates.extend(item.strip() for item in value.split(",") if item.strip())
    explicitly_shared = bool(
        agent.get("_openjarvis_shared")
        or agent.get("shared")
        or agent.get("is_shared")
        or config.get("_openjarvis_shared")
        or config.get("shared")
        or config.get("is_shared")
        or agent.get("shared_with")
        or agent.get("authorized_requesters")
        or agent.get("_openjarvis_authorized_requesters")
        or config.get("shared_with")
        or config.get("authorized_requesters")
        or config.get("_openjarvis_authorized_requesters")
    )
    return explicitly_shared and requester_id in candidates


def _managed_task_authorized(
    task: Dict[str, Any],
    agent: Dict[str, Any],
    requester_id: str,
) -> bool:
    """Task authorization for an owner or explicitly shared requester."""
    requester_id = str(requester_id or "").strip()
    if not requester_id or is_shared_personal_principal(requester_id):
        return False
    if not _managed_agent_authorized(agent, requester_id):
        return False
    # Explicitly shared managed agents expose their task history to every
    # authorized requester.  Task-specific legacy inference would otherwise
    # incorrectly hide another shared user's task after a restart.
    return True


_CREATE_AGENTS = """\
CREATE TABLE IF NOT EXISTS managed_agents (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    agent_type      TEXT NOT NULL DEFAULT 'monitor_operative',
    config_json     TEXT NOT NULL DEFAULT '{}',
    owner_id        TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'idle',
    summary_memory  TEXT NOT NULL DEFAULT '',
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL
);
"""

_CREATE_TASKS = """\
CREATE TABLE IF NOT EXISTS agent_tasks (
    id              TEXT PRIMARY KEY,
    agent_id        TEXT NOT NULL REFERENCES managed_agents(id),
    description     TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',
    progress_json   TEXT NOT NULL DEFAULT '{}',
    findings_json   TEXT NOT NULL DEFAULT '[]',
    requester_id    TEXT,
    owner_id        TEXT,
    chat_id         TEXT,
    correlation_id  TEXT,
    created_at      REAL NOT NULL
);
"""

_CREATE_BINDINGS = """\
CREATE TABLE IF NOT EXISTS channel_bindings (
    id              TEXT PRIMARY KEY,
    agent_id        TEXT NOT NULL REFERENCES managed_agents(id),
    channel_type    TEXT NOT NULL,
    config_json     TEXT NOT NULL DEFAULT '{}',
    session_id      TEXT,
    routing_mode    TEXT NOT NULL DEFAULT 'dedicated'
);
"""

_CREATE_CHECKPOINTS = """\
CREATE TABLE IF NOT EXISTS agent_checkpoints (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES managed_agents(id),
    tick_id TEXT NOT NULL,
    conversation_state TEXT NOT NULL DEFAULT '{}',
    tool_state TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
"""

_CREATE_MESSAGES = """\
CREATE TABLE IF NOT EXISTS agent_messages (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES managed_agents(id),
    direction TEXT NOT NULL,
    content TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'queued',
    status TEXT NOT NULL DEFAULT 'pending',
    requester_id TEXT,
    owner_id TEXT,
    chat_id TEXT,
    correlation_id TEXT,
    created_at REAL NOT NULL
);
"""

_CREATE_LEARNING_LOG = """\
CREATE TABLE IF NOT EXISTS agent_learning_log (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    description TEXT,
    data TEXT,
    created_at REAL NOT NULL
);
"""

# Rolling summary fed back into the next tick's prompt, so it stays bounded —
# but 2000 chars clipped real research reports mid-sentence (the findings the
# UI/CLI show come from here). 16k (~4k tokens) holds a full report while
# keeping per-tick prompt growth in check.
_SUMMARY_MAX = 16000


def _db_locked(func):
    """Serialize access to the connection shared by manager worker threads."""

    @wraps(func)
    def wrapped(self, *args, **kwargs):
        with self._db_lock:
            return func(self, *args, **kwargs)

    return wrapped


class AgentManager:
    """Persistent agent lifecycle manager with SQLite backing."""

    # A tick that hasn't touched its DB row in this many seconds is treated
    # as a zombie (its worker died without running end_tick). start_tick()
    # will overtake such a lock instead of refusing forever. The executor
    # bumps updated_at at start and on every tool/inference event, so a live
    # tick stays well under this window.
    _STALE_TICK_SECONDS = 600

    def __init__(self, db_path: str, *, clear_stale_running: bool = False) -> None:
        self._db_path = str(db_path)
        self._db_lock = threading.RLock()
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute(_CREATE_AGENTS)
        self._conn.execute(_CREATE_TASKS)
        self._conn.execute(_CREATE_BINDINGS)
        self._conn.executescript(_CREATE_CHECKPOINTS)
        self._conn.executescript(_CREATE_MESSAGES)
        self._conn.executescript(_CREATE_LEARNING_LOG)
        self._conn.commit()
        # Schema migrations for runtime columns
        _MIGRATIONS = [
            "ALTER TABLE managed_agents ADD COLUMN owner_id TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE managed_agents ADD COLUMN total_tokens INTEGER DEFAULT 0",
            "ALTER TABLE managed_agents ADD COLUMN total_cost REAL DEFAULT 0",
            "ALTER TABLE managed_agents ADD COLUMN total_runs INTEGER DEFAULT 0",
            "ALTER TABLE managed_agents ADD COLUMN last_run_at REAL",
            "ALTER TABLE managed_agents ADD COLUMN last_activity_at REAL",
            "ALTER TABLE managed_agents ADD COLUMN stall_retries INTEGER DEFAULT 0",
            "ALTER TABLE managed_agents ADD COLUMN current_activity TEXT DEFAULT ''",
            "ALTER TABLE managed_agents ADD COLUMN input_tokens INTEGER DEFAULT 0",
            "ALTER TABLE managed_agents ADD COLUMN output_tokens INTEGER DEFAULT 0",
            # JSON-encoded array of {tool, arguments, result, success, latency}
            "ALTER TABLE agent_messages ADD COLUMN tool_calls TEXT",
            "ALTER TABLE agent_messages ADD COLUMN requester_id TEXT",
            "ALTER TABLE agent_messages ADD COLUMN owner_id TEXT",
            "ALTER TABLE agent_messages ADD COLUMN chat_id TEXT",
            "ALTER TABLE agent_messages ADD COLUMN correlation_id TEXT",
            "ALTER TABLE agent_tasks ADD COLUMN requester_id TEXT",
            "ALTER TABLE agent_tasks ADD COLUMN owner_id TEXT",
            "ALTER TABLE agent_tasks ADD COLUMN chat_id TEXT",
            "ALTER TABLE agent_tasks ADD COLUMN correlation_id TEXT",
        ]
        for migration in _MIGRATIONS:
            try:
                self._conn.execute(migration)
            except sqlite3.OperationalError:
                pass  # Column already exists
        self._conn.commit()
        # Restart-safe owner backfill for legacy rows.  The managed-agent
        # owner column is authoritative; if it is empty, recover it only from
        # the persisted agent config and never infer from a request principal.
        rows = self._conn.execute(
            "SELECT id, owner_id, config_json FROM managed_agents"
        ).fetchall()
        for row in rows:
            owner_id = str(row["owner_id"] or "").strip()
            if not owner_id:
                try:
                    config = (
                        json.loads(row["config_json"]) if row["config_json"] else {}
                    )
                except Exception:
                    config = {}
                owner_id = str(
                    config.get("_openjarvis_owner_id")
                    or config.get("_openjarvis_requester_id")
                    or ""
                ).strip()
                if owner_id and not is_shared_personal_principal(owner_id):
                    self._conn.execute(
                        "UPDATE managed_agents SET owner_id = ? WHERE id = ?",
                        (owner_id, row["id"]),
                    )
        self._conn.execute(
            "UPDATE agent_messages "
            "SET owner_id = (SELECT owner_id FROM managed_agents "
            "WHERE managed_agents.id = agent_messages.agent_id) "
            "WHERE owner_id IS NULL OR TRIM(owner_id) = ''"
        )
        self._conn.execute(
            "UPDATE agent_tasks "
            "SET owner_id = (SELECT owner_id FROM managed_agents "
            "WHERE managed_agents.id = agent_tasks.agent_id) "
            "WHERE owner_id IS NULL OR TRIM(owner_id) = ''"
        )
        self._conn.commit()
        # Only the authoritative long-running process (the API server, which
        # owns the scheduler) may sweep running→idle on boot. Short-lived CLI
        # commands (`jarvis agents list/info/...`) and the SystemBuilder path
        # used by `run`/`ask` MUST NOT: they share this DB with a server that
        # may be mid-tick, and an unconditional sweep here flips an actively
        # running agent back to "idle" — which is exactly why `list` reported
        # "idle" while a tick was running elsewhere. Zombies left by a crashed
        # worker are recovered lazily by start_tick()'s stale-lock overtake.
        if clear_stale_running:
            self._clear_stale_running_state()

    @_db_locked
    def _clear_stale_running_state(self) -> None:
        """Reset any agent stuck in ``status='running'`` on startup.

        Tick worker threads are ``daemon=True`` — when the server process
        exits (SIGTERM, crash, restart), they die without running the
        ``finally`` clause that calls :meth:`end_tick`, leaving the DB row
        in ``running`` forever. The :meth:`start_tick` guard then rejects
        every subsequent run with "Agent is already running".

        The server boot holds zero tick locks by definition, so any persisted
        ``running`` is a zombie. Sweep it back to ``idle`` and clear the
        activity string so the UI doesn't show a stale "Preparing tick..."
        indicator. Call this only from a process that owns tick execution.
        """
        cur = self._conn.execute(
            "UPDATE managed_agents SET status = 'idle', current_activity = '',"
            " updated_at = ? WHERE status = 'running'",
            (time.time(),),
        )
        self._conn.commit()
        if cur.rowcount:
            logger.info(
                "AgentManager: cleared stale 'running' status on %d agent(s)",
                cur.rowcount,
            )

    @_db_locked
    def close(self) -> None:
        self._conn.close()

    # ── Agent CRUD ────────────────────────────────────────────────

    @_db_locked
    def create_agent(
        self,
        name: str,
        agent_type: str = "monitor_operative",
        config: Optional[Dict[str, Any]] = None,
        *,
        owner_id: str = "",
    ) -> Dict[str, Any]:
        agent_id = uuid.uuid4().hex[:12]
        now = time.time()
        config = dict(config or {})
        owner_id = str(owner_id or "").strip()
        if not owner_id:
            owner_id = str(
                config.get("_openjarvis_owner_id")
                or config.get("_openjarvis_requester_id")
                or "rest:local"
            ).strip()
        if is_shared_personal_principal(owner_id):
            raise PermissionError(
                "Shared or synthetic principals cannot own personal managed agents"
            )
        config.setdefault("_openjarvis_owner_id", owner_id)
        config.setdefault("_openjarvis_requester_id", owner_id)
        config.setdefault("_openjarvis_chat_id", f"rest:{owner_id}")
        config.setdefault("_openjarvis_correlation_id", uuid.uuid4().hex)
        config_json = json.dumps(config)
        self._conn.execute(
            "INSERT INTO managed_agents"
            " (id, name, agent_type, config_json, owner_id,"
            " status, summary_memory, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, 'idle', '', ?, ?)",
            (agent_id, name, agent_type, config_json, owner_id, now, now),
        )
        self._conn.commit()
        return self.get_agent(agent_id)  # type: ignore[return-value]

    @_db_locked
    def list_agents(
        self,
        include_archived: bool = False,
        *,
        requester_id: str = "",
    ) -> List[Dict[str, Any]]:
        query = "SELECT * FROM managed_agents"
        params: List[Any] = []
        if not include_archived:
            query += " WHERE status != 'archived'"
        query += " ORDER BY updated_at DESC"
        rows = self._conn.execute(query, params).fetchall()
        agents = [self._row_to_agent(r) for r in rows]
        requester_id = str(requester_id or "").strip()
        if requester_id:
            if is_shared_personal_principal(requester_id):
                return []
            agents = [
                agent
                for agent in agents
                if _managed_agent_authorized(agent, requester_id)
            ]
        return agents

    @_db_locked
    def get_agent(
        self,
        agent_id: str,
        *,
        requester_id: str = "",
    ) -> Optional[Dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM managed_agents WHERE id = ?", (agent_id,)
        ).fetchone()
        if row is None:
            return None
        agent = self._row_to_agent(row)
        requester_id = str(requester_id or "").strip()
        if requester_id:
            if is_shared_personal_principal(requester_id):
                return None
            if not _managed_agent_authorized(agent, requester_id):
                return None
        return agent

    @_db_locked
    def update_agent(
        self,
        agent_id: str,
        *,
        requester_id: str = "",
        **kwargs: Any,
    ) -> Dict[str, Any]:
        requester_id = str(requester_id or "").strip()
        if requester_id:
            if is_shared_personal_principal(requester_id):
                raise PermissionError(
                    "Shared API-key principals cannot mutate personal managed agents"
                )
            existing = self.get_agent(agent_id)
            if existing is None:
                return None  # type: ignore[return-value]
            if not _managed_agent_authorized(existing, requester_id):
                raise PermissionError("Agent owner does not match requester")
            owner_id = _managed_agent_owner(existing)
            if requester_id != owner_id:
                mutating_status = "status" in kwargs
                mutating_owner_or_share = any(
                    key in kwargs
                    for key in (
                        "owner_id",
                        "_openjarvis_owner_id",
                        "_openjarvis_shared",
                        "shared",
                        "is_shared",
                        "shared_with",
                        "authorized_requesters",
                        "_openjarvis_authorized_requesters",
                    )
                )
                if mutating_status or mutating_owner_or_share:
                    raise PermissionError(
                        "Shared requester cannot mutate agent lifecycle or "
                        "owner/share fields"
                    )
                if "config" in kwargs:
                    incoming = dict(kwargs.get("config") or {})
                    current = dict(existing.get("config", {}) or {})
                    protected_keys = (
                        "_openjarvis_owner_id",
                        "_openjarvis_requester_id",
                        "_openjarvis_shared",
                        "shared",
                        "is_shared",
                        "shared_with",
                        "authorized_requesters",
                        "_openjarvis_authorized_requesters",
                    )
                    for key in protected_keys:
                        incoming_value = incoming.get(key, "__missing__")
                        current_value = current.get(key, "__missing__")
                        if (
                            incoming_value != "__missing__"
                            and incoming_value != current_value
                        ):
                            raise PermissionError(
                                "Shared requester cannot mutate agent "
                                "owner/share fields"
                            )
                    sanitized = dict(incoming)
                    for key in protected_keys:
                        sanitized.pop(key, None)
                    for key in protected_keys:
                        if key in current:
                            sanitized[key] = current[key]
                    kwargs["config"] = sanitized
        sets: List[str] = []
        vals: List[Any] = []
        for key in ("name", "agent_type", "status", "current_activity"):
            if key in kwargs:
                sets.append(f"{key} = ?")
                vals.append(kwargs[key])
        if "config" in kwargs:
            sets.append("config_json = ?")
            vals.append(json.dumps(kwargs["config"]))
        total_runs_increment = kwargs.get("total_runs_increment", 0)
        if total_runs_increment:
            sets.append("total_runs = total_runs + ?")
            vals.append(total_runs_increment)
            sets.append("last_run_at = ?")
            vals.append(time.time())
        total_cost_increment = kwargs.get("total_cost_increment", 0)
        if total_cost_increment:
            sets.append("total_cost = total_cost + ?")
            vals.append(total_cost_increment)
        total_tokens_increment = kwargs.get("total_tokens_increment", 0)
        if total_tokens_increment:
            sets.append("total_tokens = total_tokens + ?")
            vals.append(total_tokens_increment)
        input_tokens_increment = kwargs.get("input_tokens_increment", 0)
        if input_tokens_increment:
            sets.append("input_tokens = input_tokens + ?")
            vals.append(input_tokens_increment)
        output_tokens_increment = kwargs.get("output_tokens_increment", 0)
        if output_tokens_increment:
            sets.append("output_tokens = output_tokens + ?")
            vals.append(output_tokens_increment)
        if "last_activity_at" in kwargs:
            sets.append("last_activity_at = ?")
            vals.append(kwargs["last_activity_at"])
        if "stall_retries" in kwargs:
            sets.append("stall_retries = ?")
            vals.append(kwargs["stall_retries"])
        sets.append("updated_at = ?")
        vals.append(time.time())
        vals.append(agent_id)
        self._conn.execute(
            f"UPDATE managed_agents SET {', '.join(sets)} WHERE id = ?", vals
        )
        self._conn.commit()
        return self.get_agent(agent_id)  # type: ignore[return-value]

    @_db_locked
    def delete_agent(self, agent_id: str, *, requester_id: str = "") -> None:
        self._set_status(agent_id, "archived", requester_id=requester_id)

    @_db_locked
    def pause_agent(self, agent_id: str, *, requester_id: str = "") -> None:
        self._set_status(agent_id, "paused", requester_id=requester_id)

    @_db_locked
    def resume_agent(self, agent_id: str, *, requester_id: str = "") -> None:
        self._set_status(agent_id, "idle", requester_id=requester_id)

    @_db_locked
    def _set_status(
        self,
        agent_id: str,
        status: str,
        *,
        requester_id: str = "",
    ) -> None:
        requester_id = str(requester_id or "").strip()
        if requester_id:
            if is_shared_personal_principal(requester_id):
                raise PermissionError(
                    "Shared API-key principals cannot mutate personal managed agents"
                )
            existing = self.get_agent(agent_id)
            if existing is None:
                raise KeyError("Agent not found")
            if not _managed_agent_authorized(existing, requester_id):
                raise PermissionError("Agent owner does not match requester")
        self._conn.execute(
            "UPDATE managed_agents SET status = ?, updated_at = ? WHERE id = ?",
            (status, time.time(), agent_id),
        )
        self._conn.commit()

    # ── Tick concurrency guard ────────────────────────────────────

    @_db_locked
    def start_tick(self, agent_id: str, *, requester_id: str = "") -> None:
        """Mark agent as running. Raises ValueError if already running.

        A row that has been ``running`` longer than ``_STALE_TICK_SECONDS``
        without any update is treated as a zombie left by a dead worker and
        overtaken rather than refused — otherwise a crash with no server
        around to sweep it would wedge the agent forever.

        The state transition is a single conditional SQLite update.  The
        read-before-write approach is racy when two workers start together:
        both can observe ``idle`` and then mark the row ``running``.  The
        conditional update lets SQLite choose exactly one winner, including
        when workers use separate connections or processes.
        """
        requester_id = str(requester_id or "").strip()
        if requester_id:
            if is_shared_personal_principal(requester_id):
                raise PermissionError(
                    "Shared API-key principals cannot run personal managed agents"
                )
            agent = self.get_agent(agent_id)
            if agent is None:
                raise KeyError("Agent not found")
            if not _managed_agent_authorized(agent, requester_id):
                raise PermissionError("Agent owner does not match requester")
        while True:
            now = time.time()
            stale_before = now - self._STALE_TICK_SECONDS
            agent = self.get_agent(agent_id)
            if agent is None:
                return

            was_stale = (
                agent["status"] == "running"
                and (agent.get("updated_at") or 0) <= stale_before
            )
            cursor = self._conn.execute(
                "UPDATE managed_agents SET status = 'running', "
                "updated_at = ? WHERE id = ? AND "
                "(status != 'running' OR updated_at <= ?)",
                (now, agent_id, stale_before),
            )
            self._conn.commit()
            if cursor.rowcount:
                if was_stale:
                    age = time.time() - (agent.get("updated_at") or 0)
                    logger.warning(
                        "Agent %s: overtaking stale tick lock "
                        "(running, idle for %.0fs)",
                        agent_id,
                        age,
                    )
                return

            # Another connection acquired the lock after our read.  If that
            # lock is still fresh, this caller loses; if it ended between the
            # failed update and this read, retry so the caller never proceeds
            # without owning the tick lock.
            current = self.get_agent(agent_id)
            if current is None:
                return
            if current["status"] == "running":
                age = time.time() - (current.get("updated_at") or 0)
                if age < self._STALE_TICK_SECONDS:
                    raise ValueError(f"Agent {agent_id} is already executing a tick")

    @_db_locked
    def end_tick(self, agent_id: str) -> None:
        self._conn.execute(
            "UPDATE managed_agents SET status = 'idle', "
            "current_activity = '', updated_at = ? "
            "WHERE id = ? AND status = 'running'",
            (time.time(), agent_id),
        )
        self._conn.commit()

    # ── Checkpoints ───────────────────────────────────────────────

    _CHECKPOINT_RETENTION = 5

    @_db_locked
    def save_checkpoint(
        self,
        agent_id: str,
        tick_id: str,
        conversation_state: dict,
        tool_state: dict,
    ) -> dict:
        cp_id = uuid4().hex[:16]
        now = time.time()
        self._conn.execute(
            "INSERT INTO agent_checkpoints"
            " (id, agent_id, tick_id, conversation_state, tool_state, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                cp_id,
                agent_id,
                tick_id,
                json.dumps(conversation_state),
                json.dumps(tool_state),
                now,
            ),
        )
        # Prune old checkpoints beyond retention limit
        self._conn.execute(
            "DELETE FROM agent_checkpoints WHERE agent_id = ? AND id NOT IN "
            "(SELECT id FROM agent_checkpoints WHERE agent_id = ?"
            " ORDER BY created_at DESC LIMIT ?)",
            (agent_id, agent_id, self._CHECKPOINT_RETENTION),
        )
        self._conn.commit()
        return {
            "id": cp_id,
            "agent_id": agent_id,
            "tick_id": tick_id,
            "created_at": now,
        }

    @_db_locked
    def list_checkpoints(self, agent_id: str) -> list:
        rows = self._conn.execute(
            "SELECT * FROM agent_checkpoints"
            " WHERE agent_id = ? ORDER BY created_at DESC",
            (agent_id,),
        ).fetchall()
        return [self._row_to_checkpoint(r) for r in rows]

    @_db_locked
    def get_latest_checkpoint(self, agent_id: str) -> Optional[Dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM agent_checkpoints"
            " WHERE agent_id = ? ORDER BY created_at DESC LIMIT 1",
            (agent_id,),
        ).fetchone()
        return self._row_to_checkpoint(row) if row else None

    @_db_locked
    def recover_agent(self, agent_id: str) -> Optional[Dict[str, Any]]:
        checkpoint = self.get_latest_checkpoint(agent_id)
        # Always reset to idle — clearing the error state is the primary purpose
        self.update_agent(agent_id, status="idle")
        return checkpoint

    @staticmethod
    def _row_to_checkpoint(row: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "agent_id": row["agent_id"],
            "tick_id": row["tick_id"],
            "conversation_state": json.loads(row["conversation_state"]),
            "tool_state": json.loads(row["tool_state"]),
            "created_at": row["created_at"],
        }

    # ── Summary memory ────────────────────────────────────────────

    @_db_locked
    def update_summary_memory(self, agent_id: str, summary: str) -> None:
        truncated = summary[:_SUMMARY_MAX]
        self._conn.execute(
            "UPDATE managed_agents SET summary_memory = ?, updated_at = ? WHERE id = ?",
            (truncated, time.time(), agent_id),
        )
        self._conn.commit()

    # ── Task CRUD ─────────────────────────────────────────────────

    @_db_locked
    def create_task(
        self,
        agent_id: str,
        description: str,
        status: str = "pending",
        *,
        requester_id: str | None = None,
        owner_id: str = "",
        chat_id: str = "",
        correlation_id: str = "",
    ) -> Dict[str, Any]:
        task_id = uuid.uuid4().hex[:12]
        now = time.time()
        if requester_id is None:
            requester_id = "rest:local"
        requester_id = str(requester_id or "").strip() or None
        if requester_id and is_shared_personal_principal(requester_id):
            raise PermissionError(
                "Shared API-key principals cannot create personal agent tasks"
            )
        agent = self.get_agent(agent_id)
        if agent is None:
            raise KeyError("Agent not found")
        authoritative_owner_id = _managed_agent_owner(agent)
        owner_id = str(owner_id or "").strip() or authoritative_owner_id
        if owner_id != authoritative_owner_id:
            raise PermissionError("Task owner does not match managed-agent owner")
        if owner_id and is_shared_personal_principal(owner_id):
            raise PermissionError(
                "Shared or synthetic principals cannot own personal agent tasks"
            )
        if requester_id:
            if (
                not _managed_agent_authorized(agent, requester_id)
                and authoritative_owner_id != "rest:local"
            ):
                raise PermissionError("Task agent owner does not match requester")
        chat_id = str(chat_id or "").strip() or None
        correlation_id = str(correlation_id or "").strip() or None
        if requester_id and not chat_id:
            chat_id = f"rest:{requester_id}"
        if requester_id and not correlation_id:
            correlation_id = uuid.uuid4().hex
        self._conn.execute(
            "INSERT INTO agent_tasks "
            "(id, agent_id, description, status, requester_id, chat_id, "
            " correlation_id, owner_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                task_id,
                agent_id,
                description,
                status,
                requester_id,
                chat_id,
                correlation_id,
                owner_id,
                now,
            ),
        )
        self._conn.commit()
        return self._get_task(task_id)  # type: ignore[return-value]

    @_db_locked
    def list_tasks(
        self,
        agent_id: str,
        status: Optional[str] = None,
        *,
        requester_id: str = "",
    ) -> List[Dict[str, Any]]:
        agent = self.get_agent(agent_id)
        if agent is None:
            return []
        if requester_id:
            requester_id = str(requester_id).strip()
            if is_shared_personal_principal(requester_id):
                return []
            if not _managed_agent_authorized(agent, requester_id):
                return []
        query = "SELECT * FROM agent_tasks WHERE agent_id = ?"
        params: List[Any] = [agent_id]
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY created_at DESC"
        rows = self._conn.execute(query, params).fetchall()
        tasks = [self._row_to_task(r) for r in rows]
        if requester_id:
            tasks = [
                task
                for task in tasks
                if _managed_task_authorized(task, agent, requester_id)
            ]
        return tasks

    @_db_locked
    def update_task(
        self,
        task_id: str,
        requester_id: str = "",
        **kwargs: Any,
    ) -> Dict[str, Any]:
        if requester_id:
            requester_id = str(requester_id).strip()
            if is_shared_personal_principal(requester_id):
                raise PermissionError(
                    "Shared API-key principals cannot mutate personal tasks"
                )
            existing = self._get_task(task_id)
            if existing is None:
                return None  # type: ignore[return-value]
            agent = self.get_agent(str(existing.get("agent_id") or "").strip())
            if agent is None or not _managed_agent_authorized(agent, requester_id):
                raise PermissionError("Task agent owner does not match requester")
            if not _managed_task_authorized(existing, agent, requester_id):
                raise PermissionError("Task requester/owner does not match requester")
            owner_id = _managed_agent_owner(agent)
            if requester_id != owner_id:
                for key in (
                    "owner_id",
                    "requester_id",
                    "_openjarvis_owner_id",
                    "_openjarvis_requester_id",
                ):
                    if key in kwargs:
                        raise PermissionError(
                            "Shared requester cannot mutate task owner/requester fields"
                        )
        if "owner_id" in kwargs:
            existing = self._get_task(task_id)
            if existing is not None:
                agent = self.get_agent(str(existing.get("agent_id") or "").strip())
                if agent is not None:
                    authoritative_owner = _managed_agent_owner(agent)
                    requested_owner = str(kwargs.get("owner_id") or "").strip()
                    if requested_owner and requested_owner != authoritative_owner:
                        raise PermissionError(
                            "Task owner does not match managed-agent owner"
                        )
        sets: List[str] = []
        vals: List[Any] = []
        for key in ("description", "status"):
            if key in kwargs:
                sets.append(f"{key} = ?")
                vals.append(kwargs[key])
        for key in ("requester_id", "chat_id", "correlation_id", "owner_id"):
            if key in kwargs:
                sets.append(f"{key} = ?")
                vals.append(str(kwargs[key] or "").strip() or None)
        if "progress" in kwargs:
            sets.append("progress_json = ?")
            vals.append(json.dumps(kwargs["progress"]))
        if "findings" in kwargs:
            sets.append("findings_json = ?")
            vals.append(json.dumps(kwargs["findings"]))
        if not sets:
            return self._get_task(task_id)  # type: ignore[return-value]
        vals.append(task_id)
        self._conn.execute(
            f"UPDATE agent_tasks SET {', '.join(sets)} WHERE id = ?", vals
        )
        self._conn.commit()
        return self._get_task(task_id)  # type: ignore[return-value]

    @_db_locked
    def delete_task(self, task_id: str, requester_id: str = "") -> None:
        if requester_id:
            requester_id = str(requester_id).strip()
            if is_shared_personal_principal(requester_id):
                raise PermissionError(
                    "Shared API-key principals cannot mutate personal tasks"
                )
            existing = self._get_task(task_id)
            if existing is None:
                raise KeyError("Task not found")
            agent = self.get_agent(str(existing.get("agent_id") or "").strip())
            if agent is None or not _managed_agent_authorized(agent, requester_id):
                raise PermissionError("Task agent owner does not match requester")
            if not _managed_task_authorized(existing, agent, requester_id):
                raise PermissionError("Task requester/owner does not match requester")
        self._conn.execute("DELETE FROM agent_tasks WHERE id = ?", (task_id,))
        self._conn.commit()

    @_db_locked
    def _get_task(
        self,
        task_id: str,
        *,
        requester_id: str = "",
        agent_id: str = "",
    ) -> Optional[Dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM agent_tasks WHERE id = ?", (task_id,)
        ).fetchone()
        if row is None:
            return None
        task = self._row_to_task(row)
        task_agent_id = str(task.get("agent_id") or "").strip()
        if agent_id and task_agent_id != str(agent_id).strip():
            return None
        requester_id = str(requester_id or "").strip()
        if requester_id:
            if is_shared_personal_principal(requester_id):
                return None
            agent = self.get_agent(task_agent_id)
            if agent is None:
                return None
            if not _managed_agent_authorized(agent, requester_id):
                return None
            if not _managed_task_authorized(task, agent, requester_id):
                return None
        return task

    # ── Channel bindings ──────────────────────────────────────────

    @_db_locked
    def bind_channel(
        self,
        agent_id: str,
        channel_type: str,
        config: Optional[Dict[str, Any]] = None,
        routing_mode: str = "dedicated",
        *,
        requester_id: str = "",
    ) -> Dict[str, Any]:
        if requester_id:
            requester_id = str(requester_id).strip()
            if is_shared_personal_principal(requester_id):
                raise PermissionError(
                    "Shared API-key principals cannot mutate channel bindings"
                )
            agent = self.get_agent(agent_id)
            if agent is None:
                raise KeyError("Agent not found")
            if requester_id != _managed_agent_owner(agent):
                raise PermissionError(
                    "Only the managed-agent owner can mutate channel bindings"
                )
        binding_id = uuid.uuid4().hex[:12]
        session_id = uuid.uuid4().hex[:16]
        config_json = json.dumps(config or {})
        self._conn.execute(
            "INSERT INTO channel_bindings "
            "(id, agent_id, channel_type, config_json, session_id, routing_mode) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (binding_id, agent_id, channel_type, config_json, session_id, routing_mode),
        )
        self._conn.commit()
        return self._get_binding(binding_id)  # type: ignore[return-value]

    @_db_locked
    def list_channel_bindings(
        self,
        agent_id: str,
        *,
        requester_id: str = "",
    ) -> List[Dict[str, Any]]:
        if requester_id:
            requester_id = str(requester_id).strip()
            if is_shared_personal_principal(requester_id):
                return []
            agent = self.get_agent(agent_id)
            if agent is None or not _managed_agent_authorized(agent, requester_id):
                return []
        rows = self._conn.execute(
            "SELECT * FROM channel_bindings WHERE agent_id = ?", (agent_id,)
        ).fetchall()
        return [self._row_to_binding(r) for r in rows]

    @_db_locked
    def unbind_channel(
        self,
        binding_id: str,
        *,
        requester_id: str = "",
    ) -> None:
        if requester_id:
            requester_id = str(requester_id).strip()
            if is_shared_personal_principal(requester_id):
                raise PermissionError(
                    "Shared API-key principals cannot mutate channel bindings"
                )
            binding = self._get_binding(binding_id)
            if binding is None:
                raise KeyError("Channel binding not found")
            agent = self.get_agent(str(binding.get("agent_id") or "").strip())
            if agent is None:
                raise KeyError("Agent not found")
            if requester_id != _managed_agent_owner(agent):
                raise PermissionError(
                    "Only the managed-agent owner can mutate channel bindings"
                )
        self._conn.execute("DELETE FROM channel_bindings WHERE id = ?", (binding_id,))
        self._conn.commit()

    @_db_locked
    def _get_binding(self, binding_id: str) -> Optional[Dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM channel_bindings WHERE id = ?", (binding_id,)
        ).fetchone()
        return self._row_to_binding(row) if row else None

    @_db_locked
    def find_binding_for_channel(
        self, channel_type: str, channel_id: str
    ) -> Optional[Dict[str, Any]]:
        """Find a dedicated binding for a specific channel."""
        rows = self._conn.execute(
            "SELECT * FROM channel_bindings WHERE channel_type = ?",
            (channel_type,),
        ).fetchall()
        for row in rows:
            binding = self._row_to_binding(row)
            config = binding.get("config", {})
            if config.get("channel") == channel_id:
                return binding
        return None

    # ── Templates ─────────────────────────────────────────────────

    @staticmethod
    def list_templates() -> List[Dict[str, Any]]:
        """Discover built-in and user templates."""
        import importlib.resources

        try:
            import tomllib
        except ModuleNotFoundError:
            import tomli as tomllib  # type: ignore[no-redef]

        templates: List[Dict[str, Any]] = []

        # Built-in templates
        try:
            tpl_dir = importlib.resources.files("openjarvis.agents") / "templates"
            for item in tpl_dir.iterdir():
                if str(item).endswith(".toml"):
                    data = tomllib.loads(item.read_text(encoding="utf-8"))
                    tpl = data.get("template", {})
                    tpl["source"] = "built-in"
                    templates.append(tpl)
        except Exception:
            pass

        # User templates
        user_dir = get_config_dir() / "templates"
        if user_dir.is_dir():
            for f in user_dir.glob("*.toml"):
                try:
                    data = tomllib.loads(f.read_text(encoding="utf-8"))
                    tpl = data.get("template", {})
                    tpl["source"] = "user"
                    templates.append(tpl)
                except Exception:
                    pass

        return templates

    def create_from_template(
        self,
        template_id: str,
        name: str,
        overrides: Optional[Dict[str, Any]] = None,
        *,
        owner_id: str = "",
    ) -> Dict[str, Any]:
        """Create an agent from a template with optional overrides."""
        templates = self.list_templates()
        tpl = next((t for t in templates if t.get("id") == template_id), None)
        if not tpl:
            raise ValueError(f"Template not found: {template_id}")
        skip = {"id", "name", "description", "source"}
        config = {k: v for k, v in tpl.items() if k not in skip}
        if overrides:
            config.update(overrides)
        agent_type = config.pop("agent_type", "monitor_operative")

        # Expand system_prompt_template with instruction
        prompt_tpl = config.pop("system_prompt_template", "")
        if prompt_tpl:
            instruction = config.get("instruction", "")
            config["system_prompt"] = prompt_tpl.format(
                instruction=instruction or "(No specific instruction provided)",
            )

        if owner_id:
            owner_id = str(owner_id).strip()
            if is_shared_personal_principal(owner_id):
                raise PermissionError(
                    "Shared API-key principals cannot own personal managed agents"
                )
            config["_openjarvis_owner_id"] = owner_id
            config["_openjarvis_requester_id"] = owner_id
        return self.create_agent(
            name=name,
            agent_type=agent_type,
            config=config,
            owner_id=owner_id,
        )

    # ── Message queue ─────────────────────────────────────────────

    @_db_locked
    def send_message(
        self,
        agent_id: str,
        content: str,
        mode: str = "queued",
        *,
        requester_id: str | None = None,
        owner_id: str = "",
        chat_id: str = "",
        correlation_id: str = "",
    ) -> dict:
        msg_id = uuid4().hex[:16]
        now = time.time()
        if requester_id is None:
            requester_id = "rest:local"
        requester_id = str(requester_id or "").strip() or None
        if requester_id and is_shared_personal_principal(requester_id):
            raise PermissionError(
                "Shared API-key principals cannot create personal agent messages"
            )
        agent = self.get_agent(agent_id)
        if agent is None:
            raise KeyError("Agent not found")
        authoritative_owner_id = _managed_agent_owner(agent)
        owner_id = str(owner_id or "").strip() or authoritative_owner_id
        if owner_id != authoritative_owner_id:
            raise PermissionError("Message owner does not match managed-agent owner")
        if is_shared_personal_principal(owner_id):
            raise PermissionError(
                "Shared or synthetic principals cannot own personal agent messages"
            )
        if requester_id:
            if (
                not _managed_agent_authorized(agent, requester_id)
                and authoritative_owner_id != "rest:local"
            ):
                raise PermissionError("Message agent owner does not match requester")
        chat_id = str(chat_id or "").strip() or None
        correlation_id = str(correlation_id or "").strip() or None
        _sql = (
            "INSERT INTO agent_messages"
            " (id, agent_id, direction, content, mode, status,"
            " requester_id, owner_id, chat_id, correlation_id, created_at)"
            " VALUES (?, ?, 'user_to_agent', ?, ?, 'pending', ?, ?, ?, ?, ?)"
        )
        self._conn.execute(
            _sql,
            (
                msg_id,
                agent_id,
                content,
                mode,
                requester_id,
                owner_id,
                chat_id,
                correlation_id,
                now,
            ),
        )
        self._conn.commit()
        return {
            "id": msg_id,
            "agent_id": agent_id,
            "direction": "user_to_agent",
            "content": content,
            "mode": mode,
            "status": "pending",
            "requester_id": requester_id,
            "owner_id": owner_id,
            "chat_id": chat_id,
            "correlation_id": correlation_id,
            "created_at": now,
        }

    @_db_locked
    def store_agent_response(
        self,
        agent_id: str,
        content: str,
        tool_calls: Optional[list] = None,
        *,
        requester_id: str = "",
        owner_id: str = "",
        chat_id: str = "",
        correlation_id: str = "",
    ) -> dict:
        """Store an agent-to-user response message.

        ``tool_calls`` is an optional list of ``{tool, arguments, result,
        success, latency}`` dicts captured during the turn. They are stored
        as JSON alongside the message so the UI can replay them after a
        page reload.
        """
        msg_id = uuid4().hex[:16]
        now = time.time()
        tool_calls_json = json.dumps(tool_calls) if tool_calls else None
        agent = self.get_agent(agent_id)
        if agent is None:
            raise KeyError("Agent not found")
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            requester_id = _managed_agent_owner(agent)
        if requester_id and is_shared_personal_principal(requester_id):
            raise PermissionError(
                "Shared API-key principals cannot store personal agent responses"
            )
        owner_id = str(owner_id or "").strip() or _managed_agent_owner(agent)
        authoritative_owner_id = _managed_agent_owner(agent)
        if owner_id != authoritative_owner_id:
            raise PermissionError("Response owner does not match managed-agent owner")
        if is_shared_personal_principal(owner_id):
            raise PermissionError(
                "Shared or synthetic principals cannot own personal agent responses"
            )
        if (
            not _managed_agent_authorized(agent, requester_id)
            and owner_id != "rest:local"
        ):
            raise PermissionError("Response agent owner does not match requester")
        chat_id = str(chat_id or "").strip() or None
        correlation_id = str(correlation_id or "").strip() or None
        self._conn.execute(
            "INSERT INTO agent_messages"
            " (id, agent_id, direction, content, mode, status, created_at,"
            " tool_calls, requester_id, owner_id, chat_id, correlation_id)"
            " VALUES (?, ?, 'agent_to_user', ?, 'immediate', 'delivered', ?, ?,"
            " ?, ?, ?, ?)",
            (
                msg_id,
                agent_id,
                content,
                now,
                tool_calls_json,
                requester_id,
                owner_id,
                chat_id,
                correlation_id,
            ),
        )
        self._conn.commit()
        return {
            "id": msg_id,
            "agent_id": agent_id,
            "direction": "agent_to_user",
            "content": content,
            "mode": "immediate",
            "status": "delivered",
            "created_at": now,
            "tool_calls": tool_calls or None,
            "requester_id": requester_id,
            "owner_id": owner_id,
            "chat_id": chat_id,
            "correlation_id": correlation_id,
        }

    @_db_locked
    def list_messages(
        self,
        agent_id: str,
        limit: int = 50,
        *,
        requester_id: str = "",
    ) -> list[dict]:
        agent = self.get_agent(agent_id)
        if agent is None:
            return []
        limit = max(1, min(500, int(limit)))
        if requester_id:
            requester_id = str(requester_id).strip()
            if is_shared_personal_principal(requester_id):
                return []
            owner_id = _managed_agent_owner(agent)
            if not _managed_agent_authorized(agent, requester_id):
                return []
            if requester_id == owner_id:
                rows = self._conn.execute(
                    "SELECT * FROM agent_messages"
                    " WHERE agent_id = ? AND owner_id = ?"
                    " ORDER BY created_at DESC LIMIT ?",
                    (agent_id, owner_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM agent_messages"
                    " WHERE agent_id = ? "
                    " AND requester_id = ? "
                    " AND (owner_id = ? OR owner_id IS NULL)"
                    " ORDER BY created_at DESC LIMIT ?",
                    (agent_id, requester_id, owner_id, limit),
                ).fetchall()
        else:
            owner_id = _managed_agent_owner(agent)
            if is_shared_personal_principal(owner_id):
                return []
            rows = self._conn.execute(
                "SELECT * FROM agent_messages"
                " WHERE agent_id = ? AND owner_id = ? "
                " ORDER BY created_at DESC LIMIT ?",
                (agent_id, owner_id, limit),
            ).fetchall()
        return [self._row_to_message(r) for r in rows]

    @_db_locked
    def get_pending_messages(
        self,
        agent_id: str,
        *,
        requester_id: str = "",
    ) -> list[dict]:
        agent = self.get_agent(agent_id)
        if agent is None:
            return []
        requester_id = str(requester_id or "").strip()
        if requester_id:
            if is_shared_personal_principal(requester_id):
                return []
            owner_id = _managed_agent_owner(agent)
            if (
                not _managed_agent_authorized(agent, requester_id)
                and owner_id != "rest:local"
            ):
                return []
            if requester_id == owner_id:
                # The owner tick may also drain explicit-share messages.  Keep
                # each message's requester_id so the response is stored under
                # the shared requester while owner_id remains the agent owner.
                rows = self._conn.execute(
                    "SELECT * FROM agent_messages"
                    " WHERE agent_id = ? AND direction = 'user_to_agent'"
                    " AND status = 'pending' AND owner_id = ?"
                    " ORDER BY created_at ASC",
                    (agent_id, owner_id),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM agent_messages"
                    " WHERE agent_id = ? AND direction = 'user_to_agent'"
                    " AND status = 'pending' AND requester_id = ?"
                    " AND owner_id = ?"
                    " ORDER BY created_at ASC",
                    (agent_id, requester_id, owner_id),
                ).fetchall()
        else:
            owner_id = _managed_agent_owner(agent)
            if is_shared_personal_principal(owner_id):
                return []
            rows = self._conn.execute(
                "SELECT * FROM agent_messages"
                " WHERE agent_id = ? AND direction = 'user_to_agent'"
                " AND status = 'pending' AND owner_id = ?"
                " ORDER BY created_at ASC",
                (agent_id, owner_id),
            ).fetchall()
        return [self._row_to_message(r) for r in rows]

    @_db_locked
    def get_ownerless_pending_messages(self, agent_id: str) -> list[dict]:
        """Return invalid pending rows that must never be inferred as identity."""
        rows = self._conn.execute(
            "SELECT * FROM agent_messages "
            "WHERE agent_id = ? "
            "AND direction = 'user_to_agent' "
            "AND status = 'pending' "
            "AND (requester_id IS NULL OR TRIM(requester_id) = '') "
            "ORDER BY created_at ASC",
            (agent_id,),
        ).fetchall()
        return [self._row_to_message(r) for r in rows]

    @_db_locked
    def mark_message_delivered(
        self,
        message_id: str,
        requester_id: str = "",
    ) -> None:
        if requester_id:
            requester_id = str(requester_id).strip()
            if is_shared_personal_principal(requester_id):
                raise PermissionError(
                    "Shared API-key principals cannot mutate personal agent messages"
                )
            self._conn.execute(
                "UPDATE agent_messages SET status = 'delivered' "
                "WHERE id = ? AND requester_id = ?",
                (message_id, requester_id),
            )
        else:
            self._conn.execute(
                "UPDATE agent_messages SET status = 'delivered' WHERE id = ?",
                (message_id,),
            )
        self._conn.commit()

    @_db_locked
    def add_agent_response(
        self,
        agent_id: str,
        content: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
        chat_id: str = "",
        correlation_id: str = "",
    ) -> dict:
        msg_id = uuid4().hex[:16]
        now = time.time()
        agent = self.get_agent(agent_id)
        if agent is None:
            raise KeyError("Agent not found")
        requester_id = str(requester_id or "").strip()
        if not requester_id:
            requester_id = _managed_agent_owner(agent)
        if requester_id and is_shared_personal_principal(requester_id):
            raise PermissionError(
                "Shared API-key principals cannot store personal agent responses"
            )
        owner_id = str(owner_id or "").strip() or _managed_agent_owner(agent)
        authoritative_owner_id = _managed_agent_owner(agent)
        if owner_id != authoritative_owner_id:
            raise PermissionError("Response owner does not match managed-agent owner")
        if is_shared_personal_principal(owner_id):
            raise PermissionError(
                "Shared or synthetic principals cannot own personal agent responses"
            )
        if (
            not _managed_agent_authorized(agent, requester_id)
            and owner_id != "rest:local"
        ):
            raise PermissionError("Response agent owner does not match requester")
        chat_id = str(chat_id or "").strip() or None
        correlation_id = str(correlation_id or "").strip() or None
        _sql = (
            "INSERT INTO agent_messages"
            " (id, agent_id, direction, content, mode, status,"
            " requester_id, owner_id, chat_id, correlation_id, created_at)"
            " VALUES (?, ?, 'agent_to_user', ?, 'immediate', 'responded',"
            " ?, ?, ?, ?, ?)"
        )
        self._conn.execute(
            _sql,
            (
                msg_id,
                agent_id,
                content,
                requester_id,
                owner_id,
                chat_id,
                correlation_id,
                now,
            ),
        )
        self._conn.commit()
        return {
            "id": msg_id,
            "agent_id": agent_id,
            "direction": "agent_to_user",
            "content": content,
            "mode": "immediate",
            "status": "responded",
            "created_at": now,
            "requester_id": requester_id,
            "owner_id": owner_id,
            "chat_id": chat_id,
            "correlation_id": correlation_id,
        }

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> dict:
        tool_calls = None
        try:
            raw = row["tool_calls"]
        except (IndexError, KeyError):
            raw = None
        if raw:
            try:
                tool_calls = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                tool_calls = None
        return {
            "id": row["id"],
            "agent_id": row["agent_id"],
            "direction": row["direction"],
            "content": row["content"],
            "mode": row["mode"],
            "status": row["status"],
            "created_at": row["created_at"],
            "tool_calls": tool_calls,
            "requester_id": str(row["requester_id"] or "").strip() or None,
            "owner_id": str(row["owner_id"] or "").strip() or None,
            "chat_id": str(row["chat_id"] or "").strip() or None,
            "correlation_id": str(row["correlation_id"] or "").strip() or None,
        }

    # ── Learning log ──────────────────────────────────────────

    @_db_locked
    def add_learning_log(
        self,
        agent_id: str,
        event_type: str,
        description: str = "",
        data: dict | None = None,
    ) -> dict:
        log_id = uuid4().hex[:16]
        now = time.time()
        self._conn.execute(
            "INSERT INTO agent_learning_log"
            " (id, agent_id, event_type, description, data, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (log_id, agent_id, event_type, description, json.dumps(data or {}), now),
        )
        self._conn.commit()
        return {
            "id": log_id,
            "agent_id": agent_id,
            "event_type": event_type,
            "description": description,
            "data": data or {},
            "created_at": now,
        }

    @_db_locked
    def list_learning_log(self, agent_id: str, limit: int = 50) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM agent_learning_log"
            " WHERE agent_id = ? ORDER BY created_at DESC LIMIT ?",
            (agent_id, limit),
        ).fetchall()
        return [
            {
                "id": r["id"],
                "agent_id": r["agent_id"],
                "event_type": r["event_type"],
                "description": r["description"],
                "data": json.loads(r["data"] or "{}"),
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    # ── Row converters ────────────────────────────────────────────

    @staticmethod
    def _row_to_agent(row: sqlite3.Row) -> Dict[str, Any]:
        config_raw = row["config_json"]
        config = json.loads(config_raw) if config_raw else {}
        owner_id = ""
        try:
            owner_id = str(row["owner_id"] or "").strip()
        except (IndexError, KeyError):
            pass
        if not owner_id:
            owner_id = str(
                config.get("_openjarvis_owner_id")
                or config.get("_openjarvis_requester_id")
                or ""
            ).strip()
        return {
            "id": row["id"],
            "name": row["name"],
            "agent_type": row["agent_type"],
            "config": config,
            "owner_id": owner_id or None,
            "status": row["status"],
            "summary_memory": row["summary_memory"] or "",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "total_tokens": row["total_tokens"] or 0,
            "total_cost": row["total_cost"] or 0.0,
            "total_runs": row["total_runs"] or 0,
            "last_run_at": row["last_run_at"],
            "last_activity_at": row["last_activity_at"],
            "stall_retries": row["stall_retries"] or 0,
            "current_activity": row["current_activity"] or "",
            "input_tokens": row["input_tokens"] or 0,
            "output_tokens": row["output_tokens"] or 0,
        }

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> Dict[str, Any]:
        progress_raw = row["progress_json"]
        findings_raw = row["findings_json"]
        return {
            "id": row["id"],
            "agent_id": row["agent_id"],
            "description": row["description"],
            "status": row["status"],
            "progress": json.loads(progress_raw) if progress_raw else {},
            "findings": json.loads(findings_raw) if findings_raw else [],
            "created_at": row["created_at"],
            "requester_id": str(row["requester_id"] or "").strip() or None,
            "owner_id": str(row["owner_id"] or "").strip() or None,
            "chat_id": str(row["chat_id"] or "").strip() or None,
            "correlation_id": str(row["correlation_id"] or "").strip() or None,
        }

    @staticmethod
    def _row_to_binding(row: sqlite3.Row) -> Dict[str, Any]:
        config_raw = row["config_json"]
        return {
            "id": row["id"],
            "agent_id": row["agent_id"],
            "channel_type": row["channel_type"],
            "config": json.loads(config_raw) if config_raw else {},
            "session_id": row["session_id"] or "",
            "routing_mode": row["routing_mode"] or "auto",
        }
