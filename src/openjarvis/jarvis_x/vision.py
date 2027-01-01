"""Local-only visual analysis for JARVIS X screenshots."""
from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass

from openjarvis.core.types import Message, Role
from openjarvis.jarvis_x.engine_bridge import EngineBridge
from openjarvis.jarvis_x.routing import TaskKind


_MAX_IMAGE_BYTES = 10 * 1024 * 1024
_MAX_PROMPT_CHARS = 4000


class VisionUnavailable(RuntimeError):
    """Raised when no healthy local inference engine is available."""


@dataclass(frozen=True, slots=True)
class VisionObservation:
    """A model's description of an image, including its local engine identity."""

    description: str
    engine_key: str
    model: str


class LocalVisionAnalyzer:
    """Analyse a screenshot using a local engine only.

    The analyzer deliberately asks the bridge to route while offline. This
    prevents screenshot bytes from being sent to a cloud engine, even when a
    cloud engine is configured and the computer is online.
    """

    def __init__(self, bridge: EngineBridge, *, model: str) -> None:
        if not isinstance(model, str) or not model.strip():
            raise ValueError("model must be a non-empty string.")
        self._bridge = bridge
        self._model = model.strip()

    def analyze(
        self,
        image: bytes | str,
        *,
        prompt: str = (
            "Describe the visible computer interface. Identify the application, "
            "readable headings and controls, and any visible dialog or error. "
            "Do not infer hidden content or claim to have interacted with anything."
        ),
        max_tokens: int = 512,
    ) -> VisionObservation:
        """Describe PNG/JPEG image bytes or validated base64 using local inference."""
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > _MAX_PROMPT_CHARS:
            raise ValueError(f"prompt must contain 1 to {_MAX_PROMPT_CHARS} characters.")
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 1 <= max_tokens <= 2048:
            raise ValueError("max_tokens must be an integer from 1 to 2048.")

        encoded = self._encode_image(image)
        selection = self._bridge.select(TaskKind.CHAT, online=False)
        if selection.engine is None or selection.engine_key is None:
            raise VisionUnavailable(
                "No healthy local inference engine is available. Start a local engine "
                "such as Ollama and configure a vision-capable model."
            )

        result = selection.engine.generate(
            [Message(role=Role.USER, content=prompt.strip(), images=[encoded])],
            model=self._model,
            temperature=0.1,
            max_tokens=max_tokens,
        )
        description = result.get("content", "")
        if not isinstance(description, str) or not description.strip():
            raise VisionUnavailable(
                "The local engine returned no visual description. Confirm that the "
                "selected model supports image input."
            )
        return VisionObservation(
            description=description.strip(),
            engine_key=selection.engine_key,
            model=self._model,
        )

    @staticmethod
    def _encode_image(image: bytes | str) -> str:
        if isinstance(image, bytes):
            raw = image
            encoded = base64.b64encode(raw).decode("ascii")
        elif isinstance(image, str):
            try:
                raw = base64.b64decode(image, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError("image must be valid base64-encoded PNG or JPEG data.") from exc
            encoded = image
        else:
            raise TypeError("image must be bytes or a base64 string.")

        if not raw or len(raw) > _MAX_IMAGE_BYTES:
            raise ValueError("image must be between 1 byte and 10 MiB.")
        if not (raw.startswith(b"\\x89PNG\\r\\n\\x1a\\n") or raw.startswith(b"\\xff\\xd8\\xff")):
            raise ValueError("image must use PNG or JPEG format.")
        return encoded


__all__ = ["LocalVisionAnalyzer", "VisionObservation", "VisionUnavailable"]
