"""Microphone recording with silence detection and audio playback helpers."""

from __future__ import annotations

import io
import logging
import wave
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from openjarvis.speech.vad import VADBackend

logger = logging.getLogger(__name__)

_SAMPLE_RATE = 16000
_CHANNELS = 1
_CHUNK = 1024
_SILENCE_THRESHOLD = 500  # RMS below this → silence
_SILENCE_SECONDS = 1.5  # seconds of silence before auto-stop
_STARTUP_SILENCE_SECONDS = 5.0  # give up early if speech never begins
_MAX_RECORD_SECONDS = 30  # safety ceiling


def _rms(data: bytes) -> float:
    """Compute RMS amplitude of 16-bit PCM bytes."""
    import struct

    n = len(data) // 2
    if n == 0:
        return 0.0
    shorts = struct.unpack(f"{n}h", data[: n * 2])
    return (sum(s * s for s in shorts) / n) ** 0.5


def _pcm16_to_float(data: bytes) -> "np.ndarray":
    """Convert 16-bit PCM bytes to float32 mono samples in [-1, 1]."""
    import numpy as np

    return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0


def record_until_silence(
    *,
    sample_rate: int = _SAMPLE_RATE,
    silence_threshold: int = _SILENCE_THRESHOLD,
    silence_seconds: float = _SILENCE_SECONDS,
    startup_silence_seconds: float = _STARTUP_SILENCE_SECONDS,
    max_seconds: float = _MAX_RECORD_SECONDS,
    vad: "VADBackend | None" = None,
) -> bytes:
    """Record from the default microphone until silence is detected.

    Returns raw WAV bytes (16-bit mono).
    Raises RuntimeError if sounddevice is not installed.

    ``vad`` optionally replaces the RMS-threshold detector for speech/silence
    decisions (e.g. a Silero VAD built by ``openjarvis.speech.vad.create_vad``).
    When omitted, the historic threshold behaviour is used unchanged. A VAD
    with a different required sample rate is ignored rather than misfiring.
    """
    try:
        import sounddevice as sd
    except ImportError:
        raise RuntimeError(
            "sounddevice is required for voice input. "
            "Install with: pip install sounddevice"
        )

    if vad is not None and vad.sample_rate is not None and vad.sample_rate != sample_rate:
        logger.debug(
            "VAD %s needs %d Hz but capture is %d Hz; using RMS threshold",
            vad.backend_id,
            vad.sample_rate,
            sample_rate,
        )
        vad = None
    frame_size = vad.frame_samples if vad is not None else _CHUNK
    if vad is not None:
        vad.reset()

    chunks_per_second = sample_rate / frame_size
    silence_chunks = int(silence_seconds * chunks_per_second)
    startup_silence_chunks = max(1, int(startup_silence_seconds * chunks_per_second))
    max_chunks = int(max_seconds * chunks_per_second)

    frames: list[bytes] = []
    silence_count = 0
    has_speech = False

    with sd.RawInputStream(
        samplerate=sample_rate,
        channels=_CHANNELS,
        dtype="int16",
        blocksize=frame_size,
    ) as stream:
        for _ in range(max_chunks):
            raw, _ = stream.read(frame_size)
            data = bytes(raw)
            frames.append(data)

            if vad is not None:
                speech = vad.is_speech(_pcm16_to_float(data))
            else:
                speech = _rms(data) > silence_threshold

            if speech:
                has_speech = True
                silence_count = 0
            elif not has_speech and len(frames) >= startup_silence_chunks:
                break
            elif has_speech:
                silence_count += 1
                if silence_count >= silence_chunks:
                    break

    return _frames_to_wav(frames, sample_rate)


def _frames_to_wav(frames: list[bytes], sample_rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(_CHANNELS)
        wf.setsampwidth(2)  # 16-bit
        wf.setframerate(sample_rate)
        wf.writeframes(b"".join(frames))
    return buf.getvalue()


def play_audio_file(path: str | Path) -> None:
    """Decode and play an audio file using its own sample rate.

    Decode errors propagate. Encoded or corrupt file bytes must never be
    interpreted as raw PCM, unlike the raw-audio fallback in ``play_wav``.
    """
    try:
        import sounddevice as sd
        import soundfile as sf
    except ImportError:
        raise RuntimeError(
            "sounddevice and soundfile are required for audio playback. "
            "Install with: pip install 'openjarvis[speech]'"
        ) from None

    data, sample_rate = sf.read(str(path), dtype="float32")
    try:
        sd.play(data, sample_rate)
        sd.wait()
    finally:
        sd.stop()


def play_wav(audio: bytes, sample_rate: int = 24000) -> None:
    """Play raw WAV bytes through the default output device.

    If the bytes are a valid WAV file, sample rate is read from the header;
    otherwise ``sample_rate`` is used as a fallback.
    """
    try:
        import numpy as np
        import sounddevice as sd
        import soundfile as sf
    except ImportError:
        raise RuntimeError(
            "sounddevice, numpy, and soundfile are required for voice output. "
            "Install with: pip install sounddevice numpy soundfile"
        )

    buf = io.BytesIO(audio)
    try:
        data, sr = sf.read(buf, dtype="float32")
    except Exception:
        # Fall back: treat as raw PCM
        import struct

        n = len(audio) // 2
        data = (
            np.array(struct.unpack(f"{n}h", audio[: n * 2]), dtype="float32") / 32768.0
        )
        sr = sample_rate

    sd.play(data, sr)
    sd.wait()


__all__ = ["play_audio_file", "play_wav", "record_until_silence"]
