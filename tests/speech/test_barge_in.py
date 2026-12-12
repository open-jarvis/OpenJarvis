"""Barge-in: talking over a spoken reply stops it and becomes the next request."""

from __future__ import annotations

import struct
import threading
from dataclasses import dataclass

from openjarvis.cli._voice_chat import (
    VOICE_EXIT,
    VoiceSession,
    interruption_command,
    is_echo,
    speak,
)
from openjarvis.speech.tts import TTSResult
from openjarvis.speech.voice_io import BargeInMonitor, _frames_to_wav


def _chunk(level: int) -> bytes:
    return struct.pack("<1024h", *([level] * 1024))


LOUD = _chunk(3000)
QUIET = _chunk(0)


# --- monitor -----------------------------------------------------------------


def _monitor(**kwargs) -> BargeInMonitor:
    return BargeInMonitor(threshold=1500, silence_seconds=0.2, **kwargs)


def test_monitor_ignores_short_bursts_and_quiet_echo():
    monitor = _monitor()
    for data in [LOUD, QUIET, LOUD, QUIET, _chunk(1000), _chunk(1000), _chunk(1000)]:
        monitor.feed(data)
    assert not monitor.triggered.is_set()


def test_monitor_triggers_on_sustained_speech_and_captures_utterance():
    monitor = _monitor()
    monitor.feed(QUIET)  # pre-roll keeps the start of the word
    for _ in range(4):
        monitor.feed(LOUD)
    assert monitor.triggered.is_set()
    assert monitor.wait_for_utterance(timeout=0) == b""  # still talking

    for _ in range(10):
        monitor.feed(QUIET)
    audio = monitor.wait_for_utterance(timeout=1)
    assert audio.startswith(b"RIFF")
    assert len(audio) > len(_frames_to_wav([QUIET, LOUD, LOUD, LOUD, LOUD], 16000))


def test_monitor_resume_rearms_after_false_trigger():
    monitor = _monitor()
    for _ in range(4):
        monitor.feed(LOUD)
    for _ in range(10):
        monitor.feed(QUIET)
    monitor.resume()
    assert not monitor.triggered.is_set()
    assert monitor.wait_for_utterance(timeout=0) == b""
    for _ in range(4):
        monitor.feed(LOUD)
    assert monitor.triggered.is_set()


def test_monitor_reads_from_stream_on_background_thread():
    chunks = iter([LOUD] * 4 + [QUIET] * 10)
    stopped = threading.Event()

    class _Stream:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            stopped.set()

        def read(self, n):
            try:
                return next(chunks), False
            except StopIteration:
                raise OSError("device gone") from None

    monitor = _monitor(stream_factory=_Stream).start()
    assert monitor.wait_for_utterance(timeout=2).startswith(b"RIFF")
    monitor.close()
    assert stopped.wait(1)


def test_monitor_with_broken_mic_never_triggers():
    def broken():
        raise OSError("no input device")

    monitor = _monitor(stream_factory=broken).start()
    monitor.close()
    assert isinstance(monitor.error, OSError)
    assert not monitor.triggered.is_set()


# --- text handling -----------------------------------------------------------


def test_echo_of_the_reply_is_recognised():
    reply = "The weather in Athens today is sunny with a high of 24 degrees."
    assert is_echo("weather in Athens today is sunny", reply)
    assert not is_echo("what about tomorrow in London", reply)
    assert not is_echo("wait no", reply)  # too short to judge


def test_interruption_command():
    assert interruption_command("What about tomorrow?") == "What about tomorrow?"
    assert interruption_command("Jarvis, what time is it", "Jarvis") == (
        "what time is it"
    )
    assert interruption_command("Stop.") is None
    assert interruption_command("Jarvis, never mind", "Jarvis") is None
    assert interruption_command("Jarvis, goodbye", "Jarvis") is VOICE_EXIT
    assert interruption_command("  ") is None
    assert interruption_command("What about tomorrow?", "Jarvis") is None
    assert interruption_command("Stop.", "Jarvis") is None


# --- speak() end to end --------------------------------------------------------


@dataclass
class _Speech:
    tts_backend: str = "kokoro"
    voice_id: str = "bm_george"
    voice_speed: float = 1.0
    language: str = "en"
    barge_in: bool = True
    barge_in_threshold: int = 1500


@dataclass
class _Config:
    speech: _Speech


class _Console:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def print(self, message) -> None:
        self.messages.append(str(message))


class _Tts:
    backend_id = "kokoro"

    def synthesize(self, text, **kwargs):
        return TTSResult(audio=text.encode(), sample_rate=24000, format="wav")


class _Transcript:
    def __init__(self, text):
        self.text = text


class _Stt:
    def __init__(self, replies):
        self.replies = list(replies)

    def transcribe(self, audio, **kwargs):
        return _Transcript(self.replies.pop(0))


class _FakeMonitor:
    """Interrupts during the chunks listed in ``interrupt_on``."""

    def __init__(self):
        self.triggered = threading.Event()
        self.closed = False
        self.resumed = 0

    def wait_for_utterance(self, timeout=None):
        return b"RIFFaudio"

    def resume(self):
        self.resumed += 1
        self.triggered.clear()

    def close(self):
        self.closed = True


def _setup(monkeypatch, *, stt_replies, interrupt_on, barge_in=True):
    session = VoiceSession(config=_Config(speech=_Speech(barge_in=barge_in)))
    monkeypatch.setattr(session, "get_tts_backend", lambda: _Tts())
    stt = _Stt(stt_replies)
    monkeypatch.setattr(session, "get_stt_backend", lambda: stt)
    monitor = _FakeMonitor()
    monkeypatch.setattr(
        "openjarvis.speech.voice_io.BargeInMonitor",
        lambda **kw: type("M", (), {"start": lambda self: monitor})(),
    )
    played: list[bytes] = []
    attempts: dict[bytes, int] = {}

    def play_interruptible(audio, sample_rate=24000, *, interrupt):
        attempts[audio] = attempts.get(audio, 0) + 1
        if audio in interrupt_on and attempts[audio] <= interrupt_on[audio]:
            interrupt.set()
            return False
        played.append(audio)
        return True

    monkeypatch.setattr(
        "openjarvis.speech.voice_io.play_wav_interruptible", play_interruptible
    )
    monkeypatch.setattr(
        "openjarvis.speech.voice_io.play_wav",
        lambda audio, sample_rate=24000: played.append(audio),
    )
    return session, monitor, played


REPLY = (
    "First, here is a long opening sentence. "
    "Second, here is the middle part of it. "
    "Third, and this is how it all ends."
)


def test_speaking_over_a_reply_stops_it_and_returns_the_question(monkeypatch):
    session, monitor, played = _setup(
        monkeypatch,
        stt_replies=["What about tomorrow?"],
        interrupt_on={b"Second, here is the middle part of it.": 1},
    )
    heard = speak(REPLY, _Console(), session, interruptible=True)
    assert heard == "What about tomorrow?"
    assert played == [b"First, here is a long opening sentence."]
    assert monitor.closed


def test_echo_trigger_replays_the_sentence_and_continues(monkeypatch):
    session, monitor, played = _setup(
        monkeypatch,
        stt_replies=["here is the middle part"],
        interrupt_on={b"Second, here is the middle part of it.": 1},
    )
    assert speak(REPLY, _Console(), session, interruptible=True) is None
    assert played == [
        b"First, here is a long opening sentence.",
        b"Second, here is the middle part of it.",
        b"Third, and this is how it all ends.",
    ]
    assert monitor.resumed == 1


def test_repeated_false_triggers_turn_barge_in_off(monkeypatch):
    session, monitor, played = _setup(
        monkeypatch,
        stt_replies=["", ""],
        interrupt_on={b"First, here is a long opening sentence.": 99},
    )
    console = _Console()
    assert speak(REPLY, console, session, interruptible=True) is None
    assert len(played) == 3
    assert any("barge_in_threshold" in m for m in console.messages)


def test_barge_in_disabled_in_config_plays_normally(monkeypatch):
    session, monitor, played = _setup(
        monkeypatch,
        stt_replies=["anything"],
        interrupt_on={b"First, here is a long opening sentence.": 1},
        barge_in=False,
    )
    assert speak(REPLY, _Console(), session, interruptible=True) is None
    assert len(played) == 3
    assert not monitor.closed  # never opened


def test_wake_word_required_to_interrupt(monkeypatch):
    session, monitor, played = _setup(
        monkeypatch,
        stt_replies=["What about tomorrow?"],
        interrupt_on={b"Second, here is the middle part of it.": 1},
    )
    assert (
        speak(REPLY, _Console(), session, interruptible=True, wake_word="Jarvis")
        is None
    )
    assert len(played) == 3
    assert monitor.resumed == 1


def test_wake_word_interrupts(monkeypatch):
    session, monitor, played = _setup(
        monkeypatch,
        stt_replies=["Jarvis, what about tomorrow?"],
        interrupt_on={b"Second, here is the middle part of it.": 1},
    )
    heard = speak(REPLY, _Console(), session, interruptible=True, wake_word="Jarvis")
    assert heard == "Jarvis, what about tomorrow?"
    assert played == [b"First, here is a long opening sentence."]
