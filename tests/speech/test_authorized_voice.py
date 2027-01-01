"""Contract tests for the two-phase authorized voice boundary (#665)."""

from __future__ import annotations

import asyncio
from types import MappingProxyType

import pytest

from openjarvis.speech.authorized_voice import (
    CONFIRMATION_PROMPT,
    FAILURE_PROMPT,
    PROGRESS_CUE,
    AuthorizedVoicePreparer,
    AuthorizedVoiceStreamer,
    PendingApproval,
    ReadyToAnswer,
    VoiceTurnEventKind,
    VoiceTurnRequest,
    VoiceTurnState,
    VoiceTurnTransitionError,
)


class _AuthorityPreparer:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    async def prepare(self, request):
        self.calls.append(request)
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


class _SentenceGenerator:
    def __init__(self, chunks=()):
        self.chunks = chunks
        self.calls = []

    async def generate(self, ready):
        self.calls.append(ready)
        for chunk in self.chunks:
            if isinstance(chunk, BaseException):
                raise chunk
            yield chunk


async def _collect(events):
    return [event async for event in events]


@pytest.mark.asyncio
async def test_progress_is_fixed_and_emitted_before_authority_work_completes():
    started = asyncio.Event()
    release = asyncio.Event()

    class SlowPreparer:
        async def prepare(self, request):
            started.set()
            await release.wait()
            return ReadyToAnswer(request.turn_id, {"answer": "prepared"})

    service = AuthorizedVoicePreparer(SlowPreparer())
    events = service.prepare(VoiceTurnRequest("turn-1", "private request"))

    progress = await anext(events)
    assert progress.kind is VoiceTurnEventKind.PROGRESS
    assert progress.message == PROGRESS_CUE
    assert "private request" not in progress.message

    pending_event = asyncio.create_task(anext(events))
    await started.wait()
    assert not pending_event.done()
    release.set()

    ready = await pending_event
    assert ready.kind is VoiceTurnEventKind.READY
    assert service.state is VoiceTurnState.READY


@pytest.mark.asyncio
async def test_pending_approval_exposes_only_policy_owned_confirmation():
    outcome = PendingApproval("turn-2", "opaque-token")
    service = AuthorizedVoicePreparer(_AuthorityPreparer(outcome))

    events = await _collect(service.prepare(VoiceTurnRequest("turn-2", "delete file")))

    assert [event.kind for event in events] == [
        VoiceTurnEventKind.PROGRESS,
        VoiceTurnEventKind.PENDING_APPROVAL,
    ]
    assert events[1].message == CONFIRMATION_PROMPT
    assert "delete" not in events[1].message
    assert "opaque-token" not in events[1].message
    assert events[1].outcome is outcome
    assert service.state is VoiceTurnState.PENDING_APPROVAL


@pytest.mark.asyncio
async def test_pending_approval_cannot_be_streamed_or_invoke_generator():
    generator = _SentenceGenerator(["must not run"])
    streamer = AuthorizedVoiceStreamer(generator)

    with pytest.raises(TypeError, match="ReadyToAnswer"):
        await _collect(streamer.stream(PendingApproval("turn-3", "token")))

    assert generator.calls == []
    assert streamer.state is VoiceTurnState.NEW


@pytest.mark.asyncio
async def test_streaming_emits_only_committed_sentences_in_order():
    ready = ReadyToAnswer("turn-4", {"grounded": True})
    generator = _SentenceGenerator(["First sentence.", "", "Second sentence."])
    streamer = AuthorizedVoiceStreamer(generator)

    events = await _collect(streamer.stream(ready))

    assert [(event.kind, event.message) for event in events] == [
        (VoiceTurnEventKind.COMMITTED_SENTENCE, "First sentence."),
        (VoiceTurnEventKind.COMMITTED_SENTENCE, "Second sentence."),
    ]
    assert generator.calls == [ready]
    assert streamer.state is VoiceTurnState.COMPLETED


@pytest.mark.asyncio
async def test_streamer_has_no_authority_adapter_and_never_reenters_preparation():
    authority = _AuthorityPreparer(ReadyToAnswer("turn-5", "prepared"))
    ready = await authority.prepare(VoiceTurnRequest("turn-5", "request"))
    assert len(authority.calls) == 1

    streamer = AuthorizedVoiceStreamer(_SentenceGenerator(["Committed."]))
    assert not hasattr(streamer, "authority")
    assert not hasattr(streamer, "preparer")

    await _collect(streamer.stream(ready))
    assert len(authority.calls) == 1


@pytest.mark.asyncio
async def test_preparation_failure_is_redacted_and_fails_closed():
    secret = "private tool output: account 1234"
    service = AuthorizedVoicePreparer(_AuthorityPreparer(RuntimeError(secret)))

    events = await _collect(service.prepare(VoiceTurnRequest("turn-6", "request")))

    assert events[-1].kind is VoiceTurnEventKind.FAILURE
    assert events[-1].message == FAILURE_PROMPT
    assert secret not in events[-1].message
    assert service.state is VoiceTurnState.FAILED


@pytest.mark.asyncio
async def test_streaming_failure_is_redacted_and_fails_closed():
    secret = "provider leaked a private prompt"
    streamer = AuthorizedVoiceStreamer(
        _SentenceGenerator(["Committed first.", RuntimeError(secret)])
    )

    events = await _collect(streamer.stream(ReadyToAnswer("turn-7", "prepared")))

    assert events[0].message == "Committed first."
    assert events[-1].kind is VoiceTurnEventKind.FAILURE
    assert events[-1].message == FAILURE_PROMPT
    assert secret not in events[-1].message
    assert streamer.state is VoiceTurnState.FAILED


@pytest.mark.asyncio
async def test_invalid_generated_chunk_fails_closed():
    streamer = AuthorizedVoiceStreamer(_SentenceGenerator([{"not": "speech"}]))

    events = await _collect(streamer.stream(ReadyToAnswer("turn-8", "prepared")))

    assert [(event.kind, event.message) for event in events] == [
        (VoiceTurnEventKind.FAILURE, FAILURE_PROMPT)
    ]
    assert streamer.state is VoiceTurnState.FAILED


@pytest.mark.asyncio
async def test_ready_capability_cannot_be_reused_after_completion():
    ready = ReadyToAnswer("turn-9", "prepared")
    streamer = AuthorizedVoiceStreamer(_SentenceGenerator(["Done."]))
    await _collect(streamer.stream(ready))

    with pytest.raises(VoiceTurnTransitionError):
        await _collect(streamer.stream(ready))


@pytest.mark.asyncio
async def test_cancellation_sets_terminal_state_and_propagates():
    started = asyncio.Event()

    class BlockingPreparer:
        async def prepare(self, request):
            started.set()
            await asyncio.Event().wait()

    service = AuthorizedVoicePreparer(BlockingPreparer())
    events = service.prepare(VoiceTurnRequest("turn-10", "request"))
    assert (await anext(events)).kind is VoiceTurnEventKind.PROGRESS

    task = asyncio.create_task(anext(events))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert service.state is VoiceTurnState.CANCELLED


def test_ready_capability_deep_freezes_data_only_context():
    source = {"answer": "prepared", "citations": ["a", "b"]}

    ready = ReadyToAnswer("turn-11", source)

    assert isinstance(ready.prepared, MappingProxyType)
    assert ready.prepared["citations"] == ("a", "b")
    source["answer"] = "mutated"
    assert ready.prepared["answer"] == "prepared"
    with pytest.raises(TypeError):
        ready.prepared["answer"] = "mutated"


def test_ready_capability_rejects_authority_bearing_objects():
    class ToolAdapter:
        def execute(self):
            return "side effect"

    with pytest.raises(TypeError, match="data-only"):
        ReadyToAnswer("turn-12", {"tool": ToolAdapter()})


@pytest.mark.asyncio
async def test_closing_preparation_early_marks_turn_cancelled():
    service = AuthorizedVoicePreparer(
        _AuthorityPreparer(ReadyToAnswer("turn-13", "prepared"))
    )
    events = service.prepare(VoiceTurnRequest("turn-13", "request"))
    assert (await anext(events)).kind is VoiceTurnEventKind.PROGRESS

    await events.aclose()

    assert service.state is VoiceTurnState.CANCELLED


@pytest.mark.asyncio
async def test_closing_committed_stream_early_marks_turn_cancelled():
    streamer = AuthorizedVoiceStreamer(
        _SentenceGenerator(["First sentence.", "Second sentence."])
    )
    events = streamer.stream(ReadyToAnswer("turn-14", "prepared"))
    assert (await anext(events)).message == "First sentence."

    await events.aclose()

    assert streamer.state is VoiceTurnState.CANCELLED


@pytest.mark.asyncio
async def test_closing_committed_stream_closes_provider_generator():
    cleaned_up = asyncio.Event()

    class ResourceOwningGenerator:
        async def generate(self, ready):
            try:
                yield "First sentence."
                await asyncio.Event().wait()
            finally:
                cleaned_up.set()

    streamer = AuthorizedVoiceStreamer(ResourceOwningGenerator())
    events = streamer.stream(ReadyToAnswer("turn-15", "prepared"))
    assert (await anext(events)).message == "First sentence."

    await events.aclose()

    assert cleaned_up.is_set()


@pytest.mark.asyncio
async def test_synchronous_provider_stream_failure_is_redacted():
    secret = "private provider constructor failure"

    class FailingGenerator:
        def generate(self, ready):
            raise RuntimeError(secret)

    streamer = AuthorizedVoiceStreamer(FailingGenerator())

    events = await _collect(streamer.stream(ReadyToAnswer("turn-16", "prepared")))

    assert [(event.kind, event.message) for event in events] == [
        (VoiceTurnEventKind.FAILURE, FAILURE_PROMPT)
    ]
    assert secret not in events[0].message
    assert streamer.state is VoiceTurnState.FAILED


@pytest.mark.asyncio
async def test_provider_cleanup_failure_is_redacted():
    secret = "private provider cleanup failure"

    class BrokenCloseIterator:
        def __init__(self):
            self.exhausted = False

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self.exhausted:
                raise StopAsyncIteration
            self.exhausted = True
            return "Committed."

        async def aclose(self):
            raise RuntimeError(secret)

    class BrokenCloseGenerator:
        def generate(self, ready):
            return BrokenCloseIterator()

    streamer = AuthorizedVoiceStreamer(BrokenCloseGenerator())

    events = await _collect(streamer.stream(ReadyToAnswer("turn-17", "prepared")))

    assert [(event.kind, event.message) for event in events] == [
        (VoiceTurnEventKind.COMMITTED_SENTENCE, "Committed."),
        (VoiceTurnEventKind.FAILURE, FAILURE_PROMPT),
    ]
    assert all(secret not in event.message for event in events)
    assert streamer.state is VoiceTurnState.FAILED


@pytest.mark.asyncio
async def test_early_close_suppresses_provider_cleanup_details():
    class BrokenCloseIterator:
        def __aiter__(self):
            return self

        async def __anext__(self):
            return "Committed."

        async def aclose(self):
            raise RuntimeError("private cleanup details")

    class BrokenCloseGenerator:
        def generate(self, ready):
            return BrokenCloseIterator()

    streamer = AuthorizedVoiceStreamer(BrokenCloseGenerator())
    events = streamer.stream(ReadyToAnswer("turn-18", "prepared"))
    await anext(events)

    await events.aclose()

    assert streamer.state is VoiceTurnState.CANCELLED
