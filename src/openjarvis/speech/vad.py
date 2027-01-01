"""Voice Activity Detection (VAD) backends for microphone capture.

Two interchangeable detectors sit behind :class:`VADBackend`:

* :class:`EnergyVAD` -- the original RMS-threshold detector. It is the default
  and always available, so microphone capture behaves exactly as before.
* :class:`SileroVAD` -- the Silero VAD ONNX model (the same network
  ``faster-whisper`` ships), which is markedly more robust in noise.

``create_vad`` resolves the requested backend from the ``[speech]`` config
section or ``OPENJARVIS_VAD_BACKEND`` and degrades to :class:`EnergyVAD` when
the neural model or its runtime is missing, so voice input never breaks.

Nothing here downloads a model: the ONNX file must already be on disk. It is
looked up (in order) at an explicit path, ``OPENJARVIS_VAD_MODEL``,
``<config_dir>/models/silero_vad.onnx``, or the copy bundled with
``openwakeword``.
"""

from __future__ import annotations

import importlib.util
import logging
import os
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    import numpy as np

    from openjarvis.core.config import JarvisConfig

logger = logging.getLogger(__name__)

# Silero expects 512-sample windows at 16 kHz; it emits a speech probability.
_SILERO_FRAME_SAMPLES = 512
_SILERO_SAMPLE_RATE = 16000
_DEFAULT_SILERO_THRESHOLD = 0.5
# Silero keeps its LSTM state in two [2, 1, 64] tensors between frames.
_SILERO_STATE_SHAPE = (2, 1, 64)

# RMS threshold on the 16-bit PCM scale, matching voice_io's historic default,
# and its historic 1024-sample frame so the default path is unchanged.
_DEFAULT_ENERGY_THRESHOLD = 500.0
_DEFAULT_ENERGY_FRAME_SAMPLES = 1024

_VAD_BACKENDS = ("energy", "silero", "auto")


class VADBackend(ABC):
    """Streaming speaker-activity detector over fixed-size mono frames."""

    backend_id: str = ""

    @property
    @abstractmethod
    def frame_samples(self) -> int:
        """Number of samples the caller must feed to :meth:`is_speech`."""

    @property
    def sample_rate(self) -> Optional[int]:
        """Required sample rate, or ``None`` when the detector is rate-agnostic."""
        return None

    @abstractmethod
    def reset(self) -> None:
        """Drop any state carried between frames."""

    @abstractmethod
    def is_speech(self, samples: "np.ndarray") -> bool:
        """Return True when *samples* (float32 mono in [-1, 1]) is speech."""


class EnergyVAD(VADBackend):
    """RMS-threshold detector -- the original ``voice_io`` behaviour."""

    backend_id = "energy"

    def __init__(
        self,
        *,
        threshold: float = _DEFAULT_ENERGY_THRESHOLD,
        frame_samples: int = _DEFAULT_ENERGY_FRAME_SAMPLES,
    ) -> None:
        self._threshold = float(threshold)
        self._frame_samples = int(frame_samples)

    @property
    def frame_samples(self) -> int:
        return self._frame_samples

    def reset(self) -> None:
        return None

    def is_speech(self, samples: "np.ndarray") -> bool:
        import numpy as np

        if samples.size == 0:
            return False
        rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float32)))) * 32768.0
        return rms > self._threshold


class SileroVAD(VADBackend):
    """Silero VAD (ONNX) run on CPU via onnxruntime."""

    backend_id = "silero"

    def __init__(
        self,
        *,
        model_path: str,
        threshold: float = _DEFAULT_SILERO_THRESHOLD,
        frame_samples: int = _SILERO_FRAME_SAMPLES,
        sample_rate: int = _SILERO_SAMPLE_RATE,
    ) -> None:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        # Match the repo-wide single-threaded OpenMP policy on Intel Macs.
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        opts.log_severity_level = 3
        self._session = ort.InferenceSession(
            model_path, sess_options=opts, providers=["CPUExecutionProvider"]
        )
        if frame_samples != _SILERO_FRAME_SAMPLES:
            raise ValueError(
                f"Silero VAD requires {_SILERO_FRAME_SAMPLES}-sample frames, "
                f"got {frame_samples}"
            )
        self._threshold = float(threshold)
        self._frame_samples = int(frame_samples)
        self._sample_rate = int(sample_rate)
        self.reset()

    @property
    def frame_samples(self) -> int:
        return self._frame_samples

    @property
    def sample_rate(self) -> Optional[int]:
        return self._sample_rate

    def reset(self) -> None:
        import numpy as np

        self._h = np.zeros(_SILERO_STATE_SHAPE, dtype=np.float32)
        self._c = np.zeros(_SILERO_STATE_SHAPE, dtype=np.float32)

    def is_speech(self, samples: "np.ndarray") -> bool:
        import numpy as np

        if samples.size == 0:
            return False
        x = np.asarray(samples, dtype=np.float32).reshape(1, -1)
        sr = np.array(self._sample_rate, dtype=np.int64)
        out, self._h, self._c = self._session.run(
            None, {"input": x, "sr": sr, "h": self._h, "c": self._c}
        )
        return float(out[0][0]) >= self._threshold


def _openwakeword_model() -> Optional[str]:
    """Path to the Silero model bundled with openwakeword, if installed."""
    try:
        spec = importlib.util.find_spec("openwakeword")
    except Exception:
        return None
    if spec is None or not spec.origin:
        return None
    candidate = os.path.join(
        os.path.dirname(spec.origin), "resources", "models", "silero_vad.onnx"
    )
    return candidate if os.path.isfile(candidate) else None


def _resolve_model_path(explicit: Optional[str]) -> Optional[str]:
    """First existing Silero ONNX file, or ``None``. Never downloads."""
    if explicit:
        return explicit if os.path.isfile(explicit) else None

    env_path = os.environ.get("OPENJARVIS_VAD_MODEL", "").strip()
    if env_path:
        return env_path if os.path.isfile(env_path) else None

    candidates: list[str] = []
    try:
        from openjarvis.core.config import get_config_dir

        candidates.append(str(get_config_dir() / "models" / "silero_vad.onnx"))
    except Exception:
        pass
    bundled = _openwakeword_model()
    if bundled:
        candidates.append(bundled)

    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def _resolve_config(config: "JarvisConfig | None") -> "JarvisConfig | None":
    if config is not None:
        return config
    try:
        from openjarvis.core.config import load_config

        return load_config()
    except Exception:
        logger.debug("could not load config for VAD selection", exc_info=True)
        return None


def create_vad(
    *,
    backend: Optional[str] = None,
    config: "JarvisConfig | None" = None,
    model_path: Optional[str] = None,
    threshold: Optional[float] = None,
    energy_threshold: Optional[float] = None,
) -> VADBackend:
    """Build the configured VAD, falling back to the energy detector.

    Selection order: explicit *backend* argument, ``OPENJARVIS_VAD_BACKEND``,
    ``speech.vad_backend`` from config, then ``"energy"``. A requested Silero
    backend that cannot be loaded (missing model or onnxruntime) logs a warning
    and returns :class:`EnergyVAD` instead of failing.
    """
    config = _resolve_config(config)
    speech = getattr(config, "speech", None) if config is not None else None

    name = (
        backend
        or os.environ.get("OPENJARVIS_VAD_BACKEND", "")
        or getattr(speech, "vad_backend", "")
        or "energy"
    ).strip().lower()
    if name not in _VAD_BACKENDS:
        logger.warning("Unknown VAD backend %r; using energy VAD", name)
        name = "energy"

    if name in ("silero", "auto"):
        if model_path is None:
            model_path = getattr(speech, "vad_model_path", "") or None
        if threshold is None:
            threshold = getattr(speech, "vad_threshold", None) or _DEFAULT_SILERO_THRESHOLD
        path = _resolve_model_path(model_path)
        if path is not None:
            try:
                return SileroVAD(model_path=path, threshold=float(threshold))
            except Exception:
                logger.warning(
                    "Silero VAD failed to load from %s; using energy VAD",
                    path,
                    exc_info=True,
                )
        else:
            logger.warning(
                "Silero VAD requested but no silero_vad.onnx found "
                "(set OPENJARVIS_VAD_MODEL or speech.vad_model_path); using energy VAD"
            )

    return EnergyVAD(
        threshold=energy_threshold if energy_threshold is not None else _DEFAULT_ENERGY_THRESHOLD,
        frame_samples=_DEFAULT_ENERGY_FRAME_SAMPLES,
    )


__all__ = [
    "EnergyVAD",
    "SileroVAD",
    "VADBackend",
    "create_vad",
]
