"""Auto-discover available text-to-speech backends.

Mirrors ``speech/_discovery.py``, which does the same for speech-to-text. The
selection rules used to live in ``cli/_voice_chat.py``; they moved here so the
API server can reuse them instead of importing from the CLI package.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Optional

from openjarvis.speech.elevenlabs_tts import _DEFAULT_VOICE_ID as _ELEVENLABS_VOICE_ID

if TYPE_CHECKING:
    from openjarvis.core.config import JarvisConfig

logger = logging.getLogger(__name__)

# Priority order: local first, then cloud.
TTS_BACKEND_ORDER = ("kokoro", "openai_tts", "cartesia", "elevenlabs")

# Voice IDs are backend-specific and NOT portable. ``speech.voice_id`` applies
# only to ``speech.tts_backend``; if synthesis falls back to another backend we
# use that backend's own default rather than passing an unrecognized ID through.
BACKEND_DEFAULT_VOICE = {
    "kokoro": "bm_george",  # British male
    "openai_tts": "onyx",  # deepest OpenAI preset
    "cartesia": "",  # no safe static default; let Cartesia choose
    "elevenlabs": _ELEVENLABS_VOICE_ID,
}


def default_voice_for(backend_id: str) -> str:
    """Return the fallback voice ID for *backend_id*, or an empty string."""
    return BACKEND_DEFAULT_VOICE.get(backend_id, "")


def get_tts_backend(
    preferred: str = "",
    *,
    attempted: Optional[set[str]] = None,
) -> Optional[Any]:
    """Return the first healthy TTS backend, preferring *preferred*.

    ``attempted`` lets a caller carry state across calls so a backend that
    already failed is not retried; it is mutated in place.
    """
    # Import triggers built-in backend registration only when voice output is
    # actually requested.
    import openjarvis.speech  # noqa: F401
    from openjarvis.core.registry import TTSRegistry

    seen = attempted if attempted is not None else set()

    for key in dict.fromkeys((preferred, *TTS_BACKEND_ORDER)):
        if not key or key in seen:
            continue
        seen.add(key)
        if not TTSRegistry.contains(key):
            continue
        try:
            candidate = TTSRegistry.get(key)()
            if candidate.health():
                return candidate
        except Exception:
            logger.debug("TTS backend %s unavailable", key, exc_info=True)
            continue
    return None


def voice_preferences(config: "JarvisConfig") -> tuple[str, str, float]:
    """Resolve ``(tts_backend, voice_id, speed)`` from *config*."""
    speech = getattr(config, "speech", None)
    return (
        getattr(speech, "tts_backend", "kokoro") or "kokoro",
        getattr(speech, "voice_id", "") or "",
        float(getattr(speech, "voice_speed", 1.0)),
    )


def tts_model_for(config: "JarvisConfig") -> str:
    """Resolve optional ``speech.tts_model`` override from *config*."""
    speech = getattr(config, "speech", None)
    return (getattr(speech, "tts_model", "") or "").strip()


def synthesize_with_fallback(
    text: str,
    *,
    config: Optional["JarvisConfig"] = None,
    output_format: str = "mp3",
    speed: Optional[float] = None,
    allow_terminal_print: bool = True,
) -> tuple[Optional[Any], str, Optional[str]]:
    """Synthesize *text* via the configured TTS backend with graceful fallback.

    Tries the configured backend (e.g. ``elevenlabs`` using ``speech.voice_id``
    and ``speech.tts_model``), falls back to any other healthy TTS backend
    (such as local ``kokoro``), and finally falls back to a clean terminal
    message if no backend is available or quota/auth fails.

    Returns ``(tts_result_or_none, active_backend_name, fallback_reason)``.
    """
    from openjarvis.core.config import load_config

    cfg = config if config is not None else load_config()
    preferred, voice_id, cfg_speed = voice_preferences(cfg)
    tts_model = tts_model_for(cfg)
    effective_speed = cfg_speed if speed is None else speed

    attempted: set[str] = set()
    last_error: Optional[str] = None

    while (backend := get_tts_backend(preferred, attempted=attempted)) is not None:
        active = getattr(backend, "backend_id", "") or ""
        synth_kwargs: dict[str, Any] = {
            "output_format": output_format,
            "speed": effective_speed,
        }
        if active == preferred:
            if voice_id:
                synth_kwargs["voice_id"] = voice_id
            if active == "elevenlabs" and tts_model:
                synth_kwargs["model"] = tts_model
        else:
            fallback_voice = default_voice_for(active)
            if fallback_voice:
                synth_kwargs["voice_id"] = fallback_voice

        try:
            result = backend.synthesize(text, **synth_kwargs)
            return result, active, last_error
        except Exception as exc:
            last_error = str(exc)
            logger.warning("TTS backend %r failed (%s); trying fallback", active, exc)
            continue

    reason = (
        last_error
        or f"TTS backend {preferred!r} unavailable (missing API key or backend)"
    )
    if allow_terminal_print:
        print(f"[Jarvis Voice Fallback] {text}")
    return None, "terminal", reason


__all__ = [
    "BACKEND_DEFAULT_VOICE",
    "TTS_BACKEND_ORDER",
    "default_voice_for",
    "get_tts_backend",
    "synthesize_with_fallback",
    "tts_model_for",
    "voice_preferences",
]
