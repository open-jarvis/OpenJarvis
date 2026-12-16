"""Barge-in epochs for voice turns, and truthful outcomes for started actions.

Each user turn gets a :class:`VoiceEpoch`.  Beginning a new one invalidates the
previous one: its event and audio pipeline is cancelled and closed, and it can
no longer start a side effect.  An action the provider has already been asked to
perform is not part of that pipeline, so interrupting the turn never cancels it.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import TypeVar

from openjarvis.tools.approval_store import (
    STATUS_APPROVED,
    STATUS_EXECUTED,
    STATUS_FAILED,
    STATUS_STARTED,
    ApprovalStore,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")
_END = object()

_OUTCOME_MESSAGES = {
    STATUS_EXECUTED: "The approved action was completed.",
    STATUS_FAILED: "The approved action failed.",
    STATUS_STARTED: "The approved action was started, but it is not confirmed yet.",
    # Also covers a run that failed and was left for a retry.
    STATUS_APPROVED: "The approved action is not confirmed as done.",
}


class StaleVoiceTurnError(RuntimeError):
    """Raised when an invalidated turn tries to persist or act."""


class VoiceEpoch:
    """The right of one user turn to produce output and start side effects."""

    def __init__(self, number: int, lock: threading.RLock) -> None:
        self.number = number
        self.invalidated = asyncio.Event()
        self._lock = lock
        self._current = True

    @property
    def current(self) -> bool:
        return self._current

    def run_if_current(self, action: Callable[[], T]) -> T:
        """Run ``action`` only while this turn is current.

        ``action`` is a short synchronous step such as saving a result or
        claiming an action.  A new turn cannot begin while it runs, also when
        this is called from a worker thread.
        """
        with self._lock:
            if not self._current:
                raise StaleVoiceTurnError(f"voice epoch {self.number} is stale")
            return action()


class _Output:
    """A guarded pipeline and the read that may be pending on it."""

    def __init__(self, epoch: VoiceEpoch, source: AsyncIterator) -> None:
        self.epoch = epoch
        self.source = source
        self.pending: asyncio.Task | None = None
        self._closing: asyncio.Task | None = None
        self.abandoned = False  # did not close in time; not waited for again
        # One context for every read and the close, as if a single task
        # consumed the source: ContextVar tokens stay valid.
        self._context = contextvars.copy_context()

    def read(self) -> asyncio.Task:
        async def next_item():
            return await anext(self.source, _END)

        self.pending = asyncio.get_running_loop().create_task(
            next_item(), context=self._context
        )
        return self.pending

    def close(self) -> asyncio.Task:
        if self._closing is None:
            self._closing = asyncio.get_running_loop().create_task(
                self._close(), context=self._context
            )
        return self._closing

    async def _close(self) -> None:
        if self.pending is not None:
            self.pending.cancel()
            await asyncio.wait({self.pending})
            if not self.pending.cancelled():
                self.pending.exception()  # retrieved: the turn is over
        aclose = getattr(self.source, "aclose", None)
        if aclose is not None:
            try:
                await aclose()
            except Exception as exc:
                logger.debug("voice pipeline close failed (%s)", type(exc).__name__)


class VoiceTurnCoordinator:
    """Own the cancellation epoch of one Voice Session.

    Call :meth:`begin` when the user starts a new turn, then read that turn's
    preparation and audio through :meth:`guard`.
    """

    def __init__(self, *, stop_timeout: float = 0.5) -> None:
        self._stop_timeout = stop_timeout
        self._lock = threading.RLock()
        self._epoch: VoiceEpoch | None = None
        self._outputs: set[_Output] = set()

    async def begin(self) -> VoiceEpoch:
        """Invalidate the previous turn, stop its output and return a new epoch.

        The previous epoch is stale as soon as this is called.  It then waits up
        to ``stop_timeout`` for the old pipeline to close; work that ignores
        cancellation keeps running but can no longer emit or act.
        """
        with self._lock:
            old = self._epoch
            if old is not None:
                old._current = False
            self._epoch = VoiceEpoch(old.number + 1 if old else 1, self._lock)
            epoch = self._epoch
        if old is not None:
            old.invalidated.set()
        # Every registered output is stale here, including any that an
        # earlier, overlapping begin() is still closing.
        stale = [output for output in self._outputs if not output.abandoned]
        if stale:
            closing = {output.close(): output for output in stale}
            _, unfinished = await asyncio.wait(closing, timeout=self._stop_timeout)
            for task in unfinished:
                closing[task].abandoned = True
        return epoch

    async def guard(
        self, epoch: VoiceEpoch, source: AsyncIterator[T]
    ) -> AsyncIterator[T]:
        """Yield from ``source`` while ``epoch`` is current, then close it."""
        output = _Output(epoch, source)
        self._outputs.add(output)
        invalidated = asyncio.create_task(epoch.invalidated.wait())
        try:
            while epoch.current:
                pending = output.read()
                await asyncio.wait(
                    {pending, invalidated},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not epoch.current:
                    return
                item = pending.result()
                if item is _END:
                    return
                yield item
        finally:
            invalidated.cancel()
            closing = output.close()
            closing.add_done_callback(lambda _: self._outputs.discard(output))
            await asyncio.wait({closing}, timeout=self._stop_timeout)


# Actions the provider was asked to perform, kept alive past their voice turn.
_running_actions: set[asyncio.Task] = set()


async def start_approved_action(
    epoch: VoiceEpoch,
    store: ApprovalStore,
    action_id: str,
    call: Callable[[], Awaitable[bool]],
) -> bool:
    """Start one user-approved action and record what the provider confirms.

    ``call`` performs the action and returns whether the provider confirmed
    success.  If it raises, the record stays ``started``: the action may or may
    not have happened.  Cancelling the caller does not cancel ``call``.
    """
    if not epoch.run_if_current(lambda: store.start_action(action_id)):
        raise ValueError(f"action is not approved or already started: {action_id}")

    async def perform() -> bool:
        succeeded = bool(await call())
        store.record_outcome(action_id, succeeded=succeeded)
        return succeeded

    task = asyncio.create_task(perform())
    _running_actions.add(task)
    task.add_done_callback(_finish_action)
    return await asyncio.shield(task)


def _finish_action(task: asyncio.Task) -> None:
    _running_actions.discard(task)
    if not task.cancelled() and task.exception() is not None:
        # Only the type: provider messages may echo account content.
        logger.warning(
            "approved action outcome unconfirmed (%s)",
            type(task.exception()).__name__,
        )


def action_outcome_message(status: str) -> str:
    """Return the fixed sentence for a stored action status, or ``""``."""
    return _OUTCOME_MESSAGES.get(status, "")


__all__ = [
    "StaleVoiceTurnError",
    "VoiceEpoch",
    "VoiceTurnCoordinator",
    "action_outcome_message",
    "start_approved_action",
]
