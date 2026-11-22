"""Open the WhatsApp Mac app before a morning digest so it can sync.

The app downloads new messages only while it is running. This stays on the
host: it is not an agent tool, so the unattended tool allowlist never sees it.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

logger = logging.getLogger(__name__)

_LEAD = timedelta(minutes=15)
_OPEN_ARGV = ["open", "-g", "-a", "WhatsApp"]
# One entry per digest slot (task id + next_run). Process-local: opening an
# app that is already running is harmless, so a restart may open it again.
_opened_slots: set[str] = set()
_lock = threading.Lock()


def maybe_open_whatsapp_for_digest(
    tasks,
    *,
    now: datetime,
    open_fn: Callable[..., Any] = subprocess.run,
) -> bool:
    """Open WhatsApp when an active morning digest runs within 15 minutes.

    Darwin only; other platforms return False without launching anything.
    Each slot is opened at most once. Returns True when this call issued the
    open. If *open_fn* raises, the slot stays unmarked so the next poll retries.
    """
    if sys.platform != "darwin":
        return False
    pending = _pending_slots(tasks, _as_utc(now))
    if not pending:
        return False
    with _lock:
        fresh = [slot for slot in pending if slot not in _opened_slots]
        if not fresh:
            return False
        # ``open -g`` starts the app without stealing focus. A non-zero status
        # still consumes the slot: retrying every poll would repeat the failure.
        result = open_fn(_OPEN_ARGV)
        code = getattr(result, "returncode", 0)
        if code:
            logger.warning("WhatsApp warmup exited %s", code)
        else:
            logger.info("Opened WhatsApp ahead of the morning digest")
        _opened_slots.update(fresh)
    return True


def _pending_slots(tasks, now: datetime) -> list[str]:
    slots: list[str] = []
    for task in tasks:
        status, agent, raw_next, task_id = _fields(task)
        if status != "active" or agent != "morning_digest":
            continue
        next_run = _parse_next_run(raw_next)
        if next_run is None:
            continue
        delta = next_run - now
        if timedelta(0) <= delta <= _LEAD:
            slots.append(f"{task_id}:{next_run.isoformat()}")
    return slots


def _fields(task: Any) -> tuple[str, str, Any, str]:
    if isinstance(task, dict):
        return (
            str(task.get("status") or ""),
            str(task.get("agent") or ""),
            task.get("next_run"),
            str(task.get("id") or ""),
        )
    return (
        str(getattr(task, "status", "") or ""),
        str(getattr(task, "agent", "") or ""),
        getattr(task, "next_run", None),
        str(getattr(task, "id", "") or ""),
    )


def _parse_next_run(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return _as_utc(value)
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        logger.warning("Ignoring unreadable digest next_run %r", value)
        return None
    return _as_utc(parsed)


def _as_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)
