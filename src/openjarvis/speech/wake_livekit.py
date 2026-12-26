"""LiveKit WakeWord backend — local streaming ONNX inference.

Models are trained with the ``livekit-wakeword`` CLI (Apache 2.0). Detection
runs fully locally through ONNX Runtime; no credentials or network access are
required at inference time.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import numpy as np

from openjarvis.core.registry import WakeWordRegistry
from openjarvis.speech.wake_word import WakeWordBackend, WakeWordDetection

try:
    from livekit.wakeword import WakeWordModel
except ImportError:
    WakeWordModel = None  # type: ignore[assignment, misc]

logger = logging.getLogger(__name__)


@WakeWordRegistry.register("livekit")
class LiveKitWakeWordBackend(WakeWordBackend):
    """Wake word detection with a LiveKit WakeWord streaming ONNX model."""

    backend_id = "livekit"

    def __init__(
        self,
        model_path: str = "",
        threshold: float = 0.5,
        model_name: Optional[str] = None,
    ) -> None:
        self._model_path = Path(model_path).expanduser() if model_path else None
        self._threshold = threshold
        self._model_name = model_name
        self._model: Optional[WakeWordModel] = None
        self._last_error: Optional[str] = None

    def _ensure_model(self) -> "WakeWordModel":
        """Load the ONNX model on first use."""
        if self._model is not None:
            return self._model
        if WakeWordModel is None:
            self._last_error = (
                "livekit-wakeword is not installed. Install with: uv sync --extra voice"
            )
            raise ImportError(self._last_error)
        if self._model_path is None or not self._model_path.exists():
            self._last_error = (
                f"Wake word model not found: {self._model_path}. "
                "Train one with `livekit-wakeword setup/train` and set "
                "channel.voice.wake_model_path."
            )
            raise FileNotFoundError(self._last_error)
        model = WakeWordModel(models=[])
        model.load_model(self._model_path, model_name=self._model_name)
        self._model = model
        self._last_error = None
        return model

    def process(self, pcm: bytes) -> Optional[WakeWordDetection]:
        """Feed one chunk of 16-bit mono PCM at 16 kHz."""
        model = self._ensure_model()
        audio = np.frombuffer(pcm, dtype=np.int16)
        scores = model.predict(audio)
        if not scores:
            return None
        name, score = max(scores.items(), key=lambda item: item[1])
        if score >= self._threshold:
            return WakeWordDetection(model=name, score=score)
        return None

    def reset(self) -> None:
        """Forget buffered audio so playback or the wake word itself is dropped."""
        if self._model is not None:
            self._model.reset()

    def health(self) -> bool:
        """True when the ONNX model can be loaded."""
        try:
            self._ensure_model()
        except Exception:
            return False
        return True


__all__ = ["LiveKitWakeWordBackend"]
