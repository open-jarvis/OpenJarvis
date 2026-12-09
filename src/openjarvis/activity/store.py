"""Shared activity journal behind the Overview dashboard.

Every Jarvis process (``jarvis serve``, ``jarvis chat``/voice, the Discord
bridge) writes what it is doing to one SQLite file in the config directory,
so the dashboard served by ``jarvis serve`` sees work done anywhere. Jarvis
reports multi-step jobs as *tasks* (title, progress, current step, log) with
the ``dashboard_*`` tools; tool calls and finished exchanges are recorded as
*events* automatically (see :mod:`openjarvis.activity.recorder`).

Connections are short-lived and the database runs in WAL mode, so several
processes can write at once.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterator, Optional

TASK_STATUSES = ("active", "completed", "failed", "cancelled")
EVENT_LEVELS = ("info", "success", "warning", "error")

# Rows kept; older ones are pruned on write.
_MAX_EVENTS = 2000
_MAX_TASKS = 300
_MAX_TEXT = 500
# An active task untouched this long is shown as stale, not running.
STALE_TASK_SECONDS = 30 * 60

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    level TEXT NOT NULL,
    message TEXT NOT NULL,
    task_id TEXT
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    subtitle TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    progress REAL,
    step TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS tasks_updated ON tasks(updated_at);
CREATE TABLE IF NOT EXISTS ui_commands (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value REAL NOT NULL
);
"""

UI_ACTIONS = ("navigate", "reload_layout")
# Open dashboard tabs poll for commands; one counts as open this long after.
UI_SEEN_SECONDS = 8.0
# Commands older than this are dropped instead of replayed to a new tab.
_UI_COMMAND_TTL = 30.0


def _clip(text: Any, limit: int = _MAX_TEXT) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _clamp_progress(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    if 0 < number <= 1 and not float(number).is_integer():
        number *= 100  # a 0-1 fraction
    return max(0.0, min(100.0, number))


@dataclass
class ActivityEvent:
    id: int
    ts: float
    source: str
    kind: str
    level: str
    message: str
    task_id: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ActivityTask:
    id: str
    title: str
    subtitle: str
    source: str
    status: str
    progress: Optional[float]
    step: str
    summary: str
    created_at: float
    updated_at: float
    log: list[ActivityEvent] = field(default_factory=list)

    @property
    def stale(self) -> bool:
        return (
            self.status == "active"
            and time.time() - self.updated_at > STALE_TASK_SECONDS
        )

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["log"] = [e.to_dict() for e in self.log]
        data["stale"] = self.stale
        return data


def default_db_path() -> Path:
    from openjarvis.core.config import get_config_dir

    return Path(get_config_dir()) / "activity.db"


class ActivityStore:
    """Read and write the activity journal."""

    def __init__(self, path: Optional[Path | str] = None) -> None:
        self.path = Path(path) if path is not None else default_db_path()
        self._init_lock = threading.Lock()
        self._ready = False

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._init_lock:
            if not self._ready:
                self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), timeout=5.0)
        try:
            conn.row_factory = sqlite3.Row
            if not self._ready:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.executescript(_SCHEMA)
                self._ready = True
                try:
                    self.path.chmod(0o600)
                except OSError:
                    pass
            yield conn
            conn.commit()
        finally:
            conn.close()

    # -- events -------------------------------------------------------------

    def log(
        self,
        message: str,
        *,
        source: str = "jarvis",
        kind: str = "note",
        level: str = "info",
        task_id: Optional[str] = None,
    ) -> int:
        text = _clip(message)
        if not text:
            raise ValueError("message is empty")
        if level not in EVENT_LEVELS:
            level = "info"
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO events (ts, source, kind, level, message, task_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (time.time(), _clip(source, 40), _clip(kind, 40), level, text, task_id),
            )
            conn.execute(
                "DELETE FROM events WHERE id <= ?",
                ((cur.lastrowid or 0) - _MAX_EVENTS,),
            )
            return int(cur.lastrowid or 0)

    def events(self, limit: int = 50, *, since_id: int = 0) -> list[ActivityEvent]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM events WHERE id > ? ORDER BY id DESC LIMIT ?",
                (since_id, max(1, min(limit, 500))),
            ).fetchall()
        return [ActivityEvent(**dict(r)) for r in rows]

    # -- tasks --------------------------------------------------------------

    def start_task(
        self, title: str, *, subtitle: str = "", source: str = "jarvis"
    ) -> ActivityTask:
        title = _clip(title, 160)
        if not title:
            raise ValueError("title is empty")
        now = time.time()
        task_id = uuid.uuid4().hex[:12]
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO tasks (id, title, subtitle, source, status, progress, "
                "step, created_at, updated_at) VALUES (?, ?, ?, ?, 'active', NULL, "
                "'', ?, ?)",
                (task_id, title, _clip(subtitle, 160), _clip(source, 40), now, now),
            )
            conn.execute(
                "DELETE FROM tasks WHERE id IN (SELECT id FROM tasks "
                "ORDER BY updated_at DESC LIMIT -1 OFFSET ?)",
                (_MAX_TASKS,),
            )
        self.log(f"Started: {title}", source=source, kind="task", task_id=task_id)
        task = self.get_task(task_id)
        assert task is not None
        return task

    def update_task(
        self,
        task_id: str,
        *,
        progress: Any = None,
        step: Optional[str] = None,
        note: Optional[str] = None,
        status: Optional[str] = None,
        summary: Optional[str] = None,
    ) -> ActivityTask:
        task = self.get_task(task_id)
        if task is None:
            raise KeyError(task_id)
        if status is not None and status not in TASK_STATUSES:
            raise ValueError(f"status must be one of {', '.join(TASK_STATUSES)}")
        new_progress = _clamp_progress(progress)
        if new_progress is None:
            new_progress = task.progress
        if status == "completed":
            new_progress = 100.0
        with self._connect() as conn:
            conn.execute(
                "UPDATE tasks SET progress = ?, step = ?, status = ?, summary = ?, "
                "updated_at = ? WHERE id = ?",
                (
                    new_progress,
                    _clip(step, 240) if step is not None else task.step,
                    status or task.status,
                    _clip(summary, 400) if summary is not None else task.summary,
                    time.time(),
                    task_id,
                ),
            )
        if note:
            self.log(note, source=task.source, kind="task", task_id=task_id)
        if status and status != task.status and status != "active":
            level = {"completed": "success", "failed": "error"}.get(status, "warning")
            self.log(
                f"{status.capitalize()}: {task.title}",
                source=task.source,
                kind="task",
                level=level,
                task_id=task_id,
            )
        updated = self.get_task(task_id)
        assert updated is not None
        return updated

    def get_task(self, task_id: str, *, log_limit: int = 8) -> Optional[ActivityTask]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if row is None:
                return None
            log_rows = conn.execute(
                "SELECT * FROM events WHERE task_id = ? ORDER BY id DESC LIMIT ?",
                (task_id, log_limit),
            ).fetchall()
        task = ActivityTask(**dict(row))
        task.log = [ActivityEvent(**dict(r)) for r in log_rows]
        return task

    def tasks(self, limit: int = 20) -> list[ActivityTask]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id FROM tasks ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(limit, 200)),),
            ).fetchall()
        return [t for r in rows if (t := self.get_task(r["id"])) is not None]

    def active_tasks(self) -> list[ActivityTask]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id FROM tasks WHERE status = 'active' ORDER BY updated_at DESC"
            ).fetchall()
        return [t for r in rows if (t := self.get_task(r["id"])) is not None]

    def latest_active_task(
        self, source: Optional[str] = None
    ) -> Optional[ActivityTask]:
        for task in self.active_tasks():
            if source is None or task.source == source:
                return task
        return None

    # -- commands for open dashboard tabs ---------------------------------

    def push_ui_command(self, action: str, target: str = "") -> int:
        if action not in UI_ACTIONS:
            raise ValueError(f"action must be one of {', '.join(UI_ACTIONS)}")
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM ui_commands WHERE ts < ?", (now - _UI_COMMAND_TTL,)
            )
            cur = conn.execute(
                "INSERT INTO ui_commands (ts, action, target) VALUES (?, ?, ?)",
                (now, action, _clip(target, 400)),
            )
            return int(cur.lastrowid or 0)

    def ui_commands(self, after_id: int) -> tuple[list[dict[str, Any]], int]:
        """Commands newer than ``after_id`` plus the newest id; marks a tab seen.

        ``after_id`` < 0 (a tab that just opened) returns no commands, only
        the cursor, so a new tab never replays old commands.
        """
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES ('ui_seen', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (now,),
            )
            latest = conn.execute("SELECT MAX(id) FROM ui_commands").fetchone()[0] or 0
            if after_id < 0:
                return [], int(latest)
            rows = conn.execute(
                "SELECT id, action, target FROM ui_commands WHERE id > ? AND ts >= ? "
                "ORDER BY id",
                (after_id, now - _UI_COMMAND_TTL),
            ).fetchall()
        return [dict(r) for r in rows], int(latest)

    def ui_open(self) -> bool:
        """True when a dashboard tab polled recently."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = 'ui_seen'"
            ).fetchone()
        return bool(row) and time.time() - float(row[0]) < UI_SEEN_SECONDS

    def snapshot(self, *, events: int = 30, tasks: int = 10) -> dict[str, Any]:
        """Everything the Overview needs in one read."""
        active = [t for t in self.active_tasks() if not t.stale]
        return {
            "active_tasks": [t.to_dict() for t in active],
            "tasks": [t.to_dict() for t in self.tasks(tasks)],
            "events": [e.to_dict() for e in self.events(events)],
        }


_default: Optional[ActivityStore] = None
_default_lock = threading.Lock()
# The surface this process serves ("chat", "voice", "discord", "server"),
# used when Jarvis reports through the dashboard tools.
_process_source = "jarvis"


def set_process_source(source: str) -> None:
    global _process_source
    _process_source = source or "jarvis"


def process_source() -> str:
    return _process_source


def get_activity_store() -> ActivityStore:
    global _default
    with _default_lock:
        if _default is None:
            _default = ActivityStore()
        return _default


def set_activity_store(store: Optional[ActivityStore]) -> None:
    """Replace the process-wide store (tests)."""
    global _default
    with _default_lock:
        _default = store


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)
