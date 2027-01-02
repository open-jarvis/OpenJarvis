"""Contract tests for barge-in epochs and durable action outcomes (#668)."""

from __future__ import annotations

import asyncio
import contextvars
from types import SimpleNamespace

import pytest

from openjarvis.speech.authorized_voice import (
    AuthorizedVoicePreparer,
    AuthorizedVoiceStreamer,
    ReadyToAnswer,
    VoiceTurnEventKind,
    VoiceTurnRequest,
    VoiceTurnState,
)
from openjarvis.speech.barge_in import (
    StaleVoiceTurnError,
    VoiceTurnCoordinator,
    action_outcome_message,
    start_approved_action,
)
from openjarvis.speech.voice_renderer import (
    AudioChunk,
    GeminiLiveRenderer,
    VoiceRenderSession,
)
from openjarvis.tools.approval_store import (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_EXECUTED,
    STATUS_FAILED,
    STATUS_STARTED,
    ApprovalStore,
)
from openjarvis.tools.proactive_tools import (
    ExecutePendingActionsTool,
    RecordDecisionTool,
)


class _Authority:
    """Preparation that blocks until released; optionally ignores cancellation."""

    def __init__(self, *, stubborn=False):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.stubborn = stubborn
        self.cancelled = False
        self.side_effects = []

    async def prepare(self, request):
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            if not self.stubborn:
                raise
            await self.release.wait()
        request.payload.run_if_current(lambda: self.side_effects.append("sent"))
        return ReadyToAnswer(request.turn_id, {})


class _Sentences:
    """Yields one sentence, then blocks until released."""

    def __init__(self, first="One.", second="Two."):
        self.first, self.second = first, second
        self.release = asyncio.Event()
        self.closed = False

    async def generate(self, ready):
        try:
            yield self.first
            await self.release.wait()
            yield self.second
        finally:
            self.closed = True


class _Renderer:
    def __init__(self, *, fail_after=None):
        self.rendered = []
        self.stopped = []
        self.fail_after = fail_after

    async def connect(self):
        pass

    async def render(self, text):
        self.rendered.append(text)
        finished = False
        try:
            yield AudioChunk(f"{text}:1".encode(), "audio/pcm", "fake")
            if self.fail_after == text:
                raise ConnectionError("secret-detail")
            yield AudioChunk(f"{text}:2".encode(), "audio/pcm", "fake")
            finished = True
        finally:
            if not finished:
                self.stopped.append(text)

    async def close(self):
        pass


async def _drain(iterator, sink):
    async for item in iterator:
        sink.append(item)


def _kinds(items):
    return [getattr(item, "kind", "audio") for item in items]


@pytest.mark.asyncio
async def test_newer_turn_cancels_preparation_and_blocks_its_side_effect():
    coordinator = VoiceTurnCoordinator()
    authority = _Authority()
    preparer = AuthorizedVoicePreparer(authority)
    epoch = await coordinator.begin()
    seen = []
    task = asyncio.create_task(
        _drain(
            coordinator.guard(
                epoch, preparer.prepare(VoiceTurnRequest("turn-1", epoch))
            ),
            seen,
        )
    )
    await authority.started.wait()

    newer = await coordinator.begin()
    await asyncio.wait_for(task, 1)

    assert authority.cancelled
    assert authority.side_effects == []
    assert preparer.state is VoiceTurnState.CANCELLED
    assert _kinds(seen) == [VoiceTurnEventKind.PROGRESS]
    assert newer.current and not epoch.current


@pytest.mark.asyncio
async def test_uncancellable_preparation_cannot_emit_or_start_side_effects():
    coordinator = VoiceTurnCoordinator(stop_timeout=0.05)
    authority = _Authority(stubborn=True)
    preparer = AuthorizedVoicePreparer(authority)
    epoch = await coordinator.begin()
    seen = []
    task = asyncio.create_task(
        _drain(
            coordinator.guard(
                epoch, preparer.prepare(VoiceTurnRequest("turn-1", epoch))
            ),
            seen,
        )
    )
    await authority.started.wait()

    await asyncio.wait_for(coordinator.begin(), 1)
    await asyncio.wait_for(task, 1)
    authority.release.set()
    await asyncio.sleep(0.05)

    assert authority.side_effects == []
    assert _kinds(seen) == [VoiceTurnEventKind.PROGRESS]


@pytest.mark.asyncio
async def test_barge_in_while_streaming_stops_audio_and_drops_stale_events():
    coordinator = VoiceTurnCoordinator()
    sentences = _Sentences()
    renderer = _Renderer()
    session = VoiceRenderSession(renderer)
    epoch = await coordinator.begin()
    streamer = AuthorizedVoiceStreamer(sentences)
    seen = []
    task = asyncio.create_task(
        _drain(
            coordinator.guard(
                epoch, session.speak(streamer.stream(ReadyToAnswer("turn-1", {})))
            ),
            seen,
        )
    )
    while len(seen) < 3:  # sentence plus its two audio chunks
        await asyncio.sleep(0)

    await coordinator.begin()
    sentences.release.set()
    await asyncio.wait_for(task, 1)

    assert len(seen) == 3
    assert renderer.rendered == ["One."]
    assert sentences.closed
    assert streamer.state is VoiceTurnState.CANCELLED


@pytest.mark.asyncio
async def test_barge_in_while_the_consumer_holds_audio_stops_the_renderer():
    coordinator = VoiceTurnCoordinator()
    renderer = _Renderer()
    session = VoiceRenderSession(renderer)
    old = await coordinator.begin()
    first = coordinator.guard(
        old,
        session.speak(
            AuthorizedVoiceStreamer(_Sentences()).stream(ReadyToAnswer("turn-1", {}))
        ),
    )
    await anext(first)  # committed sentence
    await anext(first)  # first audio chunk, still being "played"

    new = await coordinator.begin()

    assert renderer.stopped == ["One."]
    # The same Voice Session can speak the next answer straight away.
    sentences = _Sentences("Next.", "Last.")
    sentences.release.set()
    seen = []
    await _drain(
        coordinator.guard(
            new,
            session.speak(
                AuthorizedVoiceStreamer(sentences).stream(ReadyToAnswer("turn-2", {}))
            ),
        ),
        seen,
    )
    assert renderer.rendered == ["One.", "Next.", "Last."]
    assert [item async for item in first] == []


@pytest.mark.asyncio
async def test_played_boundary_failure_keeps_text_without_replay():
    coordinator = VoiceTurnCoordinator()
    primary = _Renderer(fail_after="One.")
    fallback = _Renderer()
    session = VoiceRenderSession(primary, fallback=fallback)
    sentences = _Sentences()
    sentences.release.set()
    epoch = await coordinator.begin()
    seen = []

    await _drain(
        coordinator.guard(
            epoch,
            session.speak(
                AuthorizedVoiceStreamer(sentences).stream(ReadyToAnswer("turn-1", {}))
            ),
        ),
        seen,
    )

    assert _kinds(seen) == [
        VoiceTurnEventKind.COMMITTED_SENTENCE,
        "audio",
        VoiceTurnEventKind.AUDIO_UNAVAILABLE,
        VoiceTurnEventKind.COMMITTED_SENTENCE,
    ]
    assert primary.rendered == ["One."]
    assert fallback.rendered == []


@pytest.mark.asyncio
async def test_cancelling_the_consumer_closes_the_pipeline():
    coordinator = VoiceTurnCoordinator()
    sentences = _Sentences()
    epoch = await coordinator.begin()
    seen = []
    task = asyncio.create_task(
        _drain(
            coordinator.guard(
                epoch,
                AuthorizedVoiceStreamer(sentences).stream(ReadyToAnswer("turn-1", {})),
            ),
            seen,
        )
    )
    while not seen:
        await asyncio.sleep(0)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert sentences.closed
    assert epoch.current  # only a newer turn invalidates an epoch


@pytest.mark.asyncio
async def test_provider_errors_still_reach_the_consumer():
    coordinator = VoiceTurnCoordinator()

    async def broken():
        raise ValueError("boom")
        yield

    with pytest.raises(ValueError, match="boom"):
        await _drain(coordinator.guard(await coordinator.begin(), broken()), [])


# -- durable action outcomes ------------------------------------------------


def _approved(path):
    store = ApprovalStore(str(path))
    action = store.queue_action("email_delete", "Delete it", {}, "k", "high")
    store.update_status(action.id, STATUS_APPROVED)
    return store, action.id


@pytest.mark.asyncio
async def test_interrupting_a_started_action_does_not_cancel_or_hide_it(tmp_path):
    store, action_id = _approved(tmp_path / "approvals.db")
    coordinator = VoiceTurnCoordinator()
    epoch = await coordinator.begin()
    provider = asyncio.Event()

    async def call():
        await provider.wait()
        return True

    turn = asyncio.create_task(start_approved_action(epoch, store, action_id, call))
    await asyncio.sleep(0.01)
    await coordinator.begin()
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn

    assert store.get_action(action_id).status == STATUS_STARTED
    provider.set()
    await asyncio.sleep(0.01)

    # A later process sees the confirmed outcome.
    reopened = ApprovalStore(str(tmp_path / "approvals.db"))
    assert reopened.get_action(action_id).status == STATUS_EXECUTED


@pytest.mark.asyncio
async def test_stale_turn_cannot_start_an_approved_action(tmp_path):
    store, action_id = _approved(tmp_path / "approvals.db")
    coordinator = VoiceTurnCoordinator()
    epoch = await coordinator.begin()
    await coordinator.begin()
    calls = []

    async def call():
        calls.append(1)
        return True

    with pytest.raises(StaleVoiceTurnError):
        await start_approved_action(epoch, store, action_id, call)

    assert calls == []
    assert store.get_action(action_id).status == STATUS_APPROVED


@pytest.mark.asyncio
async def test_an_action_starts_only_once(tmp_path):
    store, action_id = _approved(tmp_path / "approvals.db")
    epoch = await VoiceTurnCoordinator().begin()
    calls = []

    async def call():
        calls.append(1)
        return False

    assert await start_approved_action(epoch, store, action_id, call) is False
    with pytest.raises(ValueError):
        await start_approved_action(epoch, store, action_id, call)

    assert calls == [1]
    assert store.get_action(action_id).status == STATUS_FAILED


@pytest.mark.asyncio
async def test_provider_error_leaves_the_outcome_unconfirmed(tmp_path):
    store, action_id = _approved(tmp_path / "approvals.db")
    epoch = await VoiceTurnCoordinator().begin()

    async def call():
        raise TimeoutError("may or may not have happened")

    with pytest.raises(TimeoutError):
        await start_approved_action(epoch, store, action_id, call)

    assert store.get_action(action_id).status == STATUS_STARTED


@pytest.mark.parametrize(
    "status,expected",
    [
        (STATUS_EXECUTED, "completed"),
        (STATUS_FAILED, "failed"),
        (STATUS_STARTED, "not confirmed"),
        (STATUS_APPROVED, "not confirmed as done"),
    ],
)
def test_outcome_message_reports_only_confirmed_state(status, expected):
    message = action_outcome_message(status)

    assert expected in message
    assert "cancel" not in message.lower() and "rolled back" not in message.lower()


def test_outcome_message_is_empty_for_undecided_actions():
    assert action_outcome_message("pending") == ""


class _SlowClosingGemini:
    """A Live client whose connection takes a while to close."""

    def __init__(self):
        self.aio = SimpleNamespace(live=self)
        self.closed = 0

    def connect(self, *, model, config):
        client = self

        class _Session:
            async def send_client_content(self, **kwargs):
                pass

            async def receive(self):
                for done in (False, True):
                    yield SimpleNamespace(
                        data=b"pcm",
                        server_content=SimpleNamespace(turn_complete=done),
                    )

        class _Connection:
            async def __aenter__(self):
                return _Session()

            async def __aexit__(self, *exc):
                await asyncio.sleep(1.0)  # longer than the stop timeout
                client.closed += 1

        return _Connection()


@pytest.mark.asyncio
async def test_a_slow_connection_close_does_not_block_the_next_answer():
    coordinator = VoiceTurnCoordinator()
    client = _SlowClosingGemini()
    session = VoiceRenderSession(GeminiLiveRenderer(client, model="m"))

    def answer(epoch):
        sentences = _Sentences()
        sentences.release.set()
        streamer = AuthorizedVoiceStreamer(sentences)
        return coordinator.guard(
            epoch, session.speak(streamer.stream(ReadyToAnswer("turn", {})))
        )

    first = answer(await coordinator.begin())
    await anext(first)
    await anext(first)  # mid-sentence

    seen = []
    await _drain(answer(await coordinator.begin()), seen)

    assert _kinds(seen).count("audio") == 4
    await session.close()
    assert client.closed == 2  # the interrupted connection is closed too


@pytest.mark.asyncio
async def test_overlapping_barge_ins_all_wait_for_the_old_audio_to_stop():
    coordinator = VoiceTurnCoordinator()
    stopped = []

    async def slow_to_stop():
        try:
            yield 1
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.05)
            stopped.append(True)

    output = coordinator.guard(await coordinator.begin(), slow_to_stop())
    await anext(output)
    first = asyncio.create_task(coordinator.begin())
    await asyncio.sleep(0)

    await coordinator.begin()

    assert stopped == [True]
    await first


@pytest.mark.asyncio
async def test_a_guarded_source_keeps_its_context_between_reads():
    variable = contextvars.ContextVar("variable", default="unset")

    async def source():
        token = variable.set("set")
        try:
            yield variable.get()
            yield variable.get()
        finally:
            variable.reset(token)

    coordinator = VoiceTurnCoordinator()
    seen = []
    await _drain(coordinator.guard(await coordinator.begin(), source()), seen)

    assert seen == ["set", "set"]


@pytest.mark.asyncio
async def test_run_if_current_is_re_entrant():
    epoch = await VoiceTurnCoordinator().begin()

    assert epoch.run_if_current(lambda: epoch.run_if_current(lambda: 1)) == 1


@pytest.mark.parametrize("finish", [None, True, False])
def test_a_started_action_cannot_be_decided_again(tmp_path, finish):
    store, action_id = _approved(tmp_path / "approvals.db")
    assert store.start_action(action_id)
    if finish is not None:
        store.record_outcome(action_id, succeeded=finish)
    status = store.get_action(action_id).status

    assert not store.update_status(action_id, STATUS_APPROVED)
    assert not store.update_status(action_id, STATUS_DENIED)
    result = RecordDecisionTool(store=store).execute(action_id=action_id, approved=True)

    assert not result.success
    assert store.get_action(action_id).status == status
    assert not store.start_action(action_id)


def test_executor_skips_an_action_another_caller_has_started(tmp_path):
    store, first = _approved(tmp_path / "approvals.db")
    second = store.queue_action("email_delete", "Delete it", {}, "k", "high").id
    store.update_status(second, STATUS_APPROVED)
    ran = []

    def execute(action):
        ran.append(action.id)
        store.start_action(second)  # a voice turn claims it meanwhile
        return True, "done"

    ExecutePendingActionsTool(store=store, executor_fn=execute).execute()

    assert ran == [first]
    assert store.get_action(second).status == STATUS_STARTED


def test_executor_leaves_a_failed_action_approved_for_retry(tmp_path):
    store, action_id = _approved(tmp_path / "approvals.db")

    ExecutePendingActionsTool(
        store=store, executor_fn=lambda action: (False, "offline")
    ).execute()

    assert store.get_action(action_id).status == STATUS_APPROVED


def test_a_failed_imessage_send_is_not_recorded_as_sent(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "openjarvis.channels.imessage_daemon.send_imessage", lambda *args: False
    )
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        "sms_send", "Send it", {"contact": "+15550000000", "body": "hi"}, "k", "high"
    )
    store.update_status(action.id, STATUS_APPROVED)

    ExecutePendingActionsTool(store=store).execute()

    assert store.get_action(action.id).status == STATUS_APPROVED


@pytest.mark.asyncio
async def test_a_hung_pipeline_is_waited_for_only_once():
    coordinator = VoiceTurnCoordinator(stop_timeout=0.3)
    release = asyncio.Event()

    async def hung():
        try:
            yield 1
            await release.wait()
        finally:
            await release.wait()

    output = coordinator.guard(await coordinator.begin(), hung())
    await anext(output)
    await coordinator.begin()  # pays the timeout once
    loop = asyncio.get_running_loop()
    started = loop.time()

    await coordinator.begin()

    assert loop.time() - started < 0.1
    release.set()
    await asyncio.sleep(0.01)
