"""Per-process background refresher for the conversation snapshot."""

from __future__ import annotations

import copy
import logging
import threading
import time
from concurrent.futures import Future
from datetime import date, datetime, timedelta
from datetime import time as dtime
from typing import Any, Callable, List, Optional

from openjarvis.core.config import JarvisConfig, SnapshotConfig
from openjarvis.snapshot import fetch
from openjarvis.snapshot.model import (
    CalendarData,
    InboxData,
    NotConnected,
    Snapshot,
    SourceState,
)
from openjarvis.snapshot.render import render_snapshot

logger = logging.getLogger(__name__)


def _short_error(exc: BaseException) -> str:
    """Status code or class name only: never a message, token or subject."""
    response = getattr(exc, "response", None)
    code = getattr(response, "status_code", None)
    if code is not None:
        return f"HTTP {code}"
    return type(exc).__name__


def _run_daemon(fn: Callable[[], Any]) -> Future:
    """Run fn on a daemon thread so a hung call never blocks process exit."""
    future: Future = Future()

    def target() -> None:
        try:
            future.set_result(fn())
        except BaseException as exc:  # noqa: BLE001 - handed to the waiter
            future.set_exception(exc)

    threading.Thread(
        target=target, name="openjarvis-snapshot-fetch", daemon=True
    ).start()
    return future


class SnapshotService:
    def __init__(
        self,
        cfg: SnapshotConfig,
        *,
        fetch_calendar: Callable[[datetime], CalendarData] = fetch.fetch_calendar,
        fetch_inbox: Callable[[int], InboxData] = fetch.fetch_inbox,
        now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
        timezone: str = "",
    ) -> None:
        self._cfg = cfg
        self._fetch_calendar = fetch_calendar
        self._fetch_inbox = fetch_inbox
        self._now = now
        self._timezone = timezone
        self._lock = threading.Lock()  # guards _state, _waiters
        self._refresh_lock = threading.Lock()  # one refresh at a time
        self._state = Snapshot(SourceState(), SourceState())
        # per source: (future, started) of a fetch that timed out and still runs
        self._hung: dict[str, tuple[Future, datetime]] = {}
        self._waiters: List[Future] = []
        # per source: when this process last changed it (calendar edit,
        # email deleted); data from a refresh begun before that is not used
        # to answer tool calls.
        self._changed: dict[str, datetime] = {}
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # -- lifecycle ------------------------------------------------------------

    def start(self) -> None:
        with self._lock:
            if self._stop.is_set() and self._thread is not None:
                return  # stopped for good
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop, name="openjarvis-snapshot", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=self._cfg.fetch_timeout_seconds + 2)

    def _loop(self) -> None:
        interval = max(1.0, self._cfg.refresh_minutes * 60)
        while not self._stop.is_set():
            # Clear first: a refresh_soon() after the swap keeps its wake.
            self._wake.clear()
            with self._lock:
                waiters, self._waiters = self._waiters, []
            try:
                self.refresh()
            except Exception as exc:  # noqa: BLE001 - keep the loop alive
                logger.warning("snapshot refresh crashed: %s", type(exc).__name__)
            for future in waiters:
                if not future.done():
                    future.set_result(None)
            if self._stop.is_set():
                break
            self._wake.wait(interval)
        with self._lock:
            waiters, self._waiters = self._waiters, []
        for future in waiters:
            if not future.done():
                future.set_result(None)

    # -- refreshing -------------------------------------------------------------

    def refresh_soon(self) -> Future:
        future: Future = Future()
        with self._lock:
            if self._stop.is_set():
                future.set_result(None)
                return future
            self._waiters.append(future)
        self.start()
        self._wake.set()
        return future

    def refresh(self) -> None:
        with self._refresh_lock:
            now = self._now()
            timeout = self._cfg.fetch_timeout_seconds
            jobs = {
                "calendar": lambda: self._fetch_calendar(now),
                "inbox": lambda: self._fetch_inbox(self._cfg.max_unread),
            }
            started = {}
            for name, job in jobs.items():
                hung = self._hung.get(name)
                if hung is not None and not hung[0].done():
                    continue
                self._hung.pop(name, None)
                started[name] = (_run_daemon(job), now)
            # Wait one shared deadline so the sources overlap.
            deadline = time.monotonic() + timeout
            results: dict[str, tuple[str, Any]] = {}
            for name in jobs:
                if name not in started:
                    since = self._hung[name][1]
                    results[name] = ("failed", f"no answer since {since:%H:%M}")
                    continue
                future, begun = started[name]
                try:
                    data = future.result(max(0.0, deadline - time.monotonic()))
                    results[name] = ("ok", data)
                except TimeoutError:
                    self._hung[name] = (future, begun)
                    results[name] = ("failed", "timed out")
                except NotConnected:
                    results[name] = ("not_connected", "")
                except Exception as exc:  # noqa: BLE001
                    results[name] = ("failed", _short_error(exc))
            with self._lock:
                for name, (status, payload) in results.items():
                    self._apply(getattr(self._state, name), name, status, payload, now)

    def _apply(
        self, state: SourceState, name: str, status: str, payload: Any, now: datetime
    ) -> None:
        was_failed = state.status == "failed"
        if status == "ok":
            state.status, state.data = "ok", payload
            state.last_success, state.failing_since, state.error = now, None, ""
            if was_failed:
                logger.info("snapshot %s recovered", name)
        elif status == "not_connected":
            state.status, state.failing_since, state.error = "not_connected", None, ""
        else:
            state.status, state.error = "failed", payload
            if state.failing_since is None:
                state.failing_since = now
            if not was_failed:
                logger.warning("snapshot %s refresh failed: %s", name, payload)

    # -- reading ----------------------------------------------------------------

    @property
    def timezone(self) -> str:
        """The configured time zone name ("" means the host's zone)."""
        return self._timezone

    def snapshot(self) -> Snapshot:
        with self._lock:
            return copy.deepcopy(self._state)

    def render(self, now: Optional[datetime] = None) -> str:
        if now is None:
            from openjarvis.prompt.time_context import resolve_timezone

            now = datetime.now(resolve_timezone(self._timezone)[1])
        return render_snapshot(
            self.snapshot(), now, stale_minutes=self._cfg.stale_minutes
        )

    # -- answering tool calls ---------------------------------------------------
    #
    # The read tools (calendar_list_events, calendar_get_events_today,
    # gmail_list_unread) ask these first. None means "not covered, call
    # Google": not refreshed yet, the last refresh failed, the data is older
    # than two refresh periods, this process changed the source since, or the
    # request reaches outside what the snapshot holds.

    def mark_changed(self, source: str) -> None:
        """Stop answering from ``source`` ("calendar" or "inbox") until the
        next refresh that starts after now."""
        with self._lock:
            self._changed[source] = self._now()

    def _fresh(self, name: str) -> Any:
        with self._lock:
            state: SourceState = getattr(self._state, name)
            taken = state.last_success
            if state.status != "ok" or state.data is None or taken is None:
                return None
            if self._now() - taken > timedelta(minutes=2 * self._cfg.refresh_minutes):
                return None
            changed = self._changed.get(name)
            if changed is not None and changed >= taken:
                return None
            return copy.deepcopy(state.data)

    def calendar_events(self, start: datetime, end: datetime) -> Optional[List[dict]]:
        """Events overlapping [start, end), as Google would list them, or None."""
        data: Optional[CalendarData] = self._fresh("calendar")
        if data is None or len(data.events) >= fetch.CALENDAR_PAGE:
            return None  # a full page may have been cut short
        if start < _local_midnight(data.first_day) or end > _local_midnight(
            data.last_day + timedelta(days=1)
        ):
            return None
        chosen = []
        for event in data.events:
            span = _event_span(event)
            if span is None:
                return None  # cannot tell whether it belongs: ask Google
            # Google: timeMin bounds the event end, timeMax the start, both
            # exclusive.
            if span[1] > start and span[0] < end:
                chosen.append(event)
        return chosen

    def unread_messages(self, limit: int) -> Optional[List[dict]]:
        """The newest ``limit`` unread inbox messages (Gmail metadata), or None."""
        data: Optional[InboxData] = self._fresh("inbox")
        if data is None:
            return None
        if limit <= len(data.messages) or data.listed_all:
            return data.messages[:limit]
        return None


def _local_midnight(day: date) -> datetime:
    return datetime.combine(day, dtime.min).astimezone()


def _event_span(event: dict) -> Optional[tuple[datetime, datetime]]:
    start, end = event.get("start") or {}, event.get("end") or {}
    try:
        if start.get("dateTime"):
            begin = _parse_moment(start["dateTime"])
            until = _parse_moment(end["dateTime"]) if end.get("dateTime") else begin
        elif start.get("date"):
            first = date.fromisoformat(start["date"])
            begin = _local_midnight(first)
            after = date.fromisoformat(end["date"]) if end.get("date") else first
            until = _local_midnight(max(after, first + timedelta(days=1)))
        else:
            return None
    except (TypeError, ValueError):
        return None
    if begin.tzinfo is None or until.tzinfo is None:
        return None
    return begin, until


def _parse_moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


_service: Optional[SnapshotService] = None
_service_lock = threading.Lock()


def start_snapshot_service(config: JarvisConfig) -> Optional[SnapshotService]:
    global _service
    if not config.snapshot.enabled:
        return None
    with _service_lock:
        if _service is None:
            from openjarvis.prompt.time_context import resolve_timezone

            tz = config.system_prompt.timezone
            _service = SnapshotService(
                config.snapshot,
                fetch_calendar=lambda now: fetch.fetch_calendar(now),
                fetch_inbox=lambda n: fetch.fetch_inbox(n),
                now=lambda: datetime.now(resolve_timezone(tz)[1]),
                timezone=tz,
            )
            _service.start()
        return _service


def get_snapshot_service() -> Optional[SnapshotService]:
    return _service


def request_refresh(source: Optional[str] = None) -> None:
    """Refresh soon; with ``source``, also stop answering tool calls from it
    until that refresh lands (this process just changed it)."""
    service = _service
    if service is not None:
        if source is not None:
            service.mark_changed(source)
        service.refresh_soon()


__all__ = [
    "SnapshotService",
    "start_snapshot_service",
    "get_snapshot_service",
    "request_refresh",
]
