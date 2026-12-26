"""Tests for continuous microphone capture helpers."""

from __future__ import annotations

import io
import queue
import struct
import sys
import wave
from types import SimpleNamespace

import numpy as np
import pytest

from openjarvis.speech.capture import (
    MicCapture,
    frames_to_wav,
    pcm_rms,
)


def test_pcm_rms_silence():
    assert pcm_rms(bytes(2560)) == 0.0


def test_pcm_rms_constant_amplitude():
    frame = struct.pack("1280h", *([1000] * 1280))
    assert pcm_rms(frame) == pytest.approx(1000.0)


def test_pcm_rms_empty():
    assert pcm_rms(b"") == 0.0


def test_frames_to_wav_roundtrip():
    frames = [struct.pack("1280h", *([500] * 1280)), bytes(2560)]
    wav_bytes = frames_to_wav(frames, sample_rate=16000)
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == 16000
        assert wf.getnframes() == 2560


class _FakeInputStream:
    """Sounddevice InputStream fake — captures the callback for manual feeding."""

    instances = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.callback = kwargs["callback"]
        self.started = False
        self.closed = False
        _FakeInputStream.instances.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.started = False

    def close(self):
        self.closed = True


def _install_sd(monkeypatch):
    fake = SimpleNamespace(InputStream=_FakeInputStream)
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    _FakeInputStream.instances.clear()
    return fake


def _frame(amplitude: int = 0) -> np.ndarray:
    return np.full((1280, 1), amplitude, dtype=np.int16)


def test_capture_delivers_timestamped_frames(monkeypatch):
    _install_sd(monkeypatch)
    capture = MicCapture()
    capture.start()
    stream = _FakeInputStream.instances[0]
    assert stream.started

    stream.callback(_frame(100), 1280, None, None)
    pcm, captured_at = capture.read(timeout=0.1)
    assert len(pcm) == 2560
    assert captured_at > 0
    capture.stop()
    assert stream.closed


def test_capture_device_forwarded(monkeypatch):
    _install_sd(monkeypatch)
    capture = MicCapture(device="Scarlett Solo")
    capture.start()
    assert _FakeInputStream.instances[0].kwargs["device"] == "Scarlett Solo"
    capture.stop()


def test_discard_before_drops_old_frames(monkeypatch):
    _install_sd(monkeypatch)
    capture = MicCapture()
    capture.start()
    stream = _FakeInputStream.instances[0]

    stream.callback(_frame(), 1280, None, None)
    pcm1, ts1 = capture.read(timeout=0.1)

    stream.callback(_frame(), 1280, None, None)
    stream.callback(_frame(), 1280, None, None)

    # Re-queue the first frame artificially by feeding through the callback
    # ordering: discard everything captured after ts1 (the two new frames
    # are newer, so nothing is dropped with an older cutoff).
    assert capture.discard_before(ts1) == 0
    assert capture.discard_before(ts1 + 1000) == 2
    capture.stop()


def test_flush_empties_queue(monkeypatch):
    _install_sd(monkeypatch)
    capture = MicCapture()
    capture.start()
    stream = _FakeInputStream.instances[0]
    for _ in range(3):
        stream.callback(_frame(), 1280, None, None)
    assert capture.flush() == 3
    with pytest.raises(queue.Empty):
        capture.read(timeout=0.01)
    capture.stop()


def test_bounded_queue_drops_oldest(monkeypatch):
    _install_sd(monkeypatch)
    capture = MicCapture(max_frames=2)
    capture.start()
    stream = _FakeInputStream.instances[0]
    for amplitude in (1, 2, 3):
        stream.callback(_frame(amplitude), 1280, None, None)
    # The first frame was dropped; only the two newest remain.
    first, _ = capture.read(timeout=0.1)
    assert struct.unpack("1280h", first)[0] == 2
    second, _ = capture.read(timeout=0.1)
    assert struct.unpack("1280h", second)[0] == 3
    capture.stop()


def test_start_requires_sounddevice(monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", None)
    capture = MicCapture()
    with pytest.raises((RuntimeError, ImportError)):
        capture.start()
