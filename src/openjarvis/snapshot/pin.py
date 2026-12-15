"""Pin one snapshot text per conversation so the prompt prefix stays stable.

The chosen text lives in a ContextVar (like the request time zone) because the
web server shares one agent and one prompt builder across worker threads.
"""

from __future__ import annotations

import contextvars
import hashlib
import logging
import threading
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Callable, Iterator, Optional, Sequence

logger = logging.getLogger("openjarvis.snapshot")

REPIN_AFTER = timedelta(minutes=15)
IDLE_BEFORE_REPIN = timedelta(minutes=5)

_pinned: contextvars.ContextVar[str] = contextvars.ContextVar(
    "openjarvis_pinned_snapshot", default=""
)


def pinned_snapshot() -> str:
    """The snapshot text for the running turn, or "" when none is set."""
    return _pinned.get()


@contextmanager
def use_snapshot(text: str) -> Iterator[None]:
    token = _pinned.set(text)
    try:
        yield
    finally:
        _pinned.reset(token)


class ConversationPin:
    """The snapshot text of one conversation and when to replace it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._text: Optional[str] = None
        self._pinned_at: Optional[datetime] = None
        self._last_turn_end: Optional[datetime] = None

    def text_for_turn(self, render: Callable[[], str], now: datetime) -> str:
        with self._lock:
            if self._text is None or self._pinned_at is None or self._due(now):
                self._text = render()
                self._pinned_at = now
                self._last_turn_end = None
            return self._text

    def _due(self, now: datetime) -> bool:
        assert self._pinned_at is not None
        if now.date() != self._pinned_at.date():
            return True
        return (
            now - self._pinned_at > REPIN_AFTER
            and self._last_turn_end is not None
            and now - self._last_turn_end >= IDLE_BEFORE_REPIN
        )

    def turn_finished(self, now: datetime) -> None:
        with self._lock:
            self._last_turn_end = now


class WebPinStore:
    """Pins for web conversations, found by their first user message."""

    def __init__(
        self, max_entries: int = 256, ttl: timedelta = timedelta(hours=24)
    ) -> None:
        self._max = max_entries
        self._ttl = ttl
        self._lock = threading.Lock()
        self._entries: "OrderedDict[str, tuple[ConversationPin, datetime]]" = (
            OrderedDict()
        )

    def pin_for(
        self, messages: Sequence[tuple[str, str]], now: datetime
    ) -> ConversationPin:
        turns = [(r, c) for r, c in messages if r in ("user", "assistant")]
        first_user = next((c for r, c in turns if r == "user"), "")
        key = hashlib.sha256(first_user.encode("utf-8")).hexdigest()
        is_new = not any(r == "assistant" for r, _ in turns)
        with self._lock:
            for k in [
                k for k, (_, seen) in self._entries.items() if now - seen > self._ttl
            ]:
                del self._entries[k]
            entry = None if is_new else self._entries.get(key)
            pin = entry[0] if entry else ConversationPin()
            self._entries[key] = (pin, now)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max:
                self._entries.popitem(last=False)
            return pin


def _now(configured: str) -> datetime:
    """Now in the zone the snapshot is rendered in (request, configured, host)."""
    from openjarvis.prompt.time_context import resolve_timezone

    return datetime.now(resolve_timezone(configured)[1])


@contextmanager
def conversation_turn(
    pin: Optional[ConversationPin],
    render: Optional[Callable[[], str]] = None,
) -> Iterator[None]:
    """Pin the snapshot text for one agent run, then record the turn's end."""
    if pin is None:
        yield
        return
    configured = ""
    if render is None:
        from openjarvis.snapshot.service import get_snapshot_service

        service = get_snapshot_service()
        if service is None:
            yield
            return
        render = service.render
        configured = getattr(service, "timezone", "") or ""
    try:
        text: Optional[str] = pin.text_for_turn(render, _now(configured))
    except Exception as exc:
        logger.warning("snapshot render failed: %s", type(exc).__name__)
        text = None
    try:
        if text is None:
            yield
        else:
            with use_snapshot(text):
                yield
    finally:
        pin.turn_finished(_now(configured))
