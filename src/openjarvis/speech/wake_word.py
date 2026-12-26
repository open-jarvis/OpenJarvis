"""Abstract base class and types for wake word backends."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional


@dataclass
class WakeWordDetection:
    """A wake word detection in the audio stream."""

    model: str
    score: float


class WakeWordBackend(ABC):
    """Abstract base class for streaming wake word backends.

    Implementations are stateful: 16-bit mono PCM audio at 16 kHz is fed
    continuously via :meth:`process`, which returns a detection once the
    wake word score crosses the backend's threshold.
    """

    backend_id: str = ""
    sample_rate: int = 16000

    @abstractmethod
    def process(self, pcm: bytes) -> Optional[WakeWordDetection]:
        """Feed one chunk of 16-bit mono PCM at 16 kHz.

        Returns a :class:`WakeWordDetection` when the wake word is heard,
        otherwise ``None``.
        """

    @abstractmethod
    def reset(self) -> None:
        """Forget buffered audio state, e.g. after a detection or playback."""

    @abstractmethod
    def health(self) -> bool:
        """Check whether the backend is ready (model loaded)."""


__all__ = ["WakeWordBackend", "WakeWordDetection"]
