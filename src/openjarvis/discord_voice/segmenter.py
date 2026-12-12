"""Split one user's incoming voice into utterances.

Discord stops sending audio when the speaker goes quiet, so the end of an
utterance is detected by time (``poll``) rather than by counting silent
frames.
"""

from __future__ import annotations

import threading
from typing import Callable, List, Optional

from openjarvis.speech.voice_io import _MAX_RECORD_SECONDS, _frames_to_wav, _rms

from .audio import STT_RATE


class UtteranceSegmenter:
    def __init__(
        self,
        *,
        threshold: int = 500,
        silence_seconds: float = 0.8,
        max_seconds: float = _MAX_RECORD_SECONDS,
        min_speech_seconds: float = 0.25,
        on_speech_start: Optional[Callable[[], None]] = None,
    ) -> None:
        self.threshold = threshold
        self.silence_seconds = silence_seconds
        self.max_seconds = max_seconds
        self.min_speech_seconds = min_speech_seconds
        self._on_speech_start = on_speech_start
        self._lock = threading.Lock()
        self._reset()

    def _reset(self) -> None:
        self._active = False
        self._frames: List[bytes] = []
        self._started = 0.0
        self._last_loud = 0.0
        self._loud_seconds = 0.0
        self._announced = False

    def feed(self, pcm16k: bytes, now: float) -> Optional[bytes]:
        """Add 16 kHz mono PCM; returns WAV when an utterance hits the cap."""
        announce = False
        with self._lock:
            loud = _rms(pcm16k) > self.threshold
            if loud and not self._active:
                self._active = True
                self._started = now
                self._frames = []
            if not self._active:
                return None
            self._frames.append(pcm16k)
            if loud:
                self._last_loud = now
                self._loud_seconds += len(pcm16k) / 2 / STT_RATE
                if (
                    not self._announced
                    and self._loud_seconds >= self.min_speech_seconds
                ):
                    self._announced = announce = True
            done = now - self._started >= self.max_seconds
            result = self._finish() if done else None
        if announce and self._on_speech_start is not None:
            self._on_speech_start()
        return result

    def poll(self, now: float) -> Optional[bytes]:
        """Return the utterance once the speaker has been quiet long enough."""
        with self._lock:
            if self._active and now - self._last_loud >= self.silence_seconds:
                return self._finish()
        return None

    def _finish(self) -> Optional[bytes]:
        frames, speech = self._frames, self._loud_seconds
        self._reset()
        if speech < self.min_speech_seconds:
            return None
        return _frames_to_wav(frames, STT_RATE)
