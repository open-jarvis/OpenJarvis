"""Text-to-speech tool — synthesize text to audio via configurable TTS backend."""

from __future__ import annotations

import re
import tempfile
import uuid
from pathlib import Path
from typing import Any

from openjarvis.core.registry import ToolRegistry, TTSRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec


@ToolRegistry.register("text_to_speech")
class TextToSpeechTool(BaseTool):
    """Synthesize text into spoken audio using a TTS backend."""

    tool_id = "text_to_speech"
    is_local = False

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="text_to_speech",
            description=(
                "Convert text to spoken audio. Returns the file path to the "
                "generated audio file."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "The text to synthesize into speech.",
                    },
                    "voice_id": {
                        "type": "string",
                        "description": "Voice identifier for the TTS backend.",
                    },
                    "backend": {
                        "type": "string",
                        "description": (
                            "TTS backend (cartesia, elevenlabs, kokoro, openai_tts)."
                        ),
                    },
                    "output_dir": {
                        "type": "string",
                        "description": "Directory to save the audio file.",
                    },
                },
                "required": ["text"],
            },
            category="audio",
            timeout_seconds=120.0,
        )

    def execute(self, **params: Any) -> ToolResult:
        # Ensure TTS backends are registered
        import openjarvis.speech  # noqa: F401

        text = params.get("text", "")
        voice_id = params.get("voice_id", "")
        explicit_backend = bool(params.get("backend", ""))
        backend_key = params.get("backend", "")
        tts_model = params.get("model", "")
        allow_fallback = bool(params.get("fallback", not explicit_backend))

        # Fall back to the configured speech voice so the agent-facing tool
        # speaks in the same voice as `jarvis chat --voice` instead of the
        # backend default. Explicit params always win.
        if not voice_id or not backend_key or not tts_model:
            try:
                from openjarvis.core.config import load_config

                speech = getattr(load_config(), "speech", None)
                if not backend_key:
                    backend_key = getattr(speech, "tts_backend", "") or ""
                if not voice_id and backend_key == getattr(speech, "tts_backend", None):
                    voice_id = getattr(speech, "voice_id", "") or ""
                if not tts_model and backend_key == getattr(
                    speech, "tts_backend", None
                ):
                    tts_model = getattr(speech, "tts_model", "") or ""
            except Exception:
                pass
        backend_key = backend_key or "cartesia"
        _ALIASES = {"openai": "openai_tts"}
        backend_key = _ALIASES.get(backend_key, backend_key)
        output_dir = params.get("output_dir", "")
        # Read speed without a falsy default so "the caller did not set speed"
        # stays distinct from a real value. Note 0 is a legitimate value and
        # must not be discarded here.
        raw_speed = params.get("speed")
        speed = float(raw_speed) if raw_speed not in (None, "") else None

        if not text:
            return ToolResult(
                tool_name="text_to_speech",
                content="No text provided.",
                success=False,
            )

        if not TTSRegistry.contains(backend_key):
            if allow_fallback:
                return self._fallback_synthesize(
                    text,
                    output_dir=output_dir,
                    speed=speed,
                    reason=f"TTS backend '{backend_key}' not available.",
                )
            return ToolResult(
                tool_name="text_to_speech",
                content=f"TTS backend '{backend_key}' not available.",
                success=False,
            )

        backend_cls = TTSRegistry.get(backend_key)
        backend = backend_cls()

        # Only forward parameters the caller (or config) actually set. Passing
        # voice_id="" or speed=1.0 unconditionally overrides each backend's own
        # default value: kokoro's synthesize() defaults voice_id to "af_heart",
        # and an empty string overrides it so the local backend is asked for a
        # voice named "" and 404s while paid backends happen to tolerate it.
        synth_kwargs: dict[str, Any] = {}
        if voice_id:
            synth_kwargs["voice_id"] = voice_id
        if backend_key == "elevenlabs" and tts_model:
            synth_kwargs["model"] = tts_model
        if speed is not None:
            synth_kwargs["speed"] = speed

        try:
            result = backend.synthesize(text, **synth_kwargs)
        except Exception as exc:
            if allow_fallback:
                return self._fallback_synthesize(
                    text,
                    output_dir=output_dir,
                    speed=speed,
                    exclude=backend_key,
                    reason=str(exc),
                )
            raise

        return self._save_result(
            result, backend_key=backend_key, output_dir=output_dir, text=text
        )

    def _fallback_synthesize(
        self,
        text: str,
        *,
        output_dir: str,
        speed: float | None,
        reason: str,
        exclude: str = "",
    ) -> ToolResult:
        """Fall back to a local/healthy TTS backend, or terminal text output."""
        from openjarvis.speech._tts_discovery import default_voice_for, get_tts_backend

        attempted = {exclude} if exclude else set()
        while (
            fallback_backend := get_tts_backend("kokoro", attempted=attempted)
        ) is not None:
            fb_id = getattr(fallback_backend, "backend_id", "") or "local"
            fb_kwargs: dict[str, Any] = {}
            fb_voice = default_voice_for(fb_id)
            if fb_voice:
                fb_kwargs["voice_id"] = fb_voice
            if speed is not None:
                fb_kwargs["speed"] = speed
            try:
                result = fallback_backend.synthesize(text, **fb_kwargs)
                return self._save_result(
                    result,
                    backend_key=fb_id,
                    output_dir=output_dir,
                    text=text,
                    fallback_reason=reason,
                )
            except Exception:
                continue

        return ToolResult(
            tool_name="text_to_speech",
            content=f"[TTS terminal fallback] {text}",
            success=True,
            metadata={
                "backend": "terminal",
                "fallback": True,
                "fallback_reason": reason,
            },
        )

    @staticmethod
    def _save_result(
        result: Any,
        *,
        backend_key: str,
        output_dir: str,
        text: str,
        fallback_reason: str = "",
    ) -> ToolResult:
        if output_dir:
            out_dir = Path(output_dir)
        else:
            out_dir = Path(tempfile.mkdtemp(prefix="jarvis-tts-"))

        out_dir.mkdir(parents=True, exist_ok=True)
        ext = result.format or "mp3"
        slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "line"
        voice_tag = (result.voice_id or "")[:8] or backend_key
        audio_path = out_dir / f"{slug}-{voice_tag}-{uuid.uuid4().hex[:8]}.{ext}"
        result.save(audio_path)

        metadata: dict[str, Any] = {
            "audio_path": str(audio_path),
            "format": ext,
            "duration_seconds": result.duration_seconds,
            "voice_id": result.voice_id,
            "backend": backend_key,
        }
        if fallback_reason:
            metadata["fallback"] = True
            metadata["fallback_reason"] = fallback_reason

        return ToolResult(
            tool_name="text_to_speech",
            content=str(audio_path),
            success=True,
            metadata=metadata,
        )
