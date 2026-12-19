"""Personal assistant tools — alarms, timers, schedule, and PDF study quizzing.

All state is persisted in SQLite at ``~/.openjarvis/assistant.db`` (or
``$OPENJARVIS_HOME/assistant.db``). Alarms and timers schedule background
alerts via ``APScheduler`` and study PDFs are ingested via ``pypdf``.
"""

from __future__ import annotations

import atexit
import logging
import random
import re
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional

from openjarvis.core.paths import get_config_dir
from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

logger = logging.getLogger(__name__)

_SCHEDULER_LOCK = threading.Lock()
_SCHEDULER: Any = None
_ALERT_CALLBACK: Optional[Callable[[dict[str, Any]], None]] = None

_DURATION_PART_RE = re.compile(
    r"(?P<value>\d+(?:\.\d+)?)\s*"
    r"(?P<unit>hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b",
    re.IGNORECASE,
)

_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS alarms_timers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK(kind IN ('alarm', 'timer')),
    label TEXT NOT NULL,
    trigger_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'scheduled',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS schedule_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'general',
    start_time TEXT NOT NULL,
    end_time TEXT,
    location TEXT,
    notes TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS study_documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    source_path TEXT NOT NULL UNIQUE,
    page_count INTEGER NOT NULL,
    ingested_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS study_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES study_documents(id) ON DELETE CASCADE,
    page_number INTEGER NOT NULL,
    content TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_schedule_start ON schedule_events(start_time);
CREATE INDEX IF NOT EXISTS idx_study_chunks_doc ON study_chunks(document_id);
"""


def get_assistant_db_path(db_path: str | Path | None = None) -> Path:
    """Resolve the SQLite database path (default: ``~/.openjarvis/assistant.db``)."""
    if db_path is not None:
        return Path(db_path).expanduser().resolve()
    return get_config_dir() / "assistant.db"


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA_SQL)
    return conn


def _now_local() -> datetime:
    return datetime.now().astimezone()


def _parse_datetime(raw: str, *, allow_time_only: bool = False) -> datetime:
    """Parse an ISO-8601 datetime, ``YYYY-MM-DD HH:MM``, or clock time."""
    text = (raw or "").strip()
    if not text:
        raise ValueError("Time value cannot be empty.")

    now = _now_local()

    # Try standard ISO 8601 first (handles 'YYYY-MM-DDTHH:MM:SS', 'YYYY-MM-DD HH:MM', offsets).
    normalized = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=now.tzinfo)
        return parsed
    except ValueError:
        pass

    # Common date + time formats.
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d %I:%M %p",
        "%Y/%m/%d %H:%M",
        "%Y-%m-%d",
    ):
        try:
            parsed = datetime.strptime(text, fmt).replace(tzinfo=now.tzinfo)
            return parsed
        except ValueError:
            continue

    if allow_time_only:
        for fmt in ("%H:%M:%S", "%H:%M", "%I:%M:%S %p", "%I:%M %p", "%I %p"):
            try:
                t = datetime.strptime(text.upper(), fmt).time()
                candidate = now.replace(
                    hour=t.hour,
                    minute=t.minute,
                    second=t.second,
                    microsecond=0,
                )
                if candidate <= now:
                    candidate += timedelta(days=1)
                return candidate
            except ValueError:
                continue

    raise ValueError(
        f"Unrecognized date/time format: {raw!r}. "
        "Use ISO 8601 (e.g. '2026-12-12T08:30:00' or '2026-12-12 08:30')"
        + (" or clock time ('07:30', '7:30 PM')." if allow_time_only else ".")
    )


def _parse_duration_seconds(
    *,
    duration_seconds: Any = None,
    minutes: Any = None,
    duration: Any = None,
) -> float:
    """Resolve timer duration in seconds from flexible caller inputs."""
    total = 0.0
    if duration_seconds not in (None, ""):
        total += float(duration_seconds)
    if minutes not in (None, ""):
        total += float(minutes) * 60.0
    if duration not in (None, ""):
        raw = str(duration).strip()
        try:
            total += float(raw)
        except ValueError:
            matches = list(_DURATION_PART_RE.finditer(raw))
            if not matches:
                raise ValueError(
                    f"Could not parse duration {duration!r}. "
                    "Examples: '5m', '90s', '1h 30m', or pass duration_seconds."
                ) from None
            for m in matches:
                val = float(m.group("value"))
                unit = m.group("unit").lower()
                if unit.startswith("h"):
                    total += val * 3600.0
                elif unit.startswith("m"):
                    total += val * 60.0
                else:
                    total += val
    if total <= 0:
        raise ValueError("Timer duration must be greater than 0 seconds.")
    return total


def set_alert_callback(callback: Optional[Callable[[dict[str, Any]], None]]) -> None:
    """Register an optional hook called when an alarm/timer fires (useful for tests)."""
    global _ALERT_CALLBACK
    _ALERT_CALLBACK = callback


def _fire_alert(db_path_str: str, alert_id: int, kind: str, label: str) -> None:
    """Background APScheduler job executed when an alarm or timer fires."""
    fired_at = _now_local().isoformat(timespec="seconds")
    try:
        with _connect(Path(db_path_str)) as conn:
            conn.execute(
                "UPDATE alarms_timers SET status = 'fired' WHERE id = ?",
                (alert_id,),
            )
            conn.commit()
    except Exception:
        logger.debug("Failed to mark alert %s as fired", alert_id, exc_info=True)

    payload = {
        "id": alert_id,
        "kind": kind,
        "label": label,
        "fired_at": fired_at,
    }
    if _ALERT_CALLBACK is not None:
        try:
            _ALERT_CALLBACK(payload)
        except Exception:
            logger.debug("Alert callback error", exc_info=True)

    message = f"Pardon the interruption — your {kind} '{label}' is up."
    print(f"\n[Jarvis {kind.title()} #{alert_id}] {label} ({fired_at})")

    # Best-effort spoken notification (ElevenLabs -> local TTS -> silent fallback).
    try:
        from openjarvis.speech._tts_discovery import synthesize_with_fallback

        tts_result, backend_used, _ = synthesize_with_fallback(
            message,
            output_format="wav",
            allow_terminal_print=False,
        )
        if tts_result is not None and getattr(tts_result, "audio", None):
            try:
                from openjarvis.speech.voice_io import play_wav

                play_wav(tts_result.audio, sample_rate=tts_result.sample_rate)
            except Exception:
                logger.debug(
                    "Audio playback unavailable for alert (%s)",
                    backend_used,
                    exc_info=True,
                )
    except Exception:
        logger.debug("TTS alert skipped", exc_info=True)


def _get_scheduler() -> Any:
    """Return a lazily-started singleton APScheduler BackgroundScheduler."""
    global _SCHEDULER
    with _SCHEDULER_LOCK:
        if _SCHEDULER is not None and getattr(_SCHEDULER, "running", False):
            return _SCHEDULER
        from apscheduler.schedulers.background import BackgroundScheduler

        scheduler = BackgroundScheduler()
        scheduler.start()
        _SCHEDULER = scheduler

        def _shutdown() -> None:
            try:
                if scheduler.running:
                    scheduler.shutdown(wait=False)
            except Exception:
                pass

        atexit.register(_shutdown)
        return _SCHEDULER


def shutdown_alert_scheduler() -> None:
    """Stop the background alert scheduler cleanly (primarily for tests)."""
    global _SCHEDULER
    with _SCHEDULER_LOCK:
        if _SCHEDULER is not None:
            try:
                if getattr(_SCHEDULER, "running", False):
                    _SCHEDULER.shutdown(wait=False)
            except Exception:
                pass
            _SCHEDULER = None


# ---------------------------------------------------------------------------
# Alarm & Timer Tools
# ---------------------------------------------------------------------------


@ToolRegistry.register("set_alarm")
class SetAlarmTool(BaseTool):
    """Schedule a persistent alarm backed by SQLite and APScheduler."""

    tool_id = "set_alarm"

    def __init__(self, db_path: str | Path | None = None) -> None:
        self._db_path = db_path

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="set_alarm",
            description=(
                "Set a background alarm for a specific date/time (ISO 8601 or HH:MM). "
                "Persists to ~/.openjarvis/assistant.db and triggers an APScheduler alert."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "time": {
                        "type": "string",
                        "description": (
                            "Target alarm time: ISO 8601 (e.g. '2026-12-12T07:30:00') "
                            "or clock time (e.g. '07:30', '7:30 PM')."
                        ),
                    },
                    "label": {
                        "type": "string",
                        "description": "Optional label or reminder message for the alarm.",
                    },
                },
                "required": ["time"],
            },
            category="assistant",
        )

    def execute(self, **params: Any) -> ToolResult:
        raw_time = str(params.get("time", "")).strip()
        label = str(params.get("label", "") or "Alarm").strip()
        try:
            trigger_dt = _parse_datetime(raw_time, allow_time_only=True)
        except ValueError as exc:
            return ToolResult(tool_name=self.tool_id, content=str(exc), success=False)

        now = _now_local()
        if trigger_dt <= now:
            return ToolResult(
                tool_name=self.tool_id,
                content=f"Alarm time {trigger_dt.isoformat(timespec='seconds')} is in the past.",
                success=False,
            )

        db_path = get_assistant_db_path(self._db_path)
        created_at = now.isoformat(timespec="seconds")
        trigger_iso = trigger_dt.isoformat(timespec="seconds")

        with _connect(db_path) as conn:
            cur = conn.execute(
                "INSERT INTO alarms_timers (kind, label, trigger_at, status, created_at) "
                "VALUES ('alarm', ?, ?, 'scheduled', ?)",
                (label, trigger_iso, created_at),
            )
            alert_id = int(cur.lastrowid or 0)
            conn.commit()

        try:
            scheduler = _get_scheduler()
            job = scheduler.add_job(
                _fire_alert,
                trigger="date",
                run_date=trigger_dt,
                args=[str(db_path), alert_id, "alarm", label],
                id=f"alarm_{alert_id}",
                replace_existing=True,
            )
            job_id = job.id
        except ImportError:
            return ToolResult(
                tool_name=self.tool_id,
                content="APScheduler is not installed. Run: uv pip install apscheduler",
                success=False,
            )

        return ToolResult(
            tool_name=self.tool_id,
            content=f"Alarm #{alert_id} ('{label}') set for {trigger_iso}.",
            success=True,
            metadata={
                "id": alert_id,
                "job_id": job_id,
                "kind": "alarm",
                "label": label,
                "trigger_at": trigger_iso,
                "db_path": str(db_path),
            },
        )


@ToolRegistry.register("set_timer")
class SetTimerTool(BaseTool):
    """Start a countdown timer backed by SQLite and APScheduler."""

    tool_id = "set_timer"

    def __init__(self, db_path: str | Path | None = None) -> None:
        self._db_path = db_path

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="set_timer",
            description=(
                "Start a countdown timer using duration_seconds, minutes, or a duration "
                "string like '25m' or '90s'. Persists to ~/.openjarvis/assistant.db and "
                "fires an APScheduler background alert."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "duration_seconds": {
                        "type": "number",
                        "description": "Timer duration in seconds.",
                    },
                    "minutes": {
                        "type": "number",
                        "description": "Timer duration in minutes.",
                    },
                    "duration": {
                        "type": "string",
                        "description": "Human duration string such as '25m', '90s', or '1h 15m'.",
                    },
                    "label": {
                        "type": "string",
                        "description": "Optional label for the timer (e.g. 'Pomodoro study block').",
                    },
                },
            },
            category="assistant",
        )

    def execute(self, **params: Any) -> ToolResult:
        try:
            seconds = _parse_duration_seconds(
                duration_seconds=params.get("duration_seconds"),
                minutes=params.get("minutes"),
                duration=params.get("duration"),
            )
        except ValueError as exc:
            return ToolResult(tool_name=self.tool_id, content=str(exc), success=False)

        label = str(params.get("label", "") or "Timer").strip()
        now = _now_local()
        trigger_dt = now + timedelta(seconds=seconds)
        created_at = now.isoformat(timespec="seconds")
        trigger_iso = trigger_dt.isoformat(timespec="seconds")

        db_path = get_assistant_db_path(self._db_path)
        with _connect(db_path) as conn:
            cur = conn.execute(
                "INSERT INTO alarms_timers (kind, label, trigger_at, status, created_at) "
                "VALUES ('timer', ?, ?, 'scheduled', ?)",
                (label, trigger_iso, created_at),
            )
            alert_id = int(cur.lastrowid or 0)
            conn.commit()

        try:
            scheduler = _get_scheduler()
            job = scheduler.add_job(
                _fire_alert,
                trigger="date",
                run_date=trigger_dt,
                args=[str(db_path), alert_id, "timer", label],
                id=f"timer_{alert_id}",
                replace_existing=True,
            )
            job_id = job.id
        except ImportError:
            return ToolResult(
                tool_name=self.tool_id,
                content="APScheduler is not installed. Run: uv pip install apscheduler",
                success=False,
            )

        return ToolResult(
            tool_name=self.tool_id,
            content=(
                f"Timer #{alert_id} ('{label}') started for {seconds:.1f}s "
                f"(fires at {trigger_iso})."
            ),
            success=True,
            metadata={
                "id": alert_id,
                "job_id": job_id,
                "kind": "timer",
                "label": label,
                "duration_seconds": seconds,
                "trigger_at": trigger_iso,
                "db_path": str(db_path),
            },
        )


# ---------------------------------------------------------------------------
# Schedule Tools (Classes, Work Shifts, Deadlines)
# ---------------------------------------------------------------------------


@ToolRegistry.register("add_schedule_event")
class AddScheduleEventTool(BaseTool):
    """Add a class, work shift, deadline, or general event to SQLite."""

    tool_id = "add_schedule_event"

    def __init__(self, db_path: str | Path | None = None) -> None:
        self._db_path = db_path

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="add_schedule_event",
            description=(
                "Add a class, work shift, deadline, or general event to the persistent "
                "schedule database (~/.openjarvis/assistant.db)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Event title (e.g. 'Linear Algebra Lecture', 'Barista Shift').",
                    },
                    "start_time": {
                        "type": "string",
                        "description": "Start date/time in ISO 8601 or 'YYYY-MM-DD HH:MM'.",
                    },
                    "category": {
                        "type": "string",
                        "enum": ["class", "work", "deadline", "general"],
                        "description": "Event category (class, work, deadline, or general).",
                    },
                    "end_time": {
                        "type": "string",
                        "description": "Optional end date/time in ISO 8601 or 'YYYY-MM-DD HH:MM'.",
                    },
                    "location": {
                        "type": "string",
                        "description": "Optional room, building, or address.",
                    },
                    "notes": {
                        "type": "string",
                        "description": "Optional additional notes.",
                    },
                },
                "required": ["title", "start_time"],
            },
            category="assistant",
        )

    def execute(self, **params: Any) -> ToolResult:
        title = str(params.get("title", "")).strip()
        raw_start = str(params.get("start_time", "")).strip()
        category = str(params.get("category", "general") or "general").strip().lower()
        if category not in {"class", "work", "deadline", "general"}:
            category = "general"

        if not title:
            return ToolResult(
                tool_name=self.tool_id,
                content="Event title is required.",
                success=False,
            )

        try:
            start_dt = _parse_datetime(raw_start, allow_time_only=True)
        except ValueError as exc:
            return ToolResult(tool_name=self.tool_id, content=str(exc), success=False)

        end_iso: Optional[str] = None
        raw_end = str(params.get("end_time", "") or "").strip()
        if raw_end:
            try:
                end_dt = _parse_datetime(raw_end, allow_time_only=True)
            except ValueError as exc:
                return ToolResult(
                    tool_name=self.tool_id, content=str(exc), success=False
                )
            end_iso = end_dt.isoformat(timespec="seconds")

        location = str(params.get("location", "") or "").strip() or None
        notes = str(params.get("notes", "") or "").strip() or None
        start_iso = start_dt.isoformat(timespec="seconds")
        created_at = _now_local().isoformat(timespec="seconds")

        db_path = get_assistant_db_path(self._db_path)
        with _connect(db_path) as conn:
            cur = conn.execute(
                "INSERT INTO schedule_events "
                "(title, category, start_time, end_time, location, notes, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (title, category, start_iso, end_iso, location, notes, created_at),
            )
            event_id = int(cur.lastrowid or 0)
            conn.commit()

        details = f"[{category}] {title} at {start_iso}"
        if end_iso:
            details += f" -> {end_iso}"
        if location:
            details += f" @ {location}"

        return ToolResult(
            tool_name=self.tool_id,
            content=f"Added schedule event #{event_id}: {details}.",
            success=True,
            metadata={
                "id": event_id,
                "title": title,
                "category": category,
                "start_time": start_iso,
                "end_time": end_iso,
                "location": location,
                "notes": notes,
                "db_path": str(db_path),
            },
        )


@ToolRegistry.register("get_schedule")
class GetScheduleTool(BaseTool):
    """Retrieve upcoming or filtered schedule events (classes, shifts, deadlines)."""

    tool_id = "get_schedule"

    def __init__(self, db_path: str | Path | None = None) -> None:
        self._db_path = db_path

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="get_schedule",
            description=(
                "Query scheduled classes, work shifts, deadlines, and active alarms/timers "
                "from ~/.openjarvis/assistant.db."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": ["all", "class", "work", "deadline", "general"],
                        "description": "Filter by category (default 'all').",
                    },
                    "from_date": {
                        "type": "string",
                        "description": "Start date/time filter (e.g. '2026-12-12').",
                    },
                    "to_date": {
                        "type": "string",
                        "description": "End date/time filter (e.g. '2026-12-19').",
                    },
                    "include_past": {
                        "type": "boolean",
                        "description": "Include events earlier than now (default false).",
                    },
                    "include_alarms": {
                        "type": "boolean",
                        "description": "Also include scheduled alarms/timers (default true).",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum events to return (default 50).",
                    },
                },
            },
            category="assistant",
        )

    def execute(self, **params: Any) -> ToolResult:
        category = str(params.get("category", "all") or "all").strip().lower()
        from_date = str(params.get("from_date", "") or "").strip()
        to_date = str(params.get("to_date", "") or "").strip()
        include_past = bool(params.get("include_past", False))
        include_alarms = bool(params.get("include_alarms", True))
        limit = max(1, min(200, int(params.get("limit", 50) or 50)))

        clauses: list[str] = []
        args: list[Any] = []

        if category and category != "all":
            clauses.append("category = ?")
            args.append(category)

        if from_date:
            try:
                from_iso = _parse_datetime(from_date).isoformat(timespec="seconds")
            except ValueError as exc:
                return ToolResult(
                    tool_name=self.tool_id, content=str(exc), success=False
                )
            clauses.append("start_time >= ?")
            args.append(from_iso)
        elif not include_past:
            clauses.append("start_time >= ?")
            args.append(_now_local().isoformat(timespec="seconds"))

        if to_date:
            try:
                to_dt = _parse_datetime(to_date)
                if len(to_date) == 10:  # YYYY-MM-DD -> end of day
                    to_dt = to_dt.replace(hour=23, minute=59, second=59)
                to_iso = to_dt.isoformat(timespec="seconds")
            except ValueError as exc:
                return ToolResult(
                    tool_name=self.tool_id, content=str(exc), success=False
                )
            clauses.append("start_time <= ?")
            args.append(to_iso)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = (
            f"SELECT id, title, category, start_time, end_time, location, notes "
            f"FROM schedule_events {where} ORDER BY start_time ASC LIMIT ?"
        )
        args.append(limit)

        db_path = get_assistant_db_path(self._db_path)
        with _connect(db_path) as conn:
            events = [dict(row) for row in conn.execute(query, args).fetchall()]
            alarms: list[dict[str, Any]] = []
            if include_alarms:
                alarms = [
                    dict(row)
                    for row in conn.execute(
                        "SELECT id, kind, label, trigger_at, status "
                        "FROM alarms_timers WHERE status = 'scheduled' "
                        "ORDER BY trigger_at ASC LIMIT 25"
                    ).fetchall()
                ]

        lines: list[str] = []
        if events:
            lines.append("Schedule Events:")
            for ev in events:
                line = f"- #{ev['id']} [{ev['category']}] {ev['title']} — {ev['start_time']}"
                if ev.get("end_time"):
                    line += f" to {ev['end_time']}"
                if ev.get("location"):
                    line += f" ({ev['location']})"
                if ev.get("notes"):
                    line += f" | {ev['notes']}"
                lines.append(line)
        else:
            lines.append("No matching schedule events found.")

        if include_alarms and alarms:
            lines.append("\nActive Alarms & Timers:")
            for al in alarms:
                lines.append(
                    f"- #{al['id']} [{al['kind']}] {al['label']} — {al['trigger_at']}"
                )

        return ToolResult(
            tool_name=self.tool_id,
            content="\n".join(lines),
            success=True,
            metadata={
                "events": events,
                "alarms": alarms,
                "count": len(events),
                "db_path": str(db_path),
            },
        )


# ---------------------------------------------------------------------------
# Study PDF Ingestion & Quizzing Tools (pypdf + SQLite)
# ---------------------------------------------------------------------------


@ToolRegistry.register("ingest_study_pdf")
class IngestStudyPDFTool(BaseTool):
    """Extract lecture slide text from a PDF via pypdf and store in SQLite."""

    tool_id = "ingest_study_pdf"

    def __init__(self, db_path: str | Path | None = None) -> None:
        self._db_path = db_path

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="ingest_study_pdf",
            description=(
                "Extract text page-by-page from a study/lecture PDF using pypdf and "
                "store it in ~/.openjarvis/assistant.db for quizzing with quiz_me."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "file_path": {
                        "type": "string",
                        "description": "Path to the lecture slides or study PDF file.",
                    },
                    "title": {
                        "type": "string",
                        "description": "Optional course/lecture title (defaults to filename).",
                    },
                },
                "required": ["file_path"],
            },
            category="study",
            required_capabilities=["file:read"],
        )

    def execute(self, **params: Any) -> ToolResult:
        raw_path = str(params.get("file_path", "")).strip()
        if not raw_path:
            return ToolResult(
                tool_name=self.tool_id, content="file_path is required.", success=False
            )

        path = Path(raw_path).expanduser().resolve()
        if path.suffix.lower() != ".pdf":
            return ToolResult(
                tool_name=self.tool_id,
                content=f"Not a PDF file: {raw_path}",
                success=False,
            )

        from openjarvis.security.file_policy import is_sensitive_file

        if is_sensitive_file(path):
            return ToolResult(
                tool_name=self.tool_id,
                content=f"Access denied: {raw_path} is a sensitive file.",
                success=False,
            )

        if not path.is_file():
            return ToolResult(
                tool_name=self.tool_id,
                content=f"File not found: {raw_path}",
                success=False,
            )

        try:
            from pypdf import PdfReader
        except ImportError:
            return ToolResult(
                tool_name=self.tool_id,
                content="pypdf is not installed. Run: uv pip install pypdf",
                success=False,
            )

        try:
            reader = PdfReader(str(path))
            pages_text: list[tuple[int, str]] = []
            for idx, page in enumerate(reader.pages, start=1):
                extracted = (page.extract_text() or "").strip()
                if extracted:
                    pages_text.append((idx, extracted))
            total_pages = len(reader.pages)
        except Exception as exc:
            return ToolResult(
                tool_name=self.tool_id,
                content=f"Failed to read PDF '{path.name}': {exc}",
                success=False,
            )

        if not pages_text:
            return ToolResult(
                tool_name=self.tool_id,
                content=f"No extractable text found in '{path.name}' ({total_pages} pages).",
                success=False,
            )

        title = str(params.get("title", "") or path.stem).strip()
        ingested_at = _now_local().isoformat(timespec="seconds")
        db_path = get_assistant_db_path(self._db_path)

        with _connect(db_path) as conn:
            existing = conn.execute(
                "SELECT id FROM study_documents WHERE source_path = ?",
                (str(path),),
            ).fetchone()
            if existing:
                doc_id = int(existing["id"])
                conn.execute(
                    "UPDATE study_documents SET title = ?, page_count = ?, ingested_at = ? "
                    "WHERE id = ?",
                    (title, total_pages, ingested_at, doc_id),
                )
                conn.execute(
                    "DELETE FROM study_chunks WHERE document_id = ?", (doc_id,)
                )
            else:
                cur = conn.execute(
                    "INSERT INTO study_documents (title, source_path, page_count, ingested_at) "
                    "VALUES (?, ?, ?, ?)",
                    (title, str(path), total_pages, ingested_at),
                )
                doc_id = int(cur.lastrowid or 0)

            conn.executemany(
                "INSERT INTO study_chunks (document_id, page_number, content) VALUES (?, ?, ?)",
                [(doc_id, page_num, txt) for page_num, txt in pages_text],
            )
            conn.commit()

        total_chars = sum(len(txt) for _, txt in pages_text)
        return ToolResult(
            tool_name=self.tool_id,
            content=(
                f"Ingested '{title}' (document #{doc_id}): {len(pages_text)}/{total_pages} "
                f"pages with text ({total_chars:,} chars) saved to {db_path}."
            ),
            success=True,
            metadata={
                "document_id": doc_id,
                "title": title,
                "source_path": str(path),
                "page_count": total_pages,
                "pages_indexed": len(pages_text),
                "total_chars": total_chars,
                "db_path": str(db_path),
            },
        )


def _extract_candidate_facts(text: str) -> list[str]:
    """Split slide text into concise, quiz-worthy statements."""
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return []
    sentences = re.split(r"(?<=[.!?])\s+|\s*[\n•▪◦]\s*", cleaned)
    facts = [s.strip(" -•▪◦") for s in sentences if len(s.strip()) >= 25]
    return facts or [cleaned[:240]]


@ToolRegistry.register("quiz_me")
class QuizMeTool(BaseTool):
    """Retrieve stored study slide excerpts and generate structured quiz questions."""

    tool_id = "quiz_me"

    def __init__(self, db_path: str | Path | None = None) -> None:
        self._db_path = db_path

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="quiz_me",
            description=(
                "Generate study quiz questions and source excerpts from ingested lecture "
                "PDFs in ~/.openjarvis/assistant.db. Optionally filter by topic or document title."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "description": "Optional topic, keyword, or lecture title to quiz on.",
                    },
                    "num_questions": {
                        "type": "integer",
                        "description": "Number of quiz questions to generate (1-20, default 5).",
                    },
                    "difficulty": {
                        "type": "string",
                        "enum": ["easy", "medium", "hard"],
                        "description": "Target difficulty level (default 'medium').",
                    },
                },
            },
            category="study",
        )

    def execute(self, **params: Any) -> ToolResult:
        topic = str(params.get("topic", "") or "").strip()
        num_questions = max(1, min(20, int(params.get("num_questions", 5) or 5)))
        difficulty = str(params.get("difficulty", "medium") or "medium").strip().lower()
        if difficulty not in {"easy", "medium", "hard"}:
            difficulty = "medium"

        db_path = get_assistant_db_path(self._db_path)
        with _connect(db_path) as conn:
            if topic:
                pattern = f"%{topic}%"
                rows = conn.execute(
                    "SELECT d.id AS doc_id, d.title, c.page_number, c.content "
                    "FROM study_chunks c "
                    "JOIN study_documents d ON d.id = c.document_id "
                    "WHERE LOWER(d.title) LIKE LOWER(?) OR LOWER(c.content) LIKE LOWER(?) "
                    "ORDER BY d.id, c.page_number",
                    (pattern, pattern),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT d.id AS doc_id, d.title, c.page_number, c.content "
                    "FROM study_chunks c "
                    "JOIN study_documents d ON d.id = c.document_id "
                    "ORDER BY d.id, c.page_number"
                ).fetchall()

            docs = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, title, page_count FROM study_documents ORDER BY id"
                ).fetchall()
            ]

        if not rows:
            if not docs:
                return ToolResult(
                    tool_name=self.tool_id,
                    content=(
                        "No study PDFs have been ingested yet. "
                        "Use ingest_study_pdf with a lecture PDF path first."
                    ),
                    success=False,
                )
            available = ", ".join(d["title"] for d in docs)
            return ToolResult(
                tool_name=self.tool_id,
                content=(
                    f"No study material matched topic {topic!r}. "
                    f"Available documents: {available}."
                ),
                success=False,
            )

        # Build candidate items across matched slides.
        pool: list[dict[str, Any]] = []
        for row in rows:
            for fact in _extract_candidate_facts(row["content"]):
                pool.append(
                    {
                        "title": row["title"],
                        "page": int(row["page_number"]),
                        "excerpt": fact[:320],
                    }
                )

        sample_size = min(num_questions, len(pool))
        selected = (
            random.sample(pool, sample_size)
            if len(pool) > sample_size
            else pool[:sample_size]
        )

        prompt_style = {
            "easy": "Define or recall the key fact from this slide",
            "medium": "Explain the concept and how it works based on this slide",
            "hard": "Apply or compare this principle and explain why it matters",
        }[difficulty]

        lines = [
            f"Study Quiz Material ({sample_size} question(s), difficulty: {difficulty}"
            + (f", topic: {topic}" if topic else "")
            + "):",
            "Use the grounded slide excerpts below to ask the user one question at a time "
            "and check their answers against the reference notes.\n",
        ]
        questions_meta: list[dict[str, Any]] = []
        for idx, item in enumerate(selected, start=1):
            citation = f"{item['title']}, p. {item['page']}"
            lines.append(
                f"Q{idx} [{citation}] ({prompt_style}):\n"
                f"  Reference excerpt: {item['excerpt']}"
            )
            questions_meta.append(
                {
                    "number": idx,
                    "source": item["title"],
                    "page": item["page"],
                    "reference_excerpt": item["excerpt"],
                }
            )

        return ToolResult(
            tool_name=self.tool_id,
            content="\n".join(lines),
            success=True,
            metadata={
                "topic": topic or None,
                "difficulty": difficulty,
                "num_questions": sample_size,
                "questions": questions_meta,
                "db_path": str(db_path),
            },
        )


__all__ = [
    "AddScheduleEventTool",
    "GetScheduleTool",
    "IngestStudyPDFTool",
    "QuizMeTool",
    "SetAlarmTool",
    "SetTimerTool",
    "get_assistant_db_path",
    "set_alert_callback",
    "shutdown_alert_scheduler",
]
