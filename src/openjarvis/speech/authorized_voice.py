"""Two-phase authorization boundary for realtime voice responses.

Preparation is the only phase allowed to use tools, permissions, or other
authority-bearing adapters.  Committed-sentence streaming receives an
immutable, data-only capability and intentionally has no reference to the
preparer.  This keeps the safety boundary structural rather than prompt-only.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import Enum, auto
from typing import Generic, Protocol, TypeVar, runtime_checkable


PROGRESS_CUE = "I'm preparing that request."
CONFIRMATION_PROMPT = "This action needs your approval before I continue."
FAILURE_PROMPT = "I couldn't complete that request."


class VoiceTurnState(Enum):
    """Lifecycle states for one preparation or streaming service instance."""

    NEW = auto()
    PREPARING = auto()
    READY = auto()
    PENDING_APPROVAL = auto()
    STREAMING = auto()
    COMPLETED = auto()
    FAILED = auto()
    CANCELLED = auto()


class VoiceTurnEventKind(Enum):
    """Observable events emitted at the voice transport boundary."""

    PROGRESS = auto()
    READY = auto()
    PENDING_APPROVAL = auto()
    COMMITTED_SENTENCE = auto()
    FAILURE = auto()


class VoiceTurnTransitionError(RuntimeError):
    """Raised when a caller attempts an invalid lifecycle transition."""


TRequest = TypeVar("TRequest")
TPrepared = TypeVar("TPrepared")


@dataclass(frozen=True, slots=True)
class VoiceTurnRequest(Generic[TRequest]):
    """Input to authority-bearing preparation."""

    turn_id: str
    payload: TRequest

    def __post_init__(self) -> None:
        if not self.turn_id:
            raise ValueError("turn_id must not be empty")


@dataclass(frozen=True, slots=True)
class ReadyToAnswer(Generic[TPrepared]):
    """Immutable capability proving authority work completed successfully."""

    turn_id: str
    prepared: TPrepared

    def __post_init__(self) -> None:
        if not self.turn_id:
            raise ValueError("turn_id must not be empty")


@dataclass(frozen=True, slots=True)
class PendingApproval:
    """Opaque suspension token; it deliberately carries no spoken rationale."""

    turn_id: str
    approval_token: str

    def __post_init__(self) -> None:
        if not self.turn_id:
            raise ValueError("turn_id must not be empty")
        if not self.approval_token:
            raise ValueError("approval_token must not be empty")


PreparationOutcome = ReadyToAnswer[TPrepared] | PendingApproval


@dataclass(frozen=True, slots=True)
class VoiceTurnEvent(Generic[TPrepared]):
    """A transport-safe event from the two-phase voice services."""

    turn_id: str
    kind: VoiceTurnEventKind
    message: str = ""
    outcome: PreparationOutcome[TPrepared] | None = None


@runtime_checkable
class AuthorityPreparer(Protocol[TRequest, TPrepared]):
    """Authority-bearing phase that may use tools and permission adapters."""

    async def prepare(
        self, request: VoiceTurnRequest[TRequest]
    ) -> PreparationOutcome[TPrepared]:
        """Prepare a data-only answer capability or suspend for approval."""


@runtime_checkable
class CommittedSentenceGenerator(Protocol[TPrepared]):
    """Tool-less phase that may emit only committed response sentences."""

    def generate(
        self, ready: ReadyToAnswer[TPrepared]
    ) -> AsyncIterator[str]:
        """Yield committed sentences in playback order."""


class AuthorizedVoicePreparer(Generic[TRequest, TPrepared]):
    """Run authority work and expose only policy-owned preparation events."""

    def __init__(self, authority: AuthorityPreparer[TRequest, TPrepared]) -> None:
        self._authority = authority
        self._state = VoiceTurnState.NEW

    @property
    def state(self) -> VoiceTurnState:
        return self._state

    async def prepare(
        self, request: VoiceTurnRequest[TRequest]
    ) -> AsyncIterator[VoiceTurnEvent[TPrepared]]:
        """Emit progress, then exactly one ready, pending, or failure event."""

        if self._state is not VoiceTurnState.NEW:
            raise VoiceTurnTransitionError(
                f"cannot prepare a voice turn from {self._state.name}"
            )
        self._state = VoiceTurnState.PREPARING
        yield VoiceTurnEvent(
            turn_id=request.turn_id,
            kind=VoiceTurnEventKind.PROGRESS,
            message=PROGRESS_CUE,
        )

        try:
            outcome = await self._authority.prepare(request)
            if outcome.turn_id != request.turn_id:
                raise ValueError("preparation outcome belongs to a different turn")
            if isinstance(outcome, ReadyToAnswer):
                self._state = VoiceTurnState.READY
                yield VoiceTurnEvent(
                    turn_id=request.turn_id,
                    kind=VoiceTurnEventKind.READY,
                    outcome=outcome,
                )
            elif isinstance(outcome, PendingApproval):
                self._state = VoiceTurnState.PENDING_APPROVAL
                yield VoiceTurnEvent(
                    turn_id=request.turn_id,
                    kind=VoiceTurnEventKind.PENDING_APPROVAL,
                    message=CONFIRMATION_PROMPT,
                    outcome=outcome,
                )
            else:
                raise TypeError("authority returned an unsupported outcome")
        except asyncio.CancelledError:
            self._state = VoiceTurnState.CANCELLED
            raise
        except Exception:
            self._state = VoiceTurnState.FAILED
            yield VoiceTurnEvent(
                turn_id=request.turn_id,
                kind=VoiceTurnEventKind.FAILURE,
                message=FAILURE_PROMPT,
            )


class AuthorizedVoiceStreamer(Generic[TPrepared]):
    """Stream a prepared response without access to authority-bearing objects."""

    def __init__(self, generator: CommittedSentenceGenerator[TPrepared]) -> None:
        self._generator = generator
        self._state = VoiceTurnState.NEW

    @property
    def state(self) -> VoiceTurnState:
        return self._state

    async def stream(
        self, ready: ReadyToAnswer[TPrepared]
    ) -> AsyncIterator[VoiceTurnEvent[TPrepared]]:
        """Yield committed sentences from a valid, single-use ready capability."""

        if not isinstance(ready, ReadyToAnswer):
            raise TypeError("stream() requires a ReadyToAnswer capability")
        if self._state is not VoiceTurnState.NEW:
            raise VoiceTurnTransitionError(
                f"cannot stream a voice turn from {self._state.name}"
            )

        self._state = VoiceTurnState.STREAMING
        try:
            async for chunk in self._generator.generate(ready):
                if not isinstance(chunk, str):
                    raise TypeError("committed sentence must be a string")
                if not chunk:
                    continue
                yield VoiceTurnEvent(
                    turn_id=ready.turn_id,
                    kind=VoiceTurnEventKind.COMMITTED_SENTENCE,
                    message=chunk,
                )
        except asyncio.CancelledError:
            self._state = VoiceTurnState.CANCELLED
            raise
        except Exception:
            self._state = VoiceTurnState.FAILED
            yield VoiceTurnEvent(
                turn_id=ready.turn_id,
                kind=VoiceTurnEventKind.FAILURE,
                message=FAILURE_PROMPT,
            )
            return

        self._state = VoiceTurnState.COMPLETED


__all__ = [
    "CONFIRMATION_PROMPT",
    "FAILURE_PROMPT",
    "PROGRESS_CUE",
    "AuthorityPreparer",
    "AuthorizedVoicePreparer",
    "AuthorizedVoiceStreamer",
    "CommittedSentenceGenerator",
    "PendingApproval",
    "ReadyToAnswer",
    "VoiceTurnEvent",
    "VoiceTurnEventKind",
    "VoiceTurnRequest",
    "VoiceTurnState",
    "VoiceTurnTransitionError",
]
