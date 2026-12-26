"""Continuous timestamped microphone capture for always-on listening.

Unlike :func:`openjarvis.speech.voice_io.record_until_silence`, which opens
and closes the input stream around a single utterance, :class:`MicCapture`
keeps the microphone open permanently and timestamped frames in a queue.
That is what wake word detection needs: no audio is ever missed while the
consumer is busy, and frames captured while the assistant itself was
speaking can be discarded by timestamp instead of triggering a new turn.
"""

from __future__ import annotations

import io
import logging
import queue
import struct
import time
import wave
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)

FRAME_SAMPLES = 1280  # 80 ms at 16 kHz — the step of streaming wake word models
_SAMPLE_WIDTH = 2  # 16-bit PCM


def pcm_rms(pcm: bytes) -> float:
    """Compute the RMS amplitude of 16-bit mono PCM bytes."""
    n = len(pcm) // _SAMPLE_WIDTH
    if n == 0:
        return 0.0
    shorts = struct.unpack(f"{n}h", pcm[: n * _SAMPLE_WIDTH])
    return (sum(s * s for s in shorts) / n) ** 0.5


def frames_to_wav(frames: List[bytes], sample_rate: int = 16000) -> bytes:
    """Encode raw 16-bit mono PCM frames as WAV bytes."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(_SAMPLE_WIDTH)
        wf.setframerate(sample_rate)
        wf.writeframes(b"".join(frames))
    return buf.getvalue()


class MicCapture:
    """Continuous microphone capture using a sounddevice callback stream.

    Produces ``(pcm_bytes, captured_at)`` tuples through :meth:`read`, where
    ``captured_at`` is a wall-clock timestamp. The queue is bounded: if the
    consumer stalls, the oldest frames are dropped rather than growing
    memory or latency without limit.
    """

    def __init__(
        self,
        *,
        sample_rate: int = 16000,
        blocksize: int = FRAME_SAMPLES,
        device: Optional[str] = None,
        max_frames: int = 250,  # ~20 s at 80 ms per frame
    ) -> None:
        self._sample_rate = sample_rate
        self._blocksize = blocksize
        self._device = device
        self._queue: "queue.Queue[Tuple[bytes, float]]" = queue.Queue(
            maxsize=max_frames
        )
        self._stream = None

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    @property
    def blocksize(self) -> int:
        return self._blocksize

    def start(self) -> None:
        """Open the input stream and start capturing."""
        try:
            import sounddevice as sd
        except ImportError:
            raise RuntimeError(
                "sounddevice is required for voice input. "
                "Install with: pip install 'openjarvis[speech]'"
            ) from None
        if self._stream is not None:
            return

        def _callback(indata, frames, time_info, status) -> None:  # noqa: ANN001
            if status:
                logger.debug("Mic capture status: %s", status)
            item = (bytes(indata), time.time())
            try:
                self._queue.put_nowait(item)
            except queue.Full:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._queue.put_nowait(item)
                except queue.Full:
                    pass

        self._stream = sd.InputStream(
            samplerate=self._sample_rate,
            channels=1,
            dtype="int16",
            blocksize=self._blocksize,
            device=self._device or None,
            callback=_callback,
        )
        self._stream.start()

    def read(self, timeout: float = 0.5) -> Tuple[bytes, float]:
        """Return the next ``(pcm_bytes, captured_at)`` frame.

        Raises :class:`queue.Empty` if no frame arrives within ``timeout``.
        """
        return self._queue.get(timeout=timeout)

    def discard_before(self, timestamp: float) -> int:
        """Drop queued frames captured before ``timestamp``. Returns the count."""
        dropped = 0
        kept: List[Tuple[bytes, float]] = []
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item[1] < timestamp:
                dropped += 1
            else:
                kept.append(item)
        for item in kept:
            try:
                self._queue.put_nowait(item)
            except queue.Full:
                break
        return dropped

    def flush(self) -> int:
        """Drop every queued frame. Returns the count dropped."""
        dropped = 0
        while True:
            try:
                self._queue.get_nowait()
                dropped += 1
            except queue.Empty:
                return dropped

    def stop(self) -> None:
        """Stop capturing and close the input stream."""
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                logger.debug("Error closing mic stream", exc_info=True)
        self.flush()

    def __enter__(self) -> "MicCapture":
        self.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self.stop()


__all__ = ["FRAME_SAMPLES", "MicCapture", "frames_to_wav", "pcm_rms"]
