"""Tests for the always-on VoiceChannel with fully fake audio backends."""

from __future__ import annotations

import queue
import struct
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from openjarvis.channels._stubs import ChannelStatus
from openjarvis.channels.voice import VoiceChannel, VoiceState, speakable_text
from openjarvis.core.config import VoiceChannelConfig
from openjarvis.speech.wake_word import WakeWordDetection

_FRAME = 1280  # samples per frame


def _frame(amplitude: int) -> bytes:
    return struct.pack(f"{_FRAME}h", *([amplitude] * _FRAME))


SILENCE = _frame(0)
SPEECH = _frame(1000)  # above the default 500 RMS silence threshold
WAKE = _frame(2000)  # the fake wake backend treats this as the wake word


class FakeCapture:
    """Scriptable stand-in for MicCapture."""

    def __init__(self) -> None:
        self.frames: "queue.Queue" = queue.Queue()
        self.started = False
        self.stopped = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def feed(self, pcm: bytes, ts: float | None = None) -> None:
        self.frames.put((pcm, ts if ts is not None else time.time()))

    def read(self, timeout: float = 0.5):
        return self.frames.get(timeout=timeout)

    def flush(self) -> int:
        return 0

    def discard_before(self, timestamp: float) -> int:
        return 0


class FakeWakeBackend:
    """Detects the wake word when it sees a high-amplitude marker frame."""

    def __init__(self) -> None:
        self.reset_count = 0

    def process(self, pcm: bytes):
        samples = struct.unpack(f"{len(pcm) // 2}h", pcm)
        if max(samples) >= 2000:
            return WakeWordDetection(model="hydro", score=0.9)
        return None

    def reset(self) -> None:
        self.reset_count += 1

    def health(self) -> bool:
        return True


class FakeSTT:
    def __init__(self, text: str = "quelle heure est-il ?") -> None:
        self.text = text
        self.calls = 0

    def transcribe(self, audio, *, format="wav", language=None):
        self.calls += 1
        return SimpleNamespace(text=self.text, language=language)


class FakeTTS:
    backend_id = "kokoro"

    def __init__(self) -> None:
        self.synthesized: list[str] = []

    def synthesize(self, text, **kwargs):
        self.synthesized.append(text)
        return SimpleNamespace(audio=b"wav-bytes", sample_rate=24000)


def _voice_config(**overrides) -> VoiceChannelConfig:
    defaults = {
        "silence_seconds": 0.16,  # 2 frames of silence end the utterance
        "startup_timeout_seconds": 1.0,
        "acknowledgement_beep": False,
        "follow_up_seconds": 0.0,
    }
    defaults.update(overrides)
    return VoiceChannelConfig(**defaults)


def _fake_config(voice_cfg: VoiceChannelConfig) -> SimpleNamespace:
    """Minimal config namespace — keeps tests off the real user config."""
    return SimpleNamespace(
        channel=SimpleNamespace(voice=voice_cfg),
        speech=SimpleNamespace(
            language="fr",
            tts_backend="kokoro",
            voice_id="ff_siwis",
            voice_speed=1.0,
        ),
    )


def _make_channel(monkeypatch, *, stt_text="quelle heure est-il ?", **cfg_overrides):
    played = threading.Event()
    play_mock = Mock(side_effect=lambda *a, **k: played.set())
    monkeypatch.setattr("openjarvis.speech.voice_io.play_wav", play_mock)

    capture = FakeCapture()
    stt = FakeSTT(stt_text)
    tts = FakeTTS()
    voice_cfg = _voice_config(**cfg_overrides)
    channel = VoiceChannel(
        config=_fake_config(voice_cfg),
        voice_config=voice_cfg,
        capture=capture,
        wake_backend=FakeWakeBackend(),
        stt_backend=stt,
        tts_backend=tts,
    )
    return channel, capture, stt, tts, played


def _scripted_turn(capture: FakeCapture) -> None:
    for _ in range(3):
        capture.feed(SILENCE)
    capture.feed(WAKE)
    for _ in range(3):
        capture.feed(SPEECH)
    for _ in range(3):
        capture.feed(SILENCE)


def test_full_turn_end_to_end(monkeypatch):
    channel, capture, stt, tts, played = _make_channel(monkeypatch)
    handled = threading.Event()
    received = []

    def handler(cm):
        received.append(cm)
        handled.set()
        # Mimic what JarvisSystem.wire_channel does with the reply.
        channel.send(cm.conversation_id, "Il est midi.", conversation_id=cm.message_id)

    channel.on_message(handler)
    channel.connect()
    assert channel.status() == ChannelStatus.CONNECTED

    _scripted_turn(capture)

    assert handled.wait(timeout=5), "utterance never reached the handler"
    assert played.wait(timeout=5), "reply was never spoken"
    channel.disconnect()

    assert len(received) == 1
    message = received[0]
    assert message.channel == "voice"
    assert message.content == "quelle heure est-il ?"
    assert stt.calls == 1
    assert any("midi" in chunk for chunk in tts.synthesized)
    assert capture.stopped


def test_wake_word_stripped_from_transcript(monkeypatch):
    channel, capture, stt, _, _ = _make_channel(
        monkeypatch, stt_text="Hydro, allume la lumière"
    )
    received = []
    channel.on_message(lambda cm: received.append(cm))
    channel.connect()
    _scripted_turn(capture)

    deadline = time.time() + 5
    while not received and time.time() < deadline:
        time.sleep(0.02)
    channel.disconnect()
    assert received and received[0].content == "allume la lumière"


def test_empty_transcript_not_dispatched(monkeypatch):
    channel, capture, stt, _, _ = _make_channel(monkeypatch, stt_text="Hydro")
    received = []
    channel.on_message(lambda cm: received.append(cm))
    channel.connect()
    _scripted_turn(capture)

    time.sleep(1.0)  # the turn fully processes but dispatches nothing
    channel.disconnect()
    assert stt.calls == 1
    assert received == []


def test_no_detection_without_wake_word(monkeypatch):
    channel, capture, stt, _, _ = _make_channel(monkeypatch)
    channel.connect()
    for _ in range(5):
        capture.feed(SPEECH)  # loud audio, but never the wake marker
    time.sleep(0.5)
    channel.disconnect()
    assert stt.calls == 0


def test_input_gated_after_playback(monkeypatch):
    channel, capture, _, _, played = _make_channel(monkeypatch)

    def handler(cm):
        channel.send(cm.conversation_id, "Oui ?", conversation_id=cm.message_id)

    channel.on_message(handler)
    channel.connect()
    _scripted_turn(capture)
    assert played.wait(timeout=5)

    # Frames captured while the assistant was speaking must be ignored:
    # the gate timestamp is in the future right after playback.
    deadline = time.time() + 2
    while channel._input_gate_until == 0 and time.time() < deadline:
        time.sleep(0.01)
    assert channel._input_gate_until > time.time()
    channel.disconnect()


def test_mute_pauses_detection(monkeypatch):
    channel, capture, stt, _, _ = _make_channel(monkeypatch)
    channel.connect()
    channel.mute()
    assert channel.voice_state == VoiceState.MUTED
    _scripted_turn(capture)
    time.sleep(0.5)
    channel.unmute()
    assert channel.voice_state == VoiceState.IDLE
    channel.disconnect()
    assert stt.calls == 0


def test_send_returns_false_when_disconnected(monkeypatch):
    channel, _, _, tts, _ = _make_channel(monkeypatch)
    assert channel.send("voice", "bonjour") is False
    assert tts.synthesized == []


def test_send_empty_content_is_noop(monkeypatch):
    channel, _, _, tts, _ = _make_channel(monkeypatch)
    channel.connect()
    assert channel.send("voice", "   ") is True
    channel.disconnect()
    assert tts.synthesized == []


def test_follow_up_listening_after_reply(monkeypatch):
    channel, capture, stt, _, played = _make_channel(
        monkeypatch, follow_up_seconds=15.0
    )

    def handler(cm):
        channel.send(cm.conversation_id, "Voilà.", conversation_id=cm.message_id)

    channel.on_message(handler)
    channel.connect()
    _scripted_turn(capture)
    assert played.wait(timeout=5)

    deadline = time.time() + 5
    while time.time() < deadline:
        if channel.voice_state == VoiceState.LISTENING:
            break
        time.sleep(0.02)
    state_after_turn = channel.voice_state
    channel.disconnect()
    assert state_after_turn == VoiceState.LISTENING


def test_strip_wake_word_variants(monkeypatch):
    channel, _, _, _, _ = _make_channel(monkeypatch)
    strip = channel._strip_wake_word
    assert strip("Hydro, quelle heure est-il ?") == "quelle heure est-il ?"
    assert strip("hey hydro allume la lumière") == "allume la lumière"
    assert strip("Dis Hydro ! éteins tout") == "éteins tout"
    assert strip("quelle heure est-il ?") == "quelle heure est-il ?"
    assert strip("hydroponie est un mot") == "hydroponie est un mot"


def test_speakable_text_strips_markup():
    assert speakable_text("**Bonjour** `monde`") == "Bonjour monde"
    assert speakable_text("Vois [ce lien](https://x.y) ici") == "Vois ce lien ici"
    text = speakable_text("Texte\n```python\ndef foo(): pass\n```\nfin")
    assert "def foo" not in text
    assert speakable_text("# Titre\n- item") == "Titre item"


def test_config_section_parses(tmp_path):
    from openjarvis.core.config import load_config

    config_file = tmp_path / "config.toml"
    config_file.write_text(
        "[channel]\n"
        'default_channel = "voice"\n'
        "\n"
        "[channel.voice]\n"
        'assistant_name = "Hydro"\n'
        'wake_model_path = "~/hydro.onnx"\n'
        "wake_threshold = 0.7\n"
        "silence_seconds = 0.9\n"
    )
    config = load_config(path=config_file)
    assert config.channel.voice.assistant_name == "Hydro"
    assert config.channel.voice.wake_model_path == "~/hydro.onnx"
    assert config.channel.voice.wake_threshold == pytest.approx(0.7)
    assert config.channel.voice.silence_seconds == pytest.approx(0.9)
