"""Wake-word detection backends for the always-on voice service.

``openWakeWord`` runs a small ONNX model over 16 kHz audio frames and returns a
per-model score; a score at or above a threshold means the wake phrase
(``hey jarvis``) was spoken. Detecting the phrase straight from the audio is far
cheaper than transcribing every utterance with an STT model just to spot the
wake word, and it does not depend on how an ASR happens to spell the phrase.

``create_wake_word`` returns a backend, or ``None`` when audio wake-word
detection is disabled (``wake_backend = "none"``, the default) or unavailable;
callers then keep their previous STT-based strategy, so behaviour is unchanged
unless the feature is explicitly enabled.

Nothing here downloads a model: the ONNX files must already be on disk, which
they are once the ``openwakeword`` package is installed (it bundles
``hey_jarvis_v0.1.onnx``).
"""

from __future__ import annotations

import logging
import os
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    import numpy as np

    from openjarvis.core.config import JarvisConfig

logger = logging.getLogger(__name__)

_SAMPLE_RATE = 16000
# openWakeWord models are trained on 80 ms windows (1280 samples @ 16 kHz).
_FRAME_SAMPLES = 1280
_DEFAULT_MODEL = "hey_jarvis"
_DEFAULT_THRESHOLD = 0.5

# "none" keeps the historic behaviour (the caller spots the wake word via STT).
_WAKE_BACKENDS = ("openwakeword", "none")


class WakeWordBackend(ABC):
    """Streaming wake-phrase detector over 16 kHz mono audio."""

    backend_id: str = ""
    threshold: float = _DEFAULT_THRESHOLD

    @property
    def sample_rate(self) -> int:
        """Required input sample rate."""
        return _SAMPLE_RATE

    @property
    def frame_samples(self) -> int:
        """Preferred number of samples per :meth:`score` call."""
        return _FRAME_SAMPLES

    @abstractmethod
    def reset(self) -> None:
        """Drop any state carried between frames."""

    @abstractmethod
    def score(self, samples: "np.ndarray") -> float:
        """Return the highest wake score in ``[0, 1]`` for *samples*.

        *samples* is mono audio, either ``int16`` or ``float32`` in ``[-1, 1]``.
        """

    def detected(self, samples: "np.ndarray") -> bool:
        """True when the wake score reached this backend's :attr:`threshold`."""
        return self.score(samples) >= self.threshold


class OpenWakeWordBackend(WakeWordBackend):
    """openWakeWord ONNX model, run on CPU via onnxruntime."""

    backend_id = "openwakeword"

    def __init__(
        self,
        *,
        model: str = _DEFAULT_MODEL,
        threshold: float = _DEFAULT_THRESHOLD,
        inference_framework: str = "onnx",
    ) -> None:
        import numpy as np
        from openwakeword.model import Model

        self._model = Model(
            wakeword_models=[model], inference_framework=inference_framework
        )
        if not self._model.models:
            raise RuntimeError(f"openWakeWord loaded no model for {model!r}")
        self.threshold = float(threshold)
        self._buffer = np.zeros(0, dtype=np.int16)

    def reset(self) -> None:
        import numpy as np

        self._model.reset()
        self._buffer = np.zeros(0, dtype=np.int16)

    def score(self, samples: "np.ndarray") -> float:
        import numpy as np

        pcm = _to_int16(samples)
        if pcm.size:
            self._buffer = np.concatenate([self._buffer, pcm])

        best = 0.0
        while self._buffer.size >= _FRAME_SAMPLES:
            frame = self._buffer[:_FRAME_SAMPLES]
            self._buffer = self._buffer[_FRAME_SAMPLES:]
            scores = self._model.predict(frame)
            if scores:
                best = max(best, max(float(v) for v in scores.values()))
        return best


def _to_int16(samples: "np.ndarray") -> "np.ndarray":
    """Coerce mono audio to int16, accepting float samples in ``[-1, 1]``."""
    import numpy as np

    arr = np.asarray(samples)
    if arr.dtype == np.int16:
        return arr
    if np.issubdtype(arr.dtype, np.floating):
        return (np.clip(arr, -1.0, 1.0) * 32767.0).astype(np.int16)
    return arr.astype(np.int16)


def _resolve_config(config: "JarvisConfig | None") -> "JarvisConfig | None":
    if config is not None:
        return config
    try:
        from openjarvis.core.config import load_config

        return load_config()
    except Exception:
        logger.debug("could not load config for wake-word selection", exc_info=True)
        return None


def create_wake_word(
    *,
    backend: Optional[str] = None,
    config: "JarvisConfig | None" = None,
    model: Optional[str] = None,
    threshold: Optional[float] = None,
) -> Optional[WakeWordBackend]:
    """Build the configured wake-word backend, or ``None`` to disable it.

    Selection order: explicit *backend* argument, ``OPENJARVIS_WAKE_BACKEND``,
    ``speech.wake_backend`` from config, then ``"none"``. ``"none"`` (or an
    unknown backend, or a model that fails to load) returns ``None`` rather than
    raising, so callers fall back to their previous wake strategy.
    """
    config = _resolve_config(config)
    speech = getattr(config, "speech", None) if config is not None else None

    name = (
        backend
        or os.environ.get("OPENJARVIS_WAKE_BACKEND", "")
        or getattr(speech, "wake_backend", "")
        or "none"
    ).strip().lower()
    if not name or name in ("none", "off", "disabled"):
        return None
    if name not in _WAKE_BACKENDS:
        logger.warning("Unknown wake-word backend %r; disabling wake word", name)
        return None

    if model is None:
        model = getattr(speech, "wake_model", "") or _DEFAULT_MODEL
    if threshold is None:
        threshold = getattr(speech, "wake_threshold", None) or _DEFAULT_THRESHOLD

    try:
        return OpenWakeWordBackend(model=str(model), threshold=float(threshold))
    except Exception:
        logger.warning(
            "openWakeWord failed to load (model=%r); wake word by audio disabled",
            model,
            exc_info=True,
        )
        return None


__all__ = [
    "OpenWakeWordBackend",
    "WakeWordBackend",
    "create_wake_word",
]
