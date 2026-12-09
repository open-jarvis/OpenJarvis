"""Decide when Jarvis should ring the user ahead of calendar events."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Set

logger = logging.getLogger(__name__)

CALL_LOG = Path("~/.openjarvis/discord_calls.json")


@dataclass(frozen=True)
class DueEvent:
    key: str
    title: str
    start: datetime
    location: str = ""

    def announcement(self, now: datetime) -> str:
        minutes = max(0, round((self.start - now).total_seconds() / 60))
        when = self.start.astimezone().strftime("%H:%M")
        lead = "now" if minutes == 0 else f"in {minutes} minutes"
        text = f"Reminder: {self.title} starts {lead}, at {when}."
        if self.location:
            text += f" Location: {self.location}."
        return text


def parse_hhmm(value: str) -> time:
    hours, _, minutes = value.strip().partition(":")
    return time(int(hours), int(minutes or 0))


def in_quiet_hours(now: datetime, start: str, end: str) -> bool:
    begin, finish = parse_hhmm(start), parse_hhmm(end)
    current = now.time()
    if begin == finish:
        return False
    if begin < finish:
        return begin <= current < finish
    return current >= begin or current < finish


def _start(event: Dict[str, Any]) -> datetime | None:
    raw = event.get("start", {}).get("dateTime")
    if not raw:
        return None  # all-day event
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _declined(event: Dict[str, Any]) -> bool:
    return any(
        a.get("self") and a.get("responseStatus") == "declined"
        for a in event.get("attendees", [])
    )


def due_events(
    events: Iterable[Dict[str, Any]],
    now: datetime,
    minutes_before: int,
    already_called: Set[str],
) -> List[DueEvent]:
    """Timed events starting within ``minutes_before`` that weren't rung yet."""
    due: List[DueEvent] = []
    lead = timedelta(minutes=minutes_before)
    for event in events:
        start = _start(event)
        if start is None or event.get("status") == "cancelled" or _declined(event):
            continue
        key = f"{event.get('id', '')}@{start.isoformat()}"
        if key in already_called:
            continue
        if start - lead <= now < start:
            due.append(
                DueEvent(
                    key=key,
                    title=event.get("summary") or "An event",
                    start=start,
                    location=event.get("location", "") or "",
                )
            )
    return sorted(due, key=lambda e: e.start)


def fetch_upcoming(minutes_ahead: int) -> List[Dict[str, Any]]:
    """Events across the user's selected calendars starting soon."""
    from openjarvis.connectors.gcalendar import (
        GCalendarConnector,
        _gcal_api_calendars_list,
        _gcal_api_events_list,
    )
    from openjarvis.connectors.google_auth import call_with_refresh

    connector = GCalendarConnector()
    if not connector.is_connected():
        return []
    path = connector._credentials_path
    now = datetime.now().astimezone()
    window = {
        "time_min": now.isoformat(timespec="seconds"),
        "time_max": (now + timedelta(minutes=minutes_ahead)).isoformat(
            timespec="seconds"
        ),
    }
    calendars = call_with_refresh(_gcal_api_calendars_list, path).get("items", [])
    ids = [c["id"] for c in calendars if c.get("id") and c.get("selected", True)]
    events: List[Dict[str, Any]] = []
    for cal_id in ids or ["primary"]:
        try:
            resp = call_with_refresh(_gcal_api_events_list, path, cal_id, **window)
        except Exception:  # noqa: BLE001 - one broken calendar shouldn't stop calls
            logger.warning("Could not read calendar %s", cal_id, exc_info=True)
            continue
        events.extend(resp.get("items", []))
    return events


class CallLog:
    """Remember which events were already rung, across restarts."""

    def __init__(self, path: Path = CALL_LOG) -> None:
        self.path = path.expanduser()
        self._entries: Dict[str, str] = {}
        try:
            self._entries = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._entries = {}

    def keys(self) -> Set[str]:
        return set(self._entries)

    def add(self, key: str, now: datetime) -> None:
        self._entries[key] = now.isoformat()
        cutoff = now - timedelta(days=2)
        self._entries = {
            k: v
            for k, v in self._entries.items()
            if datetime.fromisoformat(v) >= cutoff
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self._entries), encoding="utf-8")
