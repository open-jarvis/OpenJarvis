"""Data shapes for the conversation snapshot."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, List, Literal, Optional


class NotConnected(Exception):
    """The Google connector for a source has not been set up."""


@dataclass
class SourceState:
    status: Literal["loading", "ok", "failed", "not_connected"] = "loading"
    data: Any = None  # last good CalendarData / InboxData
    last_success: Optional[datetime] = None
    failing_since: Optional[datetime] = None
    error: str = ""  # short, no secrets, e.g. "timed out", "HTTP 401"


@dataclass
class CalendarData:
    events: List[dict]
    first_day: date
    last_day: date


@dataclass
class EmailHeader:
    received: datetime
    sender: str  # already cleaned
    subject: str  # already cleaned


@dataclass
class InboxData:
    unread_total: int
    newest: List[EmailHeader] = field(default_factory=list)
    # Raw Gmail metadata of every listed message, newest first, so
    # gmail_list_unread can answer from the snapshot with the same text
    # (IDs included) as a live call. Never rendered into the prompt.
    messages: List[dict] = field(default_factory=list)
    # True when the listing returned every unread inbox message.
    listed_all: bool = False


@dataclass
class Snapshot:
    calendar: SourceState
    inbox: SourceState
