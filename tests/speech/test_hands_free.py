"""Hands-free voice chat: wake-word gating, exit phrase and spoken approval."""

from __future__ import annotations

import queue
import threading
import time
from types import SimpleNamespace

import pytest

from openjarvis.cli import _voice_chat
from openjarvis.cli._voice_chat import (
    VOICE_EXIT,
    VoiceSession,
    _split_for_speech,
    confirm_by_voice,
    is_affirmative,
    is_stop_phrase,
    listen_hands_free,
    match_wake_word,
    speak,
    speak_stream,
)
from openjarvis.speech.tts import TTSResult


class _Console:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def print(self, message="", **_kwargs) -> None:
        self.messages.append(str(message))


class _STT:
    supports_hotwords = True

    def __init__(self, texts: list[str]) -> None:
        self.texts = list(texts)
        self.calls: list[dict] = []

    def transcribe(self, audio, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(text=self.texts.pop(0))


def _session(monkeypatch, texts, recordings=None) -> tuple[VoiceSession, _STT, list]:
    stt = _STT(texts)
    session = VoiceSession(config=SimpleNamespace(speech=SimpleNamespace()))
    monkeypatch.setattr(session, "get_stt_backend", lambda: stt)
    monkeypatch.setattr(session, "get_stt_language", lambda: "en")
    clips = list(recordings) if recordings is not None else [b"wav"] * len(texts)
    monkeypatch.setattr(
        "openjarvis.speech.voice_io.record_until_silence",
        lambda **_kwargs: clips.pop(0),
    )
    spoken: list[str] = []
    monkeypatch.setattr(
        _voice_chat, "speak", lambda text, _console, _session=None: spoken.append(text)
    )
    return session, stt, spoken


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Jarvis, open Firefox.", "open Firefox."),
        ("jarvis what time is it?", "what time is it?"),
        ("Hey Jarvis, lock the screen", "lock the screen"),
        ("Jarvis.", ""),
        ("Open Firefox, Jarvis", None),
        ("I told Jarvis about it", None),
        ("Jarvisson is here", None),
        ("", None),
    ],
)
def test_match_wake_word(text, expected):
    assert match_wake_word(text, "Jarvis") == expected


@pytest.mark.parametrize(
    ("reply", "approved"),
    [
        ("Yes.", True),
        ("yes, do it", True),
        ("Jarvis, yes", True),
        ("Confirm", True),
        ("No.", False),
        ("Yes, no wait", False),
        ("don't do that", False),
        ("Maybe", False),
        ("", False),
    ],
)
def test_is_affirmative(reply, approved):
    assert is_affirmative(reply) is approved


def test_stop_phrase():
    assert is_stop_phrase("Goodbye.")
    assert is_stop_phrase("stop listening")
    assert not is_stop_phrase("say goodbye to Anna")


def test_speech_without_wake_word_is_ignored(monkeypatch):
    session, stt, _ = _session(
        monkeypatch, ["what a nice day", "Jarvis, what time is it?"]
    )
    assert listen_hands_free(_Console(), session) == "what time is it?"
    # The wake word is passed to the STT model as a vocabulary hint.
    assert stt.calls[0]["hotwords"] == "Jarvis"


def test_silence_is_never_transcribed(monkeypatch):
    session, stt, _ = _session(
        monkeypatch, ["Jarvis, hello"], recordings=[b"", b"", b"wav"]
    )
    assert listen_hands_free(_Console(), session) == "hello"
    assert len(stt.calls) == 1


def test_wake_word_alone_prompts_for_command(monkeypatch):
    session, _, spoken = _session(monkeypatch, ["Jarvis.", "open the files app"])
    assert listen_hands_free(_Console(), session) == "open the files app"
    assert spoken == ["Yes?"]


def test_goodbye_exits(monkeypatch):
    session, _, _ = _session(monkeypatch, ["Jarvis, goodbye."])
    assert listen_hands_free(_Console(), session) is VOICE_EXIT


@pytest.mark.parametrize(
    ("texts", "recordings", "approved"),
    [
        (["Yes."], None, True),
        (["No."], None, False),
        (["mumble"], None, False),
        ([], [b""], False),  # silence denies
    ],
)
def test_confirm_by_voice(monkeypatch, texts, recordings, approved):
    session, _, spoken = _session(monkeypatch, texts, recordings=recordings)
    prompt = "Allow execution of tool 'shell_exec' with args {'command': 'ls'}?"
    assert confirm_by_voice(prompt, _Console(), session) is approved
    # The exact command is read out before approval.
    assert "ls" in spoken[0] and "{" not in spoken[0]


def test_wake_word_listening_waits_for_speech_without_a_time_limit(monkeypatch):
    session, _, _ = _session(monkeypatch, ["Jarvis.", "open the files app"])
    seen: list[dict] = []
    clips = [b"wav", b"wav"]

    def record(**kwargs):
        seen.append(kwargs)
        return clips.pop(0)

    monkeypatch.setattr("openjarvis.speech.voice_io.record_until_silence", record)

    listen_hands_free(_Console(), session)

    # Waiting for "Jarvis" never times out (no gap where the mic is closed);
    # the command after "Yes?" still gives up if the user says nothing.
    assert seen[0]["startup_silence_seconds"] is None
    assert seen[1].get("startup_silence_seconds", 5.0) is not None


# --- speak_stream: speaking a reply while it is still being written ----------


class _RecordingTts:
    backend_id = "kokoro"

    def __init__(self, on_synthesize=None) -> None:
        self.texts: list[str] = []
        self._on_synthesize = on_synthesize

    def synthesize(self, text, **_kwargs):
        if self._on_synthesize is not None:
            self._on_synthesize(text)
        self.texts.append(text)
        return TTSResult(audio=text.encode(), sample_rate=24000, format="wav")


class _OpenCloseMonitor:
    """Barge-in monitor fake that records whether the mic is open."""

    def __init__(self) -> None:
        self.triggered = threading.Event()
        self.open = False
        self.opened = 0

    def start(self):
        self.open = True
        self.opened += 1
        return self

    def close(self) -> None:
        self.open = False


def _tts_session(monkeypatch, tts, *, monitor=None) -> tuple[VoiceSession, list]:
    session = VoiceSession(config=SimpleNamespace(speech=SimpleNamespace()))
    monkeypatch.setattr(session, "get_tts_backend", lambda: tts)
    monkeypatch.setattr(
        session, "get_voice_preferences", lambda: ("kokoro", "bm_george", 1.0)
    )
    monkeypatch.setattr(session, "barge_in_settings", lambda: (True, 1500))
    monkeypatch.setattr(session, "get_stt_backend", lambda: object())
    monkeypatch.setattr(session, "noise_filter", lambda: None)
    if monitor is not None:
        monkeypatch.setattr(
            "openjarvis.speech.voice_io.BargeInMonitor", lambda **_kw: monitor
        )
    played: list[bytes] = []
    monkeypatch.setattr(
        "openjarvis.speech.voice_io.play_wav",
        lambda audio, **_kw: played.append(audio),
    )

    def play_interruptible(audio, sample_rate=24000, *, interrupt):
        played.append(audio)
        return True

    monkeypatch.setattr(
        "openjarvis.speech.voice_io.play_wav_interruptible", play_interruptible
    )
    return session, played


def test_speak_stream_plays_chunks_as_they_arrive(monkeypatch):
    produced_second = threading.Event()
    synthesized_after_produced: list[bool] = []

    tts = _RecordingTts(
        on_synthesize=lambda text: synthesized_after_produced.append(
            text != "Two." or produced_second.is_set()
        )
    )
    session, played = _tts_session(monkeypatch, tts)

    def chunks():
        yield "One."
        # The second sentence is only written once the first one is playing.
        for _ in range(200):
            if played:
                break
            time.sleep(0.01)
        assert played == [b"One."]
        produced_second.set()
        yield "Two."

    assert speak_stream(chunks(), _Console(), session) is None
    assert played == [b"One.", b"Two."]
    assert tts.texts == ["One.", "Two."]
    assert all(synthesized_after_produced)


def test_speak_text_unchanged(monkeypatch):
    tts = _RecordingTts()
    session, played = _tts_session(monkeypatch, tts)
    text = (
        "The first sentence is ready for playback. "
        "The second one follows it. And the third ends it."
    )

    assert speak(text, _Console(), session) is None
    assert tts.texts == _split_for_speech(text)
    assert played == [chunk.encode() for chunk in _split_for_speech(text)]


def test_stream_sync_point_closes_monitor_and_sets_idle(monkeypatch):
    monitor = _OpenCloseMonitor()
    tts = _RecordingTts()
    session, played = _tts_session(monkeypatch, tts, monitor=monitor)
    pieces: queue.Queue = queue.Queue()
    idle = threading.Event()
    seen_at_idle: list = []
    result: list = []

    speaker = threading.Thread(
        target=lambda: result.append(
            speak_stream(
                iter(pieces.get, None),
                _Console(),
                session,
                interruptible=True,
                idle=idle,
            )
        ),
        daemon=True,
    )
    speaker.start()
    pieces.put("I will delete the old report now.")
    pieces.put("")  # sync point: everything before it has to play first
    assert idle.wait(2)
    seen_at_idle.append((list(played), monitor.open))
    # More text after the sync point plays with the monitor open again.
    pieces.put("Done, it is gone.")
    pieces.put(None)
    speaker.join(2)

    assert not speaker.is_alive()
    assert result == [None]
    assert seen_at_idle == [([b"I will delete the old report now."], False)]
    assert played == [b"I will delete the old report now.", b"Done, it is gone."]
    assert monitor.opened == 2
    assert not monitor.open
