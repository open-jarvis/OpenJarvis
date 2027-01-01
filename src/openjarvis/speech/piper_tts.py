"""Piper text-to-speech backend — fully offline, ONNX-based synthesis.

Piper runs a small VITS model exported to ONNX (via ``onnxruntime``, already a
dependency of the VAD/wake-word stack) and needs no GPU: a short sentence is
synthesized faster than real time on a single CPU thread. It is offered as a
local fallback for when the configured cloud backend (ElevenLabs) is
unreachable, and disables itself automatically if its package or voice model is
missing.

Voice models are a ``.onnx`` file plus a matching ``.onnx.json``, downloaded
from https://huggingface.co/rhasspy/piper-voices. By default they live in
``~/.openjarvis/piper/``; point ``OPENJARVIS_PIPER_DIR`` at another directory or
``PIPER_MODEL`` straight at a ``.onnx`` file. ``PIPER_VOICE`` (or the
``speech.voice_id`` config value when this backend is selected) chooses which
voice in the directory to load.

Note: the ``piper-tts`` engine package is licensed GPL-3.0-or-later. It is an
optional dependency, imported lazily: importing the module does not require it.
"""

from __future__ import annotations

import io
import logging
import os
import threading
import wave
from pathlib import Path
from typing import Any, List, Optional

from openjarvis.core.paths import get_config_dir
from openjarvis.core.registry import TTSRegistry
from openjarvis.speech.tts import TTSBackend, TTSResult

logger = logging.getLogger(__name__)

_DEFAULT_VOICE = "it_IT-riccardo-x_low"


def _models_dir() -> Path:
    """Directory holding the Piper ``.onnx`` voices."""
    override = os.environ.get("OPENJARVIS_PIPER_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return get_config_dir() / "piper"


def _default_voice() -> str:
    return (os.environ.get("PIPER_VOICE", "") or _DEFAULT_VOICE).strip()


@TTSRegistry.register("piper")
class PiperTTSBackend(TTSBackend):
    """Piper TTS — local offline synthesis, one voice per ``.onnx`` model."""

    backend_id = "piper"

    def __init__(self, *, model_path: str = "", voice: str = "") -> None:
        self._model_path = (model_path or "").strip()
        self._voice = (voice or "").strip() or _default_voice()
        # One loaded PiperVoice per model file, shared across calls.
        self._voices: dict[str, Any] = {}
        # KPipeline/PiperVoice are not documented as thread-safe, and the server
        # synthesizes from a worker thread; serialize load and inference.
        self._lock = threading.RLock()

    @staticmethod
    def _import_piper() -> Any:
        """Import Piper, tolerating the pre-2.0 ``piper`` module name."""
        try:
            import piper_tts  # type: ignore

            return piper_tts
        except ImportError:
            import piper  # type: ignore

            return piper

    def _candidate_paths(self, voice_id: str) -> List[Path]:
        candidates: List[Path] = []
        explicit = self._model_path or os.environ.get("PIPER_MODEL", "").strip()
        if explicit:
            candidates.append(Path(explicit).expanduser())
        directory = _models_dir()
        for name in (voice_id, self._voice):
            name = (name or "").strip()
            if not name:
                continue
            stem = name[:-5] if name.endswith(".onnx") else name
            candidates.append(directory / f"{stem}.onnx")
        return candidates

    def _resolve_model(self, voice_id: str) -> Optional[Path]:
        for path in self._candidate_paths(voice_id):
            if path.is_file():
                return path
        # Last resort: the single model present in the directory, if there is
        # exactly one, so a lone download is picked up without configuration.
        directory = _models_dir()
        if directory.is_dir():
            models = sorted(directory.glob("*.onnx"))
            if len(models) == 1:
                return models[0]
        return None

    def _load(self, model_path: Path) -> Any:
        key = str(model_path)
        with self._lock:
            voice = self._voices.get(key)
            if voice is None:
                voice = self._import_piper().PiperVoice.load(key)
                self._voices[key] = voice
            return voice

    def synthesize(
        self,
        text: str,
        *,
        voice_id: str = "",
        speed: float = 1.0,
        output_format: str = "wav",
    ) -> TTSResult:
        model_path = self._resolve_model(voice_id)
        if model_path is None:
            raise RuntimeError(
                "No Piper voice model found. Download a .onnx voice into "
                f"{_models_dir()} (see https://huggingface.co/rhasspy/piper-voices) "
                "or set PIPER_MODEL."
            )

        piper = self._import_piper()
        voice = self._load(model_path)

        syn_config = None
        if speed and speed != 1.0:
            # Piper's length_scale is the inverse of speaking rate.
            try:
                syn_config = piper.SynthesisConfig(length_scale=1.0 / float(speed))
            except Exception:
                syn_config = None

        buf = io.BytesIO()
        with self._lock:
            with wave.open(buf, "wb") as wav_file:
                voice.synthesize_wav(text, wav_file, syn_config=syn_config)

        # Piper emits WAV only; the caller (voice API) requests WAV.
        return TTSResult(
            audio=buf.getvalue(),
            format="wav",
            voice_id=model_path.stem,
            sample_rate=int(getattr(voice.config, "sample_rate", 22050) or 22050),
            metadata={"backend": "piper", "model": model_path.name},
        )

    def available_voices(self) -> List[str]:
        directory = _models_dir()
        if not directory.is_dir():
            return []
        return sorted(path.stem for path in directory.glob("*.onnx"))

    def health(self) -> bool:
        """Cheap readiness probe: package importable and a voice present."""
        try:
            self._import_piper()
        except ImportError:
            return False
        return self._resolve_model("") is not None

    def close(self) -> None:
        with self._lock:
            self._voices.clear()


__all__ = ["PiperTTSBackend"]
