"""Piper TTS backend — fast local neural voices for many languages.

Piper (https://github.com/OHF-Voice/piper1-gpl) runs small ONNX voices on the
CPU in real time, which suits machines without a discrete GPU. Its catalog has
several voices per language (French alone has tom, gilles, upmc, mls and
siwis), so it complements Kokoro where Kokoro ships a single voice.

``voice_id`` is a catalog name such as ``fr_FR-tom-medium``, or a path to a
``.onnx`` model with its ``.onnx.json`` config next to it. Catalog voices are
downloaded once into ``<data dir>/voices/piper``.
"""

from __future__ import annotations

import io
import logging
import threading
import wave
from pathlib import Path
from typing import Any, Dict, List

from openjarvis.core.registry import TTSRegistry
from openjarvis.speech.tts import TTSBackend, TTSResult

logger = logging.getLogger(__name__)

_DEFAULT_VOICE_ID = "en_US-lessac-medium"


def _import_piper() -> Any:
    import piper

    return piper


def _default_voices_dir() -> Path:
    from openjarvis.core.paths import get_data_dir

    return get_data_dir() / "voices" / "piper"


@TTSRegistry.register("piper")
class PiperTTSBackend(TTSBackend):
    """Piper TTS — local ONNX voices, downloaded on first use."""

    backend_id = "piper"

    def __init__(self, *, voices_dir: str | Path = "", use_cuda: bool = False) -> None:
        self._voices_dir = Path(voices_dir) if voices_dir else _default_voices_dir()
        self._use_cuda = use_cuda
        self._voices: Dict[str, Any] = {}
        self._lock = threading.RLock()

    def _model_path(self, voice_id: str) -> Path:
        """Return the local ``.onnx`` for *voice_id*, downloading it if needed."""
        if voice_id.endswith(".onnx"):
            path = Path(voice_id).expanduser()
            if not path.is_file():
                raise RuntimeError(f"Piper model not found: {path}")
            return path

        path = self._voices_dir / f"{voice_id}.onnx"
        config = path.with_name(path.name + ".json")
        if path.is_file() and config.is_file():
            return path

        try:
            from piper.download_voices import download_voice
        except ImportError as exc:
            raise RuntimeError(
                "piper-tts is not installed. Install with: "
                "pip install 'openjarvis[voice-piper]'"
            ) from exc
        self._voices_dir.mkdir(parents=True, exist_ok=True)
        logger.info("Downloading Piper voice %s to %s", voice_id, self._voices_dir)
        try:
            download_voice(voice_id, self._voices_dir)
        except ValueError as exc:
            raise RuntimeError(f"Unknown Piper voice {voice_id!r}: {exc}") from exc
        return path

    def _load_voice(self, voice_id: str) -> Any:
        with self._lock:
            voice = self._voices.get(voice_id)
            if voice is None:
                try:
                    PiperVoice = _import_piper().PiperVoice
                except ImportError as exc:
                    raise RuntimeError(
                        "piper-tts is not installed. Install with: "
                        "pip install 'openjarvis[voice-piper]'"
                    ) from exc
                voice = PiperVoice.load(
                    self._model_path(voice_id), use_cuda=self._use_cuda
                )
                self._voices[voice_id] = voice
            return voice

    def synthesize(
        self,
        text: str,
        *,
        voice_id: str = _DEFAULT_VOICE_ID,
        speed: float = 1.0,
        output_format: str = "wav",
    ) -> TTSResult:
        voice_id = voice_id or _DEFAULT_VOICE_ID
        if output_format != "wav":
            raise ValueError("Piper produces WAV audio only")
        if speed <= 0:
            raise ValueError("speed must be positive")

        from piper import SynthesisConfig

        voice = self._load_voice(voice_id)
        buf = io.BytesIO()
        with self._lock:
            with wave.open(buf, "wb") as wav_file:
                voice.synthesize_wav(
                    text,
                    wav_file,
                    syn_config=SynthesisConfig(length_scale=1.0 / speed),
                )
        audio = buf.getvalue()

        sample_rate = 22050
        duration = 0.0
        try:
            with wave.open(io.BytesIO(audio), "rb") as wav_in:
                sample_rate = wav_in.getframerate()
                duration = wav_in.getnframes() / float(sample_rate or 1)
        except (wave.Error, EOFError):
            pass

        return TTSResult(
            audio=audio,
            format="wav",
            voice_id=voice_id,
            sample_rate=sample_rate,
            duration_seconds=duration,
            metadata={"backend": "piper"},
        )

    def available_voices(self) -> List[str]:
        # A curated subset of the Piper catalog; any catalog name works.
        return [
            "fr_FR-tom-medium",
            "fr_FR-gilles-low",
            "fr_FR-upmc-medium",
            "fr_FR-mls-medium",
            "fr_FR-siwis-medium",
            "en_US-lessac-medium",
            "en_US-ryan-high",
            "en_GB-alan-medium",
        ]

    def health(self) -> bool:
        try:
            _import_piper()
        except ImportError:
            return False
        return True


__all__ = ["PiperTTSBackend"]
