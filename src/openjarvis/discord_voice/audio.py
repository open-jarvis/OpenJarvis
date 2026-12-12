"""Convert between Discord voice PCM and the speech backends' formats.

Discord sends and expects 48 kHz, 16-bit, stereo PCM in 20 ms frames.
Speech-to-text wants 16 kHz mono; TTS returns WAV at its own rate.
"""

from __future__ import annotations

DISCORD_RATE = 48_000
STT_RATE = 16_000
FRAME_BYTES = 3_840  # 20 ms of 48 kHz stereo s16


def discord_to_stt(pcm: bytes) -> bytes:
    """48 kHz stereo s16 → 16 kHz mono s16 (raw PCM)."""
    import numpy as np

    samples = np.frombuffer(pcm[: len(pcm) // 4 * 4], dtype="<i2")
    mono = samples.reshape(-1, 2).astype(np.int32).mean(axis=1)
    usable = len(mono) // 3 * 3
    # Averaging each group of three is a crude low-pass before decimating;
    # plenty for speech recognition.
    down = mono[:usable].reshape(-1, 3).mean(axis=1)
    return np.clip(down, -32768, 32767).astype("<i2").tobytes()


def tts_to_discord(wav: bytes, fallback_rate: int = 24_000) -> bytes:
    """Decode TTS output and return 48 kHz stereo s16, padded to whole frames."""
    import numpy as np

    from openjarvis.speech.voice_io import _decode_wav

    data, rate = _decode_wav(wav, fallback_rate)
    data = np.asarray(data, dtype="float32")
    if data.ndim > 1:
        data = data.mean(axis=1)
    if rate != DISCORD_RATE and len(data):
        positions = np.arange(int(len(data) * DISCORD_RATE / rate)) * (
            rate / DISCORD_RATE
        )
        data = np.interp(positions, np.arange(len(data)), data)
    s16 = np.clip(data * 32767.0, -32768, 32767).astype("<i2")
    pcm = np.repeat(s16, 2).tobytes()
    remainder = len(pcm) % FRAME_BYTES
    if remainder:
        pcm += b"\x00" * (FRAME_BYTES - remainder)
    return pcm
