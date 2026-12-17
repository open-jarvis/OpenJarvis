"""SQLite-backed trace storage."""

from __future__ import annotations

import base64
import json
import re
import sqlite3
import threading
from functools import wraps
from pathlib import Path
from typing import Any, List, Optional

from openjarvis.core.events import Event, EventBus, EventType
from openjarvis.core.types import StepType, Trace, TraceStep


def _json_default(value: Any) -> str:
    """Store bytes (e.g. Gemini thought_signature on tool calls) as base64 text."""
    if isinstance(value, (bytes, bytearray)):
        return base64.b64encode(bytes(value)).decode("ascii")
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


_CREATE_TRACES = """\
CREATE TABLE IF NOT EXISTS traces (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id             TEXT    NOT NULL UNIQUE,
    query                TEXT    NOT NULL DEFAULT '',
    agent                TEXT    NOT NULL DEFAULT '',
    model                TEXT    NOT NULL DEFAULT '',
    engine               TEXT    NOT NULL DEFAULT '',
    result               TEXT    NOT NULL DEFAULT '',
    outcome              TEXT,
    feedback             REAL,
    started_at           REAL    NOT NULL DEFAULT 0.0,
    ended_at             REAL    NOT NULL DEFAULT 0.0,
    total_tokens         INTEGER NOT NULL DEFAULT 0,
    total_latency_seconds REAL   NOT NULL DEFAULT 0.0,
    owner_id             TEXT    NOT NULL DEFAULT 'rest:local',
    requester_id         TEXT    NOT NULL DEFAULT 'rest:local',
    metadata             TEXT    NOT NULL DEFAULT '{}',
    messages             TEXT    NOT NULL DEFAULT '[]'
);
"""

_CREATE_OWNER_STARTED_INDEX = """\
CREATE INDEX IF NOT EXISTS idx_traces_owner_started
ON traces(owner_id, started_at DESC);
"""

_CREATE_REQUESTER_STARTED_INDEX = """\
CREATE INDEX IF NOT EXISTS idx_traces_requester_started
ON traces(requester_id, started_at DESC);
"""

_CREATE_STEPS = """\
CREATE TABLE IF NOT EXISTS trace_steps (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id         TEXT    NOT NULL,
    step_index       INTEGER NOT NULL,
    step_type        TEXT    NOT NULL,
    timestamp        REAL    NOT NULL DEFAULT 0.0,
    duration_seconds REAL    NOT NULL DEFAULT 0.0,
    input            TEXT    NOT NULL DEFAULT '{}',
    output           TEXT    NOT NULL DEFAULT '{}',
    metadata         TEXT    NOT NULL DEFAULT '{}',
    FOREIGN KEY (trace_id) REFERENCES traces(trace_id)
);
"""

_CREATE_FTS = """\
CREATE VIRTUAL TABLE IF NOT EXISTS traces_fts USING fts5(
    trace_id, query, result, agent,
    content='traces',
    content_rowid='rowid',
    tokenize='unicode61'
);
"""

_FTS_SYNC_INSERT = """\
CREATE TRIGGER IF NOT EXISTS traces_fts_ai AFTER INSERT ON traces BEGIN
    INSERT INTO traces_fts(rowid, trace_id, query, result, agent)
    VALUES (new.rowid, new.trace_id, new.query, new.result, new.agent);
END;
"""

# The delete/update halves of the FTS5 external-content sync pair. Without
# them a row removed from `traces` keeps its index entry: the stored strings
# are not retained (external content), but the full inverted index is, so
# every token of the deleted query and result stays matchable and present in
# the file, and reads through the index start failing with "missing row N
# from content table". Nothing in-tree deletes traces today, but there is no
# retention either, so operators prune by hand — and that is the path that
# breaks.
_FTS_SYNC_DELETE = """\
CREATE TRIGGER IF NOT EXISTS traces_fts_ad AFTER DELETE ON traces BEGIN
    INSERT INTO traces_fts(traces_fts, rowid, trace_id, query, result, agent)
    VALUES ('delete', old.rowid, old.trace_id, old.query, old.result, old.agent);
END;
"""

# Currently defensive: the only UPDATE in this module touches `feedback`,
# which is not indexed. It matters the moment anything updates an indexed
# column, and costs nothing until then.
_FTS_SYNC_UPDATE = """\
CREATE TRIGGER IF NOT EXISTS traces_fts_au AFTER UPDATE ON traces BEGIN
    INSERT INTO traces_fts(traces_fts, rowid, trace_id, query, result, agent)
    VALUES ('delete', old.rowid, old.trace_id, old.query, old.result, old.agent);
    INSERT INTO traces_fts(rowid, trace_id, query, result, agent)
    VALUES (new.rowid, new.trace_id, new.query, new.result, new.agent);
END;
"""

_INSERT_TRACE = """\
INSERT INTO traces (
    trace_id, query, agent, model, engine, result,
    outcome, feedback, started_at, ended_at,
    total_tokens, total_latency_seconds, owner_id, requester_id,
    metadata, messages
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_INSERT_STEP = """\
INSERT INTO trace_steps (
    trace_id, step_index, step_type, timestamp,
    duration_seconds, input, output, metadata
) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
"""

_LOCAL_REQUESTER_ID = "rest:local"

_TRACE_SELECT_COLUMNS = ", ".join(
    [
        "trace_id",
        "query",
        "agent",
        "model",
        "engine",
        "result",
        "outcome",
        "feedback",
        "started_at",
        "ended_at",
        "total_tokens",
        "total_latency_seconds",
        "metadata",
        "messages",
        "owner_id",
        "requester_id",
    ]
)


def _db_locked(func):
    """Serialize access to the connection shared by trace worker threads."""

    @wraps(func)
    def wrapped(self, *args, **kwargs):
        with self._db_lock:
            return func(self, *args, **kwargs)

    return wrapped


class TraceStore:
    """Append-only SQLite store for interaction traces."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = (
            ":memory:"
            if str(db_path) == ":memory:"
            else str(Path(db_path).expanduser())
        )
        if self._db_path != ":memory:":
            from openjarvis.security.file_utils import secure_create

            secure_create(Path(self._db_path))
        # The AgenticRunner dispatches agent work to a ThreadPoolExecutor
        # (for Playwright compat), so trace writes may originate from a
        # different thread than the one that opened the connection.
        # check_same_thread=False permits that use, but WAL does not serialize
        # operations on one connection, so use a lock too.
        self._db_lock = threading.RLock()
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute(_CREATE_TRACES)
        self._conn.execute(_CREATE_STEPS)
        self._conn.execute(_CREATE_FTS)
        self._conn.execute(_FTS_SYNC_INSERT)
        # Databases created before the delete/update triggers existed carry an
        # index with entries for rows that may already be gone. Detect that
        # case once — by the absence of the delete trigger — and rebuild, so a
        # stale index does not outlive the fix.
        needs_fts_rebuild = (
            self._conn.execute(
                "SELECT 1 FROM sqlite_master "
                "WHERE type='trigger' AND name='traces_fts_ad'"
            ).fetchone()
            is None
        )
        self._conn.execute(_FTS_SYNC_DELETE)
        self._conn.execute(_FTS_SYNC_UPDATE)
        # Migrations for legacy databases created before new trace fields.
        self._ensure_trace_column(
            "messages",
            "TEXT NOT NULL DEFAULT '[]'",
        )
        self._ensure_trace_column(
            "owner_id",
            f"TEXT NOT NULL DEFAULT '{_LOCAL_REQUESTER_ID}'",
        )
        self._ensure_trace_column(
            "requester_id",
            f"TEXT NOT NULL DEFAULT '{_LOCAL_REQUESTER_ID}'",
        )
        self._conn.execute(
            "UPDATE traces SET owner_id = COALESCE(NULLIF(TRIM(owner_id), ''), "
            "NULLIF(TRIM(requester_id), ''), ?) "
            "WHERE owner_id IS NULL OR TRIM(owner_id) = ''",
            (_LOCAL_REQUESTER_ID,),
        )
        self._conn.execute(
            "UPDATE traces SET requester_id = COALESCE(NULLIF(TRIM(requester_id), ''), "
            "NULLIF(TRIM(owner_id), ''), ?) "
            "WHERE requester_id IS NULL OR TRIM(requester_id) = ''",
            (_LOCAL_REQUESTER_ID,),
        )
        self._conn.execute(_CREATE_OWNER_STARTED_INDEX)
        self._conn.execute(_CREATE_REQUESTER_STARTED_INDEX)
        if needs_fts_rebuild:
            self._conn.execute("INSERT INTO traces_fts(traces_fts) VALUES('rebuild')")
        self._conn.commit()

    def _ensure_trace_column(self, column: str, definition: str) -> None:
        columns = {
            str(r[1]).strip()
            for r in self._conn.execute("PRAGMA table_info(traces)").fetchall()
        }
        if column in columns:
            return
        self._conn.execute(f"ALTER TABLE traces ADD COLUMN {column} {definition}")

    @_db_locked
    def save(self, trace: Trace) -> None:
        """Persist a complete trace with all its steps.

        ``trace_id`` is a primary key: saving a second, different trace under
        an existing id raises ``sqlite3.IntegrityError`` (the external-corpus
        adapter relies on this to surface duplicate record ids). The server
        avoids re-saving the same trace by keeping the ``TraceCollector`` the
        single writer — see ``server/app.py`` — rather than swallowing
        collisions here.
        """
        try:
            from openjarvis.tools.request_context import (
                is_shared_personal_principal,
                is_synthetic_principal,
            )

            if (
                is_shared_personal_principal(trace.requester_id)
                or is_shared_personal_principal(trace.owner_id)
                or is_synthetic_principal(trace.requester_id)
                or is_synthetic_principal(trace.owner_id)
            ):
                return
        except Exception:
            if any(
                str(value or "")
                .strip()
                .startswith(
                    ("rest:key:", "synthetic:", "process:", "daemon:", "worker:")
                )
                or str(value or "").strip() == "household:shared"
                for value in (trace.requester_id, trace.owner_id)
            ):
                return
        with self._conn:
            self._conn.execute(
                _INSERT_TRACE,
                (
                    trace.trace_id,
                    trace.query,
                    trace.agent,
                    trace.model,
                    trace.engine,
                    trace.result,
                    trace.outcome,
                    trace.feedback,
                    trace.started_at,
                    trace.ended_at,
                    trace.total_tokens,
                    trace.total_latency_seconds,
                    trace.owner_id,
                    trace.requester_id,
                    json.dumps(trace.metadata, default=_json_default),
                    json.dumps(trace.messages, default=_json_default),
                ),
            )
            for idx, step in enumerate(trace.steps):
                self._conn.execute(
                    _INSERT_STEP,
                    (
                        trace.trace_id,
                        idx,
                        step.step_type.value
                        if isinstance(step.step_type, StepType)
                        else step.step_type,
                        step.timestamp,
                        step.duration_seconds,
                        json.dumps(step.input, default=_json_default),
                        json.dumps(step.output, default=_json_default),
                        json.dumps(step.metadata, default=_json_default),
                    ),
                )

    @_db_locked
    def get(
        self,
        trace_id: str,
        *,
        owner_id: Optional[str] = None,
        requester_id: Optional[str] = None,
    ) -> Optional[Trace]:
        """Retrieve a trace by id, or ``None`` if not found."""
        clauses = ["trace_id = ?"]
        params: list[Any] = [trace_id]
        identity_clauses, identity_params = self._identity_clauses(
            owner_id=owner_id,
            requester_id=requester_id,
            table_alias="",
        )
        clauses.extend(identity_clauses)
        params.extend(identity_params)
        where = " AND ".join(clauses)
        row = self._conn.execute(
            f"SELECT {_TRACE_SELECT_COLUMNS} FROM traces WHERE {where}",
            params,
        ).fetchone()
        if row is None:
            return None
        return self._row_to_trace(row)

    @_db_locked
    def list_traces(
        self,
        *,
        agent: Optional[str] = None,
        model: Optional[str] = None,
        outcome: Optional[str] = None,
        since: Optional[float] = None,
        until: Optional[float] = None,
        owner_id: Optional[str] = None,
        requester_id: Optional[str] = None,
        limit: int = 100,
    ) -> List[Trace]:
        """Query traces with optional filters."""
        clauses: List[str] = []
        params: List[Any] = []
        if agent is not None:
            clauses.append("agent = ?")
            params.append(agent)
        if model is not None:
            clauses.append("model = ?")
            params.append(model)
        if outcome is not None:
            clauses.append("outcome = ?")
            params.append(outcome)
        if since is not None:
            clauses.append("started_at >= ?")
            params.append(since)
        if until is not None:
            clauses.append("started_at <= ?")
            params.append(until)
        identity_clauses, identity_params = self._identity_clauses(
            owner_id=owner_id,
            requester_id=requester_id,
            table_alias="",
        )
        clauses.extend(identity_clauses)
        params.extend(identity_params)
        where = " AND ".join(clauses) if clauses else "1=1"
        sql = (
            f"SELECT {_TRACE_SELECT_COLUMNS} FROM traces "
            f"WHERE {where} ORDER BY started_at DESC LIMIT ?"
        )
        params.append(limit)
        rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_trace(r) for r in rows]

    @_db_locked
    def count(self) -> int:
        """Return the total number of stored traces."""
        row = self._conn.execute("SELECT COUNT(*) FROM traces").fetchone()
        return row[0] if row else 0

    @_db_locked
    def search(
        self,
        query: str,
        *,
        agent: str | None = None,
        owner_id: str | None = None,
        requester_id: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Full-text search across traces. Optionally filter by agent.

        Parameters
        ----------
        query: Plain-text search query (FTS5 punctuation is handled internally).
        agent: Restrict results to traces recorded by this agent.
        limit: Maximum number of results to return.
        """
        terms = re.findall(r"\w+", query)
        if not terms:
            return []
        fts_query = " OR ".join(f'"{term}"' for term in terms)

        sql = (
            "SELECT t.trace_id, t.query, t.result, t.agent, t.model, t.outcome,"
            " t.started_at "
            "FROM traces_fts f JOIN traces t ON f.rowid = t.rowid "
            "WHERE traces_fts MATCH ?"
        )
        params: list[Any] = [fts_query]
        if agent:
            sql += " AND t.agent = ?"
            params.append(agent)
        identity_clauses, identity_params = self._identity_clauses(
            owner_id=owner_id,
            requester_id=requester_id,
            table_alias="t",
        )
        if identity_clauses:
            sql += " AND " + " AND ".join(identity_clauses)
            params.extend(identity_params)
        sql += " ORDER BY rank LIMIT ?"
        params.append(limit)
        rows = self._conn.execute(sql, params).fetchall()
        return [
            {
                "trace_id": r[0],
                "query": r[1],
                "result": r[2],
                "agent": r[3],
                "model": r[4],
                "outcome": r[5],
                "started_at": r[6],
            }
            for r in rows
        ]

    def subscribe_to_bus(self, bus: EventBus) -> None:
        """Subscribe to ``TRACE_COMPLETE`` events on *bus*."""
        bus.subscribe(EventType.TRACE_COMPLETE, self._on_event)

    def _on_event(self, event: Event) -> None:
        trace = event.data.get("trace")
        if isinstance(trace, Trace):
            self.save(trace)

    @_db_locked
    def update_feedback(
        self,
        trace_id: str,
        score: float,
        *,
        owner_id: Optional[str] = None,
        requester_id: Optional[str] = None,
    ) -> bool:
        """Update feedback for a trace, optionally scoped by owner/requester."""
        owner_scope = str(owner_id or "").strip() if owner_id is not None else None
        requester_scope = (
            str(requester_id or "").strip() if requester_id is not None else None
        )
        if owner_scope == "":
            owner_scope = None
        if requester_scope == "":
            requester_scope = None
        clauses = ["trace_id = ?"]
        params: list[Any] = [trace_id]
        identity_clauses, identity_params = self._identity_clauses(
            owner_id=owner_scope,
            requester_id=requester_scope,
            table_alias="",
        )
        clauses.extend(identity_clauses)
        params.extend(identity_params)
        where = " AND ".join(clauses)
        cursor = self._conn.execute(
            f"UPDATE traces SET feedback = ? WHERE {where}",
            [score, *params],
        )
        self._conn.commit()
        return cursor.rowcount > 0

    @_db_locked
    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self._conn.close()

    def _identity_clauses(
        self,
        *,
        owner_id: Optional[str],
        requester_id: Optional[str],
        table_alias: str,
    ) -> tuple[list[str], list[Any]]:
        prefix = f"{table_alias}." if table_alias else ""
        clauses: list[str] = []
        params: list[Any] = []
        if owner_id is not None:
            clauses.append(f"{prefix}owner_id = ?")
            params.append(owner_id)
        if requester_id is not None:
            clauses.append(f"{prefix}requester_id = ?")
            params.append(requester_id)
        return clauses, params

    # -- internal helpers ------------------------------------------------------

    @_db_locked
    def _row_to_trace(self, row: tuple) -> Trace:
        """Convert a traces table row + its steps into a Trace object."""
        trace_id = row[0]
        step_rows = self._conn.execute(
            "SELECT * FROM trace_steps WHERE trace_id = ? ORDER BY step_index",
            (trace_id,),
        ).fetchall()
        steps = [
            TraceStep(
                step_type=StepType(sr[3]),
                timestamp=sr[4],
                duration_seconds=sr[5],
                input=json.loads(sr[6]),
                output=json.loads(sr[7]),
                metadata=json.loads(sr[8]),
            )
            for sr in step_rows
        ]
        messages_raw = row[13] if len(row) > 13 else "[]"
        owner_id = row[14] if len(row) > 14 else _LOCAL_REQUESTER_ID
        requester_id = row[15] if len(row) > 15 else owner_id
        return Trace(
            trace_id=trace_id,
            query=row[1],
            agent=row[2],
            model=row[3],
            engine=row[4],
            result=row[5],
            outcome=row[6],
            feedback=row[7],
            started_at=row[8],
            ended_at=row[9],
            total_tokens=row[10],
            total_latency_seconds=row[11],
            owner_id=str(owner_id or "").strip() or _LOCAL_REQUESTER_ID,
            requester_id=str(requester_id or "").strip()
            or str(owner_id or "").strip()
            or _LOCAL_REQUESTER_ID,
            metadata=json.loads(row[12]),
            messages=json.loads(messages_raw),
            steps=steps,
        )

    @_db_locked
    def _fetchall(self, sql: str = "SELECT * FROM traces") -> list:
        return self._conn.execute(sql).fetchall()


__all__ = ["TraceStore"]
