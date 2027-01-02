"""Contract tests for the voice turn trace and latency release gate (#669)."""

from __future__ import annotations

import json

import pytest

from openjarvis.speech.authorized_voice import (
    AnswerRoute,
    PendingApproval,
    VoiceTurnEvent,
    VoiceTurnEventKind,
)
from openjarvis.speech.voice_renderer import AudioChunk
from openjarvis.speech.voice_trace import (
    RELEASE_GATES,
    VoiceTurnTracer,
    first_audio_report,
    release_gate,
)

ROUTE = AnswerRoute("Agent · Cloud", "deepseek", "deepseek-v4-flash")
ALLOWED_FIELDS = {
    "session_hash",
    "route",
    "provider",
    "model",
    "sentinel_verdict",
    "sentinel_version",
    "phase_ms",
    "played_boundary",
    "outcome",
    "error_code",
    "tool_ms",
    "approval_ms",
}
SECRETS = (
    "session-42",
    "What is my PIN?",
    "The PIN is 1234.",
    "approval-token",
    "PCM!",
)


class _Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def _tracer(clock=None, sink=None, **kwargs):
    return VoiceTurnTracer(
        "session-42", hash_key=b"key", clock=clock or _Clock(), sink=sink, **kwargs
    )


def _event(kind, message="", **kwargs):
    return VoiceTurnEvent("turn-1", kind, message=message, **kwargs)


def test_a_completed_turn_records_only_the_approved_fields():
    clock, emitted = _Clock(), []
    tracer = _tracer(clock, emitted.append)
    tracer.set_sentinel("protected", "v2")
    for seconds, item in (
        (0.2, _event(VoiceTurnEventKind.PROGRESS, "I'm preparing that request.")),
        (0.3, _event(VoiceTurnEventKind.READY)),
        (0.4, _event(VoiceTurnEventKind.COMMITTED_SENTENCE, SECRETS[2], route=ROUTE)),
        (0.5, AudioChunk(b"PCM!", "audio/pcm", "gemini-live")),
    ):
        clock.now = 100.0 + seconds
        tracer.observe(item)
    tracer.add_duration("tool", 0.25)

    record = tracer.finish()

    assert set(record) == ALLOWED_FIELDS
    assert emitted == [record]
    assert record["session_hash"] != "session-42" and len(record["session_hash"]) == 64
    assert (record["route"], record["provider"], record["model"]) == (
        "Agent · Cloud",
        "deepseek",
        "deepseek-v4-flash",
    )
    assert record["phase_ms"] == {
        "ready": 300.0,
        "first_sentence": 400.0,
        "first_audio": 500.0,
        "end": 500.0,
    }
    assert record["played_boundary"] is True
    assert record["outcome"] == "completed"
    assert (record["tool_ms"], record["approval_ms"]) == (250.0, 0.0)


def test_trace_carries_no_content():
    tracer = _tracer()
    tracer.observe(_event(VoiceTurnEventKind.PROGRESS, SECRETS[1]))
    tracer.observe(
        _event(
            VoiceTurnEventKind.PENDING_APPROVAL,
            SECRETS[2],
            outcome=PendingApproval("turn-1", "approval-token"),
        )
    )
    tracer.observe(AudioChunk(b"PCM!", "audio/pcm", "gemini-live"))

    dumped = json.dumps(tracer.finish(), ensure_ascii=False)

    assert not [secret for secret in SECRETS if secret in dumped]


@pytest.mark.parametrize("field", ["verdict", "version"])
def test_free_text_cannot_enter_the_sentinel_fields(field):
    values = {"verdict": "protected", "version": "v1", field: "What is my PIN?"}

    with pytest.raises(ValueError):
        _tracer().set_sentinel(**values)


def test_free_text_is_rejected_as_error_code_and_provider():
    with pytest.raises(ValueError):
        _tracer().finish("failed", error_code="The PIN is 1234.")
    with pytest.raises(ValueError):
        _tracer().observe(
            _event(
                VoiceTurnEventKind.COMMITTED_SENTENCE,
                route=AnswerRoute("Agent · Cloud", "my secret", "m"),
            )
        )
    with pytest.raises(ValueError):
        _tracer().observe(
            _event(
                VoiceTurnEventKind.COMMITTED_SENTENCE,
                route=AnswerRoute("free text", "deepseek", "m"),
            )
        )


@pytest.mark.parametrize(
    "kind,outcome",
    [
        (VoiceTurnEventKind.FAILURE, "failed"),
        (VoiceTurnEventKind.PENDING_APPROVAL, "pending_approval"),
        (VoiceTurnEventKind.AUDIO_UNAVAILABLE, "audio_unavailable"),
    ],
)
def test_events_decide_the_outcome(kind, outcome):
    tracer = _tracer()
    tracer.observe(_event(kind))

    assert tracer.finish()["outcome"] == outcome


def test_finish_emits_once_and_keeps_the_first_outcome():
    emitted = []
    tracer = _tracer(sink=emitted.append)

    first = tracer.finish("cancelled")

    assert tracer.finish() == first
    assert [record["outcome"] for record in emitted] == ["cancelled"]


def _record(first_audio, **changes):
    record = {
        "route": "Agent · Cloud",
        "outcome": "completed",
        "tool_ms": 0.0,
        "approval_ms": 0.0,
        "phase_ms": {"first_audio": first_audio},
    }
    record.update(changes)
    return record


def test_report_measures_only_tool_free_cloud_turns():
    records = [_record(1000.0) for _ in range(19)] + [
        _record(2000.0),
        _record(9000.0, tool_ms=5.0),
        _record(9000.0, approval_ms=5.0),
        _record(9000.0, route="Agent · Local fallback"),
        _record(9000.0, outcome="cancelled"),
        _record(9000.0, phase_ms={}),
    ]

    report = first_audio_report(records)

    assert report["count"] == 20
    assert report["p50_ms"] == 1000.0
    assert report["p95_ms"] == pytest.approx(1050.0)
    assert report["passed"] is True


@pytest.mark.parametrize(
    "records",
    [
        [],
        [_record(1000.0)] * 19,  # too few samples
        [_record(1501.0)] * 20,  # P50 over budget
        [_record(1000.0)] * 18 + [_record(4000.0)] * 2,  # P95 over budget
    ],
)
def test_report_fails_closed(records):
    assert first_audio_report(records)["passed"] is False


def test_release_stays_blocked_until_every_gate_passes():
    good = first_audio_report([_record(1000.0)] * 20)
    evidence = dict.fromkeys(RELEASE_GATES, True)

    assert release_gate(good, evidence) == []
    assert release_gate(good, {}) == list(RELEASE_GATES)
    for gate in RELEASE_GATES:
        assert release_gate(good, {**evidence, gate: False}) == [gate]
        assert release_gate(good, {**evidence, gate: "yes"}) == [gate]
    assert release_gate(first_audio_report([]), evidence) == ["agent_first_audio"]


@pytest.mark.parametrize("outcome", ["failed", "audio_unavailable"])
def test_report_fails_when_too_many_turns_never_delivered_audio(outcome):
    fast = [_record(1000.0)] * 20
    miss = _record(1000.0, outcome=outcome, route="", phase_ms={})

    within = first_audio_report(iter(fast + [miss]))
    over = first_audio_report(fast + [miss] * 2)

    assert (within["missed"], within["passed"]) == (1, True)
    assert (over["missed"], over["passed"]) == (2, False)


def test_a_finished_trace_no_longer_changes():
    tracer = _tracer()
    record = tracer.finish("cancelled")
    before = json.dumps(record, sort_keys=True)

    tracer.observe(_event(VoiceTurnEventKind.COMMITTED_SENTENCE, "late", route=ROUTE))
    tracer.observe(AudioChunk(b"late", "audio/pcm", "gemini-live"))
    tracer.add_duration("tool", 1.0)
    tracer.set_sentinel("protected", "v1")

    assert json.dumps(record, sort_keys=True) == before
