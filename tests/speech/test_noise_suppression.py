"""Constant background noise (PC fans, hum) is learned and ignored."""

from __future__ import annotations

import io
import sys
import wave
from types import SimpleNamespace

import numpy as np
import pytest

from openjarvis.speech.voice_io import (
    AmbientNoise,
    BargeInMonitor,
    record_until_silence,
    reduce_stationary_noise,
)

RATE = 16000
CHUNK = 1024
_rng = np.random.default_rng(0)


def _fan(n: int = CHUNK, level: float = 800.0) -> np.ndarray:
    """Fan-like noise: a hum plus broadband hiss, RMS around ``level``."""
    t = np.arange(n) / RATE
    hum = np.sin(2 * np.pi * 120 * t) + 0.5 * np.sin(2 * np.pi * 240 * t)
    hiss = _rng.normal(0, 1, n)
    sig = hum + hiss
    return sig / np.sqrt(np.mean(sig**2)) * level


def _voice(n: int = CHUNK, level: float = 6000.0) -> np.ndarray:
    t = np.arange(n) / RATE
    sig = np.sin(2 * np.pi * 440 * t) + 0.6 * np.sin(2 * np.pi * 1320 * t)
    return sig / np.sqrt(np.mean(sig**2)) * level


def _pcm(x: np.ndarray) -> bytes:
    return np.clip(x, -32768, 32767).astype("<i2").tobytes()


def _rms(pcm: bytes) -> float:
    x = np.frombuffer(pcm, "<i2").astype(float)
    return float(np.sqrt(np.mean(x**2)))


class _Stream:
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = iter(chunks)
        self.reads = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def read(self, n):
        self.reads += 1
        return next(self.chunks), False


def _install(monkeypatch, stream: _Stream) -> None:
    monkeypatch.setitem(
        sys.modules, "sounddevice", SimpleNamespace(RawInputStream=lambda **k: stream)
    )


def _wav_samples(wav_bytes: bytes) -> bytes:
    with wave.open(io.BytesIO(wav_bytes)) as wf:
        return wf.readframes(wf.getnframes())


def test_floor_tracks_quietest_recent_chunk() -> None:
    noise = AmbientNoise(margin=2.0)
    for _ in range(10):
        noise.observe(_pcm(_fan(level=800)))
    noise.observe(_pcm(_voice()))
    assert 700 < noise.floor < 900
    assert noise.threshold(500) == pytest.approx(noise.floor * 2.0)
    assert noise.threshold(5000) == 5000  # a quiet room keeps the base level


def test_nothing_counts_as_speech_before_the_floor_settles() -> None:
    noise = AmbientNoise()
    assert noise.observe(_pcm(_fan())) == float("inf")


def test_constant_fan_noise_does_not_start_a_recording(monkeypatch) -> None:
    # The fan alone is louder than the fixed 500 threshold: without noise
    # tracking this would be "speech" for the full recording.
    stream = _Stream([_pcm(_fan()) for _ in range(200)])
    _install(monkeypatch, stream)

    audio = record_until_silence(
        require_speech=True, noise=AmbientNoise(), startup_silence_seconds=1.0
    )

    assert audio == b""
    assert stream.reads == int(1.0 * RATE / CHUNK)


def test_speech_over_fan_noise_ends_when_the_speaker_stops(monkeypatch) -> None:
    chunks = (
        [_pcm(_fan()) for _ in range(5)]
        + [_pcm(_voice() + _fan()) for _ in range(10)]
        + [_pcm(_fan()) for _ in range(200)]
    )
    stream = _Stream(chunks)
    _install(monkeypatch, stream)

    audio = record_until_silence(
        require_speech=True, noise=AmbientNoise(), silence_seconds=0.5
    )

    assert audio
    silence_chunks = int(0.5 * RATE / CHUNK)
    assert stream.reads == 5 + 10 + silence_chunks


def test_recording_is_denoised(monkeypatch) -> None:
    chunks = (
        [_pcm(_fan()) for _ in range(20)]
        + [_pcm(_voice() + _fan()) for _ in range(10)]
        + [_pcm(_fan()) for _ in range(30)]
    )
    _install(monkeypatch, _Stream(chunks))

    raw = _wav_samples(
        record_until_silence(noise=AmbientNoise(), silence_seconds=0.5, denoise=False)
    )
    _install(monkeypatch, _Stream(chunks))
    clean = _wav_samples(
        record_until_silence(noise=AmbientNoise(), silence_seconds=0.5)
    )

    # The fan-only lead-in kept before speech gets much quieter once denoised.
    lead = 5 * CHUNK * 2
    assert _rms(clean[:lead]) < _rms(raw[:lead]) * 0.3


def test_reduce_stationary_noise_keeps_voice_and_removes_fan() -> None:
    n = RATE  # one second
    fan_sample = _fan(n)
    voice = _voice(n, level=3000)
    noisy = voice + _fan(n)

    out = np.frombuffer(
        reduce_stationary_noise(_pcm(noisy), _pcm(fan_sample)), "<i2"
    ).astype(float)

    residual_before = np.sqrt(np.mean((noisy - voice) ** 2))
    residual_after = np.sqrt(np.mean((out - voice) ** 2))
    assert residual_after < residual_before * 0.6
    assert np.sqrt(np.mean(out**2)) > 0.8 * 3000  # the voice survives


def test_reduce_stationary_noise_without_a_noise_sample_is_a_no_op() -> None:
    pcm = _pcm(_voice())
    assert reduce_stationary_noise(pcm, b"") == pcm


def test_quiet_room_audio_is_left_untouched() -> None:
    noise = AmbientNoise()
    for _ in range(10):
        noise.observe(bytes(CHUNK * 2))
    pcm = _pcm(_voice())
    assert noise.denoise(pcm) == pcm


def test_barge_in_ignores_fan_noise_but_hears_the_user() -> None:
    noise = AmbientNoise(margin=2.5)
    for _ in range(20):
        noise.observe(_pcm(_fan(level=1000)))
    floor_before = noise.floor

    # Base trigger 1500 would fire on a 1000-RMS fan with a little hum boost;
    # the learned floor (x2.5) lifts it above the fan.
    monitor = BargeInMonitor(threshold=1500, noise=noise, silence_seconds=0.2)
    for _ in range(20):
        monitor.feed(_pcm(_fan(level=1600)))
    assert not monitor.triggered.is_set()

    for _ in range(5):
        monitor.feed(_pcm(_voice() + _fan(level=1000)))
    assert monitor.triggered.is_set()
    assert noise.floor == floor_before  # playback never teaches the floor


def _seconds(n: float) -> int:
    return int(n * RATE / CHUNK)


def test_speech_that_starts_late_is_not_cut_off(monkeypatch) -> None:
    # Hands-free waits for speech as long as it takes, then records the
    # whole sentence: neither the wait nor a 5 s cap may cut it short.
    wait, talk = _seconds(4), _seconds(7)
    chunks = (
        [_pcm(_fan()) for _ in range(wait)]
        + [_pcm(_voice() + _fan()) for _ in range(talk)]
        + [_pcm(_fan()) for _ in range(200)]
    )
    stream = _Stream(chunks)
    _install(monkeypatch, stream)

    audio = record_until_silence(
        require_speech=True,
        noise=AmbientNoise(),
        silence_seconds=0.5,
        startup_silence_seconds=None,
        denoise=False,
    )

    assert stream.reads == wait + talk + _seconds(0.5)
    samples = len(_wav_samples(audio)) // 2
    # The whole sentence plus at most a short lead-in, not the 4 s wait.
    assert talk * CHUNK <= samples <= (talk + _seconds(0.5) + _seconds(0.6)) * CHUNK


def test_long_speech_does_not_raise_the_noise_floor(monkeypatch) -> None:
    # Talking for longer than the floor's 3 s memory must not make the
    # talking itself look like background noise.
    talk = _seconds(6)
    chunks = (
        [_pcm(_fan()) for _ in range(10)]
        + [_pcm(_voice() + _fan()) for _ in range(talk)]
        + [_pcm(_fan()) for _ in range(200)]
    )
    stream = _Stream(chunks)
    _install(monkeypatch, stream)
    noise = AmbientNoise()

    record_until_silence(
        require_speech=True, noise=noise, silence_seconds=0.5, denoise=False
    )

    assert stream.reads == 10 + talk + _seconds(0.5)
    assert noise.floor < 1000
