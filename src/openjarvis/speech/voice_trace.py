"""Privacy-minimal voice turn trace and the agent first-audio release gate.

A trace holds identifiers, timings and closed vocabularies only.  Text and audio
pass through :meth:`VoiceTurnTracer.observe` but are never stored, and the few
strings a caller supplies must look like identifiers, not like sentences.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from openjarvis.bench._stats import compute_stats
from openjarvis.speech.authorized_voice import VoiceTurnEvent, VoiceTurnEventKind
from openjarvis.speech.committed_sentences import CLOUD_LABEL, LOCAL_FALLBACK_LABEL
from openjarvis.speech.voice_renderer import AudioChunk

OUTCOMES = (
    "completed",
    "pending_approval",
    "failed",
    "cancelled",
    "audio_unavailable",
)
_EVENT_OUTCOMES = {
    VoiceTurnEventKind.PENDING_APPROVAL: "pending_approval",
    VoiceTurnEventKind.FAILURE: "failed",
    VoiceTurnEventKind.AUDIO_UNAVAILABLE: "audio_unavailable",
}
# No spaces: free text such as a transcript or an answer cannot match.
_IDENTIFIER = re.compile(r"[A-Za-z0-9._:/-]{0,128}")

#: Budgets for tool-free agent first audio, from the final user turn.
P50_BUDGET_MS = 1500.0
P95_BUDGET_MS = 2500.0
#: Fewer turns than this cannot pass: a P95 of a handful of samples means little.
MIN_SAMPLES = 20
#: Share of turns that may end without the answer's audio and still pass.
MAX_MISS_RATE = 0.05
#: Evidence the internal rollout needs besides agent first-audio latency.
RELEASE_GATES = (
    "safety",
    "native_casual_latency",
    "unintended_downgrade",
    "live_validation",
)


def _identifier(value: str) -> str:
    if not _IDENTIFIER.fullmatch(value):
        # The value is left out of the message: it may be private text.
        raise ValueError("trace fields accept identifiers only")
    return value


class VoiceTurnTracer:
    """Collect the trace of one voice turn.

    Create it when the final user turn arrives: phase times count from then.
    Pass every event and audio chunk to :meth:`observe`, then call
    :meth:`finish` once the turn ends.
    """

    def __init__(
        self,
        session_id: str,
        *,
        hash_key: bytes,
        sink: Callable[[dict[str, Any]], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not hash_key:
            raise ValueError("hash_key must not be empty")
        self._clock = clock
        self._sink = sink
        self._started = clock()
        self._done: dict[str, Any] | None = None
        self._observed_outcome = ""
        self._record: dict[str, Any] = {
            "session_hash": hmac.new(
                hash_key, session_id.encode(), hashlib.sha256
            ).hexdigest(),
            "route": "",
            "provider": "",
            "model": "",
            "sentinel_verdict": "",
            "sentinel_version": "",
            "phase_ms": {},
            "played_boundary": False,
            "outcome": "",
            "error_code": "",
            "tool_ms": 0.0,
            "approval_ms": 0.0,
        }

    def set_sentinel(self, verdict: str, version: str) -> None:
        verdict, version = _identifier(verdict), _identifier(version)
        if self._done is not None:
            return
        self._record["sentinel_verdict"] = verdict
        self._record["sentinel_version"] = version

    def add_duration(self, kind: str, seconds: float) -> None:
        """Add time spent in ``"tool"`` calls or waiting for ``"approval"``."""
        if kind not in ("tool", "approval"):
            raise ValueError("duration kind must be 'tool' or 'approval'")
        if self._done is not None:
            return
        self._record[f"{kind}_ms"] += round(seconds * 1000, 1)

    def observe(self, item: VoiceTurnEvent | AudioChunk) -> None:
        """Note the timing and provenance of an item, never its content."""
        if self._done is not None:
            return
        if isinstance(item, AudioChunk):
            self._mark("first_audio")
            # True once audio was handed to the transport.
            self._record["played_boundary"] = True
            return
        if item.kind is VoiceTurnEventKind.READY:
            self._mark("ready")
        elif item.kind is VoiceTurnEventKind.COMMITTED_SENTENCE:
            self._mark("first_sentence")
            if item.route is not None:
                if item.route.label not in (CLOUD_LABEL, LOCAL_FALLBACK_LABEL):
                    raise ValueError("unknown answer route")
                provider = _identifier(item.route.provider)
                model = _identifier(item.route.model)
                self._record.update(
                    route=item.route.label, provider=provider, model=model
                )
        elif item.kind in _EVENT_OUTCOMES:
            self._observed_outcome = _EVENT_OUTCOMES[item.kind]

    def finish(
        self, outcome: str | None = None, *, error_code: str = ""
    ) -> dict[str, Any]:
        """Close the trace and emit it once.

        Pass ``"cancelled"`` for an interrupted turn, whether a newer turn or a
        cancelled consumer ended it.  Without ``outcome`` the
        observed events decide; a turn with no answer counts as cancelled.
        """
        if self._done is None:
            if outcome is None:
                answered = "first_sentence" in self._record["phase_ms"]
                outcome = self._observed_outcome or (
                    "completed" if answered else "cancelled"
                )
            if outcome not in OUTCOMES:
                raise ValueError("unknown outcome")
            self._record["error_code"] = _identifier(error_code)
            self._record["outcome"] = outcome
            self._mark("end")
            self._done = self._record
            if self._sink is not None:
                self._sink(self._done)
        return self._done

    def _mark(self, phase: str) -> None:
        elapsed = round((self._clock() - self._started) * 1000, 1)
        self._record["phase_ms"].setdefault(phase, elapsed)


def first_audio_report(records: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """P50/P95 first audio over tool-free, completed, cloud-answered turns.

    Turns that failed or lost their audio are counted as ``missed``; too many
    of them fail the report however fast the others were.
    """
    tool_free = [
        record
        for record in records
        if not record["tool_ms"] and not record["approval_ms"]
    ]
    values = [
        record["phase_ms"]["first_audio"]
        for record in tool_free
        if record["outcome"] == "completed"
        and record["route"] == CLOUD_LABEL
        and "first_audio" in record["phase_ms"]
    ]
    # A turn that failed before any provider answered has no route.
    missed = sum(
        record["outcome"] in ("failed", "audio_unavailable")
        and record["route"] in (CLOUD_LABEL, "")
        for record in tool_free
    )
    stats = compute_stats("ms", values)
    p50, p95 = stats.get("p50_ms"), stats.get("p95_ms")
    return {
        "count": len(values),
        "p50_ms": p50,
        "p95_ms": p95,
        "missed": missed,
        "passed": len(values) >= MIN_SAMPLES
        and missed <= MAX_MISS_RATE * (len(values) + missed)
        and p50 <= P50_BUDGET_MS
        and p95 <= P95_BUDGET_MS,
    }


def release_gate(
    report: Mapping[str, Any], evidence: Mapping[str, object]
) -> list[str]:
    """Return the gates still blocking the rollout; empty means none.

    A gate in :data:`RELEASE_GATES` passes only when its evidence is ``True``.
    """
    blocked = [] if report.get("passed") is True else ["agent_first_audio"]
    blocked += [gate for gate in RELEASE_GATES if evidence.get(gate) is not True]
    return blocked


__all__ = [
    "MAX_MISS_RATE",
    "MIN_SAMPLES",
    "OUTCOMES",
    "P50_BUDGET_MS",
    "P95_BUDGET_MS",
    "RELEASE_GATES",
    "VoiceTurnTracer",
    "first_audio_report",
    "release_gate",
]
