"""Apple Calendar connector — reads directly from the macOS Calendar SQLite database.

No API calls, no OAuth, no app-specific password.  Opens
``~/Library/Group Containers/group.com.apple.calendar/Calendar.sqlitedb``
in read-only mode and yields one :class:`Document` per upcoming event.

Requires **Full Disk Access** granted to the terminal / app in
System Settings → Privacy & Security → Full Disk Access.

Timestamp notes
---------------
The Calendar database stores timestamps as seconds since the Apple epoch
of 2001-01-01 00:00:00 UTC (same convention as Apple Contacts).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from openjarvis.connectors._stubs import BaseConnector, Document, SyncStatus
from openjarvis.core.registry import ConnectorRegistry
from openjarvis.tools._stubs import ToolSpec

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_CAL_DB = (
    Path.home()
    / "Library"
    / "Group Containers"
    / "group.com.apple.calendar"
    / "Calendar.sqlitedb"
)

# Apple epoch: 2001-01-01 00:00:00 UTC
_APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)

# Default lookahead window for digest
_DEFAULT_DAYS_AHEAD = 7
_DEFAULT_DAYS_BEHIND = 1


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _apple_ts(seconds: float) -> datetime:
    return _APPLE_EPOCH + timedelta(seconds=seconds)


def _to_apple_ts(dt: datetime) -> float:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (dt - _APPLE_EPOCH).total_seconds()


def _open_db(path: Path) -> sqlite3.Connection | None:
    try:
        return sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.OperationalError:
        return None


# ---------------------------------------------------------------------------
# SQL
# ---------------------------------------------------------------------------

_EVENT_COLUMNS = """\
SELECT
    ci.ROWID,
    ci.summary,
    ci.description,
    ci.start_date,
    ci.end_date,
    ci.all_day,
    ci.start_tz,
    ci.location_id,
    ci.has_attendees,
    ci.last_modified,
    ci.UUID,
    c.title  AS calendar_title,
    c.color  AS calendar_color,
    0 AS is_occurrence
"""

_EVENTS_QUERY = (
    _EVENT_COLUMNS
    + """\
FROM CalendarItem ci
JOIN Calendar c ON ci.calendar_id = c.ROWID
WHERE ci.start_date BETWEEN ? AND ?
  AND ci.summary IS NOT NULL
  AND ci.hidden = 0
ORDER BY ci.start_date ASC
"""
)


def _build_events_with_occurrences_query(
    master_start_expr: str,
    occurrence_start_expr: str,
) -> str:
    return (
        _EVENT_COLUMNS
        + f"""\
FROM CalendarItem ci
JOIN Calendar c ON ci.calendar_id = c.ROWID
WHERE ci.start_date BETWEEN ? AND ?
  AND ci.summary IS NOT NULL
  AND ci.hidden = 0
  AND NOT EXISTS (
      SELECT 1
      FROM OccurrenceCache master_oc
      WHERE master_oc.event_id = ci.ROWID
        AND {master_start_expr} = ci.start_date
  )
UNION
SELECT
    ci.ROWID,
    ci.summary,
    ci.description,
    {occurrence_start_expr} AS start_date,
    oc.occurrence_end_date AS end_date,
    ci.all_day,
    ci.start_tz,
    ci.location_id,
    ci.has_attendees,
    ci.last_modified,
    ci.UUID,
    c.title AS calendar_title,
    c.color AS calendar_color,
    1 AS is_occurrence
FROM OccurrenceCache oc
JOIN CalendarItem ci ON oc.event_id = ci.ROWID
JOIN Calendar c ON oc.calendar_id = c.ROWID
WHERE oc.occurrence_end_date >= ?
  AND {occurrence_start_expr} <= ?
  AND ci.summary IS NOT NULL
  AND ci.hidden = 0
ORDER BY start_date ASC
"""
    )


_EVENTS_WITH_OCCURRENCES_QUERY = _build_events_with_occurrences_query(
    "master_oc.occurrence_start_date",
    "oc.occurrence_start_date",
)
_EVENTS_WITH_COALESCED_OCCURRENCES_QUERY = _build_events_with_occurrences_query(
    "COALESCE(master_oc.occurrence_start_date, master_oc.occurrence_date)",
    "COALESCE(oc.occurrence_start_date, oc.occurrence_date)",
)
_EVENTS_WITH_OCCURRENCE_DATE_QUERY = _build_events_with_occurrences_query(
    "master_oc.occurrence_date",
    "oc.occurrence_date",
)

_LOCATION_QUERY = """\
SELECT title, address FROM Location WHERE ROWID = ?
"""

_SEARCH_QUERY = """\
SELECT
    ci.ROWID,
    ci.summary,
    ci.description,
    ci.start_date,
    ci.end_date,
    ci.all_day,
    ci.start_tz,
    ci.UUID,
    c.title AS calendar_title
FROM CalendarItem ci
JOIN Calendar c ON ci.calendar_id = c.ROWID
WHERE ci.summary LIKE ?
  AND ci.hidden = 0
ORDER BY ci.start_date DESC
LIMIT ?
"""


# ---------------------------------------------------------------------------
# AppleCalendarConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("apple_calendar")
class AppleCalendarConnector(BaseConnector):
    """Connector that reads events from the macOS Calendar SQLite database.

    Parameters
    ----------
    db_path:
        Path to ``Calendar.sqlitedb``.  Defaults to the system location.
    days_ahead:
        How many days into the future to fetch (default: 7).
    days_behind:
        How many days into the past to fetch (default: 1).
    """

    connector_id = "apple_calendar"
    display_name = "Apple Calendar"
    auth_type = "local"

    def __init__(
        self,
        db_path: str = "",
        days_ahead: int = _DEFAULT_DAYS_AHEAD,
        days_behind: int = _DEFAULT_DAYS_BEHIND,
    ) -> None:
        self._db_path = Path(db_path) if db_path else _CAL_DB
        self._days_ahead = days_ahead
        self._days_behind = days_behind
        self._items_synced = 0
        self._items_total = 0
        self._last_sync: Optional[datetime] = None

    def is_connected(self) -> bool:
        return self._db_path.exists()

    def disconnect(self) -> None:
        pass

    def _fetch_location(self, conn: sqlite3.Connection, loc_id: int | None) -> str:
        if not loc_id:
            return ""
        row = conn.execute(_LOCATION_QUERY, (loc_id,)).fetchone()
        if not row:
            return ""
        parts = [p for p in (row[0], row[1]) if p]
        return ", ".join(parts)

    def _build_content(self, row: tuple, location: str) -> str:
        (
            _rowid,
            summary,
            description,
            start_ts,
            end_ts,
            all_day,
            start_tz,
            _loc_id,
            has_attendees,
            _last_mod,
            _uuid,
            cal_title,
            _color,
            _is_occurrence,
        ) = row

        start_dt, end_dt = self._display_datetimes(
            start_ts, end_ts, start_tz, bool(all_day)
        )

        # ``%-d``/``%-I`` are glibc extensions and raise ValueError on Windows.
        # Build the no-leading-zero parts explicitly so the output is identical
        # on every platform.
        def _hour_minute(dt) -> str:
            hour = dt.hour % 12 or 12
            return f"{hour}:{dt.minute:02d} {dt.strftime('%p')}"

        day_label = f"{start_dt.strftime('%A, %B')} {start_dt.day} {start_dt.year}"
        if all_day:
            date_str = f"{day_label} (all day)"
        else:
            date_str = f"{day_label} at {_hour_minute(start_dt)}"
            if end_dt:
                date_str += f" – {_hour_minute(end_dt)}"
            if start_tz and start_tz != "_float":
                date_str += f" ({start_tz})"

        lines = [summary, f"Date: {date_str}", f"Calendar: {cal_title}"]
        if location:
            lines.append(f"Location: {location}")
        if description and description.strip():
            lines.append(f"Notes: {description.strip()}")
        if has_attendees:
            lines.append("Attendees: yes")

        return "\n".join(lines)

    @staticmethod
    def _display_datetimes(
        start_ts: float,
        end_ts: float | None,
        start_tz: str | None,
        all_day: bool,
    ) -> tuple[datetime, datetime | None]:
        """Preserve Apple Calendar wall-clock semantics for event timestamps."""
        start_dt = _apple_ts(start_ts)
        end_dt = _apple_ts(end_ts) if end_ts else None
        if all_day:
            # All-day values encode calendar dates, not instants. Converting
            # them through the machine timezone can move the displayed date.
            return start_dt.replace(tzinfo=None), (
                end_dt.replace(tzinfo=None) if end_dt else None
            )
        if not start_tz or start_tz == "_float":
            # Floating events likewise carry a wall time with no timezone.
            return start_dt.replace(tzinfo=None), (
                end_dt.replace(tzinfo=None) if end_dt else None
            )
        try:
            zone = ZoneInfo(start_tz)
        except ZoneInfoNotFoundError:
            return start_dt, end_dt
        return start_dt.astimezone(zone), end_dt.astimezone(zone) if end_dt else None

    @staticmethod
    def _events_query(conn: sqlite3.Connection) -> tuple[str, tuple[int, ...]]:
        """Select a query shape supported by the current Calendar schema."""
        occurrence_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(OccurrenceCache)")
        }
        base_required = {
            "event_id",
            "calendar_id",
            "occurrence_end_date",
        }
        if base_required <= occurrence_columns:
            has_start = "occurrence_start_date" in occurrence_columns
            has_date = "occurrence_date" in occurrence_columns
            if has_start and has_date:
                return _EVENTS_WITH_COALESCED_OCCURRENCES_QUERY, (0, 1, 0, 1)
            if has_start:
                return _EVENTS_WITH_OCCURRENCES_QUERY, (0, 1, 0, 1)
            if has_date:
                return _EVENTS_WITH_OCCURRENCE_DATE_QUERY, (0, 1, 0, 1)
        return _EVENTS_QUERY, (0, 1)

    def sync(
        self,
        *,
        since: Optional[datetime] = None,
        cursor: Optional[str] = None,
    ) -> Iterator[Document]:
        conn = _open_db(self._db_path)
        if conn is None:
            # An absent database is an empty sync. If the source exists but
            # cannot be read, SyncEngine must keep its last good checkpoint.
            if self._db_path.exists():
                raise sqlite3.OperationalError(
                    "Apple Calendar database is unavailable."
                )
            return

        now = datetime.now(tz=timezone.utc)
        window_start = now - timedelta(days=self._days_behind)
        window_end = now + timedelta(days=self._days_ahead)

        start_ts = _to_apple_ts(window_start)
        end_ts = _to_apple_ts(window_end)

        try:
            query, parameter_order = self._events_query(conn)
            bounds = (start_ts, end_ts)
            parameters = tuple(bounds[index] for index in parameter_order)
            rows = conn.execute(query, parameters).fetchall()
            self._items_total = len(rows)
            synced = 0

            for row in rows:
                (
                    rowid,
                    summary,
                    description,
                    start_date,
                    end_date,
                    all_day,
                    start_tz,
                    loc_id,
                    has_attendees,
                    last_mod,
                    uuid,
                    cal_title,
                    color,
                    is_occurrence,
                ) = row

                timestamp = _apple_ts(last_mod) if last_mod else _apple_ts(start_date)
                if since is not None:
                    since_utc = (
                        since if since.tzinfo else since.replace(tzinfo=timezone.utc)
                    )
                    if timestamp < since_utc:
                        continue

                location = self._fetch_location(conn, loc_id)
                content = self._build_content(row, location)
                start_dt, _ = self._display_datetimes(
                    start_date, end_date, start_tz, bool(all_day)
                )

                meta: Dict[str, Any] = {
                    "summary": summary,
                    "calendar": cal_title,
                    "start": start_dt.isoformat(),
                    "all_day": bool(all_day),
                    "location": location,
                    "has_attendees": bool(has_attendees),
                }

                yield Document(
                    doc_id=(
                        f"apple_calendar:{uuid or rowid}:{int(start_date)}"
                        if is_occurrence
                        else f"apple_calendar:{uuid or rowid}"
                    ),
                    source="apple_calendar",
                    doc_type="calendar_event",
                    content=content,
                    title=summary,
                    author=cal_title,
                    timestamp=timestamp,
                    metadata=meta,
                )
                synced += 1

            self._items_synced = synced

        finally:
            conn.close()

        self._last_sync = datetime.now(tz=timezone.utc)

    def sync_status(self) -> SyncStatus:
        return SyncStatus(
            state="idle",
            items_synced=self._items_synced,
            items_total=self._items_total,
            last_sync=self._last_sync,
        )

    def mcp_tools(self) -> List[ToolSpec]:
        return [
            ToolSpec(
                name="calendar_upcoming",
                description=(
                    "Return upcoming Apple Calendar events. "
                    "Reads directly from the local macOS Calendar database."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "days_ahead": {
                            "type": "integer",
                            "description": "Number of days ahead to look (default: 7)",
                            "default": 7,
                        },
                    },
                },
                category="knowledge",
            ),
            ToolSpec(
                name="calendar_search",
                description="Search Apple Calendar events by title keyword.",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Keyword to search in event titles",
                        },
                        "max_results": {
                            "type": "integer",
                            "description": "Maximum results to return",
                            "default": 20,
                        },
                    },
                    "required": ["query"],
                },
                category="knowledge",
            ),
        ]
