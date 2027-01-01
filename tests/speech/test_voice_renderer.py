"""Contract tests for the per-session Gemini output renderer (#667)."""

from __future__ import annotations

import asyncio
import base64
import json
from types import SimpleNamespace

import pytest

from openjarvis.speech.authorized_voice import (
    CONFIRMATION_PROMPT,
    AuthorizedVoiceStreamer,
    ReadyToAnswer,
    VoiceTurnEvent,
    VoiceTurnEventKind,
    VoiceTurnTransitionError,
)
from openjarvis.speech.tts import TTSResult
from openjarvis.speech.voice_renderer import (
    AUDIO_UNAVAILABLE_MESSAGE,
    AudioChunk,
    GeminiLiveRenderer,
    LocalTTSRenderer,
    VoiceRenderSession,
)

MODEL = "gemini-live-test"


def _message(data=None, *, done=False):
    return SimpleNamespace(
        data=data, server_content=SimpleNamespace(turn_complete=done)
    )


def _spoken(text):
    return [_message(f"pcm:{text}".encode()), _message(done=True)]


class _LiveSession:
    def __init__(self, script):
        self.script = script
        self.sent = []

    async def send_client_content(self, *, turns, turn_complete):
        assert turn_complete is True
        self.sent.append(turns["parts"][0]["text"])

    async def receive(self):
        for item in self.script(self.sent[-1]):
            if isinstance(item, asyncio.Event):
                await item.wait()
                continue
            if isinstance(item, BaseException):
                raise item
            yield item


class _Client:
    """Stands in for ``genai.Client``: records every Live connection."""

    def __init__(self, *scripts):
        self.scripts = list(scripts) or [_spoken]
        self.configs = []
        self.sessions = []
        self.closed = 0
        self.aio = SimpleNamespace(live=self)

    def connect(self, *, model, config):
        client = self
        client.configs.append((model, config))

        class _Connection:
            async def __aenter__(self):
                index = min(len(client.sessions), len(client.scripts) - 1)
                script = client.scripts[index]
                if isinstance(script, BaseException):
                    client.sessions.append(None)
                    raise script
                client.sessions.append(_LiveSession(script))
                return client.sessions[-1]

            async def __aexit__(self, *exc):
                client.closed += 1

        return _Connection()


class _LocalBackend:
    backend_id = "kokoro"

    def __init__(self, *, fails=False):
        self.texts = []
        self.fails = fails

    def synthesize(self, text, **kwargs):
        self.texts.append(text)
        if self.fails:
            raise RuntimeError("secret-detail")
        return TTSResult(audio=f"wav:{text}".encode(), format=kwargs["output_format"])


class _Sentences:
    def __init__(self, *sentences):
        self.sentences = sentences
        self.closed = False

    async def generate(self, ready):
        try:
            for sentence in self.sentences:
                yield sentence
        finally:
            self.closed = True


def _answer(*sentences, turn="turn-1"):
    return AuthorizedVoiceStreamer(_Sentences(*sentences)).stream(
        ReadyToAnswer(turn, {})
    )


def _session(client, backend=None):
    return VoiceRenderSession(
        GeminiLiveRenderer(client, model=MODEL),
        fallback=LocalTTSRenderer(backend or _LocalBackend()),
    )


async def _collect(items):
    return [item async for item in items]


def _trace(items):
    """Compact view: committed text, audio bytes and other event kinds."""
    return [
        item.data.decode()
        if isinstance(item, AudioChunk)
        else item.message
        if item.kind is VoiceTurnEventKind.COMMITTED_SENTENCE
        else item.kind.name
        for item in items
    ]


@pytest.mark.asyncio
async def test_one_prewarmed_connection_serves_every_answer_in_order():
    client = _Client()
    session = _session(client)

    await session.start()
    assert len(client.sessions) == 1

    first = await _collect(session.speak(_answer("One.", "Two.")))
    second = await _collect(session.speak(_answer("Three.", turn="turn-2")))
    await session.close()

    assert _trace(first) == ["One.", "pcm:One.", "Two.", "pcm:Two."]
    assert _trace(second) == ["Three.", "pcm:Three."]
    assert len(client.sessions) == 1
    assert client.sessions[0].sent == ["One.", "Two.", "Three."]
    assert client.closed == 1
    audio = first[1]
    assert (audio.mime_type, audio.renderer) == ("audio/pcm;rate=24000", "gemini-live")


@pytest.mark.asyncio
async def test_connection_is_output_only_and_told_to_read_verbatim():
    client = _Client()
    renderer = GeminiLiveRenderer(client, model=MODEL, voice="Kore")

    await renderer.connect()

    model, config = client.configs[0]
    assert model == MODEL
    assert set(config) == {"response_modalities", "system_instruction", "speech_config"}
    assert config["response_modalities"] == ["AUDIO"]
    assert "exactly" in config["system_instruction"]
    voice = config["speech_config"]["voice_config"]["prebuilt_voice_config"]
    assert voice == {"voice_name": "Kore"}


@pytest.mark.asyncio
async def test_only_committed_sentences_are_spoken():
    client = _Client()

    async def events():
        yield VoiceTurnEvent("t", VoiceTurnEventKind.PROGRESS, "working")
        yield VoiceTurnEvent(
            "t", VoiceTurnEventKind.PENDING_APPROVAL, CONFIRMATION_PROMPT
        )

    items = await _collect(_session(client).speak(events()))

    assert _trace(items) == ["PROGRESS", "PENDING_APPROVAL"]
    assert client.sessions == []


@pytest.mark.parametrize(
    "script",
    [
        ConnectionError("secret-detail"),
        lambda text: [ConnectionError("secret-detail")],
        lambda text: [_message(done=True)],
        lambda text: [],
    ],
    ids=["connect-fails", "receive-fails", "silent-turn", "socket-closed"],
)
@pytest.mark.asyncio
async def test_local_voice_takes_over_before_the_first_audio_byte(script, caplog):
    backend = _LocalBackend()
    session = _session(_Client(script), backend)

    await session.start()
    items = await _collect(session.speak(_answer("One.", "Two.")))

    assert _trace(items) == ["One.", "wav:One.", "Two.", "wav:Two."]
    assert backend.texts == ["One.", "Two."]
    assert (items[1].mime_type, items[1].renderer) == ("audio/wav", "kokoro")
    assert "secret-detail" not in caplog.text


@pytest.mark.parametrize(
    "script",
    [
        lambda text: [_message(b"partial"), ConnectionError("down")],
        lambda text: _spoken(text) if text == "One." else [ConnectionError("down")],
    ],
    ids=["mid-first-sentence", "second-sentence"],
)
@pytest.mark.asyncio
async def test_after_first_audio_byte_audio_stops_and_text_continues(script):
    backend = _LocalBackend()
    client = _Client(script)

    items = await _collect(
        _session(client, backend).speak(_answer("One.", "Two.", "Three."))
    )

    trace = _trace(items)
    assert trace.count("AUDIO_UNAVAILABLE") == 1
    assert [t for t in trace if t in ("One.", "Two.", "Three.")] == [
        "One.",
        "Two.",
        "Three.",
    ]
    assert trace[-1] == "Three."
    assert backend.texts == []
    assert len(client.sessions) == 1, "a heard sentence must never be replayed"
    failure = next(
        i
        for i in items
        if getattr(i, "kind", None) is VoiceTurnEventKind.AUDIO_UNAVAILABLE
    )
    assert failure.message == AUDIO_UNAVAILABLE_MESSAGE


@pytest.mark.asyncio
async def test_next_answer_returns_to_gemini_after_a_failure():
    down = lambda text: [ConnectionError("down")]  # noqa: E731
    session = _session(_Client(down, down, _spoken))

    first = await _collect(session.speak(_answer("One.")))
    second = await _collect(session.speak(_answer("Two.", turn="turn-2")))

    assert _trace(first) == ["One.", "wav:One."]
    assert _trace(second) == ["Two.", "pcm:Two."]


@pytest.mark.asyncio
async def test_dead_prewarmed_connection_is_reopened_once():
    client = _Client(lambda text: [ConnectionError("idle timeout")], _spoken)
    backend = _LocalBackend()
    session = _session(client, backend)
    await session.start()

    items = await _collect(session.speak(_answer("One.")))

    assert _trace(items) == ["One.", "pcm:One."]
    assert len(client.sessions) == 2
    assert backend.texts == []


@pytest.mark.asyncio
async def test_stalled_gemini_times_out_into_local_voice():
    client = _Client(lambda text: [asyncio.Event()])
    session = VoiceRenderSession(
        GeminiLiveRenderer(client, model=MODEL, timeout=0.05),
        fallback=LocalTTSRenderer(_LocalBackend()),
    )

    items = await asyncio.wait_for(_collect(session.speak(_answer("One."))), timeout=2)

    assert _trace(items) == ["One.", "wav:One."]


@pytest.mark.parametrize("fallback", [None, "failing"])
@pytest.mark.asyncio
async def test_no_working_renderer_keeps_the_text(fallback):
    session = VoiceRenderSession(
        GeminiLiveRenderer(_Client(ConnectionError("down")), model=MODEL),
        fallback=LocalTTSRenderer(_LocalBackend(fails=True)) if fallback else None,
    )

    items = await _collect(session.speak(_answer("One.", "Two.")))

    assert _trace(items) == ["One.", "AUDIO_UNAVAILABLE", "Two."]


@pytest.mark.asyncio
async def test_abandoned_answer_drops_the_connection_so_no_stale_audio_plays():
    client = _Client()
    session = _session(client)
    generator = _Sentences("One.", "Two.")
    answer = AuthorizedVoiceStreamer(generator).stream(ReadyToAnswer("t", {}))
    spoken = session.speak(answer)

    await anext(spoken)
    await anext(spoken)
    await spoken.aclose()

    assert client.closed == 1
    assert generator.closed
    items = await _collect(session.speak(_answer("Three.", turn="turn-2")))
    assert _trace(items) == ["Three.", "pcm:Three."]
    assert len(client.sessions) == 2


@pytest.mark.asyncio
async def test_cancellation_is_not_turned_into_a_fallback():
    client = _Client(lambda text: [asyncio.CancelledError()])
    backend = _LocalBackend()

    with pytest.raises(asyncio.CancelledError):
        await _collect(_session(client, backend).speak(_answer("One.")))

    assert backend.texts == []
    assert client.closed == 1


@pytest.mark.asyncio
async def test_session_speaks_one_answer_at_a_time_and_not_after_close():
    session = _session(_Client())
    first = session.speak(_answer("One."))
    await anext(first)

    with pytest.raises(VoiceTurnTransitionError):
        await anext(session.speak(_answer("Two.", turn="turn-2")))

    await first.aclose()
    await session.close()
    with pytest.raises(VoiceTurnTransitionError):
        await anext(session.speak(_answer("Three.", turn="turn-3")))


def test_fallback_rejects_a_hosted_tts_backend():
    backend = _LocalBackend()
    backend.backend_id = "elevenlabs"

    with pytest.raises(ValueError, match="local"):
        LocalTTSRenderer(backend)


@pytest.mark.asyncio
async def test_real_sdk_sends_an_output_only_setup_and_the_exact_text(monkeypatch):
    """Offline check of the wire format: only the websocket is faked."""
    genai = pytest.importorskip("google.genai")
    sent = []
    part = {
        "inlineData": {
            "mimeType": "audio/pcm;rate=24000",
            "data": base64.b64encode(b"pcm").decode(),
        }
    }
    replies = [
        {"setupComplete": {}},
        {"serverContent": {"modelTurn": {"parts": [part]}}},
        {"serverContent": {"turnComplete": True}},
    ]

    class _Socket:
        async def send(self, payload):
            sent.append(json.loads(payload))

        async def recv(self, decode=False):
            return json.dumps(replies.pop(0)).encode()

        async def close(self):
            pass

    class _Connect:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return _Socket()

        async def __aexit__(self, *exc):
            pass

    monkeypatch.setattr("google.genai.live.ws_connect", _Connect)
    renderer = GeminiLiveRenderer(
        genai.Client(api_key="offline-test"), model=MODEL, voice="Kore"
    )

    chunks = await _collect(renderer.render("Read me exactly."))
    await renderer.close()

    assert [chunk.data for chunk in chunks] == [b"pcm"]
    setup = sent[0]["setup"]
    assert "tools" not in setup
    assert setup["generationConfig"]["responseModalities"] == ["AUDIO"]
    turn = sent[1]["client_content" if "client_content" in sent[1] else "clientContent"]
    assert turn["turns"][0]["parts"][0]["text"] == "Read me exactly."


@pytest.mark.asyncio
async def test_delayed_turn_complete_waits_for_the_audio_playback_time():
    """Gemini may hold turn_complete until the audio would have played."""
    release = asyncio.Event()
    one_second = b"x" * 48_000
    client = _Client(lambda text: [_message(one_second), release, _message(done=True)])
    renderer = GeminiLiveRenderer(client, model=MODEL, timeout=0.05)
    asyncio.get_running_loop().call_later(0.3, release.set)

    chunks = await _collect(renderer.render("A long sentence."))

    assert [len(chunk.data) for chunk in chunks] == [48_000]


@pytest.mark.parametrize("close_during_render", [False, True])
@pytest.mark.asyncio
async def test_closing_the_session_stops_audio_and_opens_nothing_new(
    close_during_render,
):
    closed = asyncio.Event()

    def script(text):
        if close_during_render:
            return [closed, ConnectionError("socket closed")]
        return _spoken(text)

    client = _Client(script)
    backend = _LocalBackend()
    session = _session(client, backend)
    spoken = session.speak(_answer("One.", "Two."))
    assert (await anext(spoken)).message == "One."

    if close_during_render:
        rest = asyncio.create_task(_collect(spoken))
        await asyncio.sleep(0.01)
        await session.close()
        closed.set()
        items = await rest
        assert _trace(items) == ["Two."]
    else:
        await anext(spoken)
        await session.close()
        items = await _collect(spoken)
        assert _trace(items) == ["Two."]

    assert len(client.sessions) == 1
    assert client.closed == 1
    assert backend.texts == []


@pytest.mark.asyncio
async def test_concurrent_connects_share_one_connection():
    release = asyncio.Event()
    client = _Client()
    connect = client.connect

    def slow_connect(**kwargs):
        connection = connect(**kwargs)

        class _Slow:
            async def __aenter__(self):
                await release.wait()
                return await connection.__aenter__()

            async def __aexit__(self, *exc):
                await connection.__aexit__(*exc)

        return _Slow()

    client.connect = slow_connect
    renderer = GeminiLiveRenderer(client, model=MODEL)

    first = asyncio.create_task(renderer.connect())
    second = asyncio.create_task(renderer.connect())
    await asyncio.sleep(0.01)
    release.set()
    await asyncio.gather(first, second)
    await renderer.close()

    assert len(client.sessions) == 1
    assert client.closed == 1


@pytest.mark.asyncio
async def test_cancel_arriving_with_a_message_is_not_swallowed():
    """asyncio.wait_for on Python 3.11 can drop a cancel in this window."""
    arrived = asyncio.get_running_loop().create_future()

    class _Session:
        async def send_client_content(self, **kwargs):
            pass

        async def receive(self):
            yield await arrived
            await asyncio.Event().wait()

    renderer = GeminiLiveRenderer(_Client(), model=MODEL)
    renderer._session = _Session()
    task = asyncio.create_task(_collect(renderer.render("One.")))
    await asyncio.sleep(0.01)

    arrived.set_result(_message(b"pcm"))
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(asyncio.shield(task), timeout=1)


@pytest.mark.asyncio
async def test_lines_with_nothing_to_pronounce_are_not_rendered():
    client = _Client()

    items = await _collect(_session(client).speak(_answer("One.", "---", "Two.")))

    assert _trace(items) == ["One.", "pcm:One.", "---", "Two.", "pcm:Two."]
    assert client.sessions[0].sent == ["One.", "Two."]
