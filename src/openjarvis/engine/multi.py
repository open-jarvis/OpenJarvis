"""Multi-engine wrapper — routes requests to the right backend by model name."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import AsyncIterator, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List

from openjarvis.core.types import Message
from openjarvis.engine._base import InferenceEngine
from openjarvis.engine._stubs import StreamChunk

logger = logging.getLogger(__name__)


class MultiEngine(InferenceEngine):
    """Wraps multiple engines and routes by model name.

    Models from each engine are discovered via ``list_models()``.
    When ``generate()`` or ``stream()`` is called, the model name
    is looked up to find which engine owns it.
    """

    engine_id = "multi"
    _REFRESH_COOLDOWN_SECONDS = 5.0
    _LIST_MODELS_TTL_SECONDS = 30.0

    def __init__(self, engines: list[tuple[str, InferenceEngine]]) -> None:
        self._engines = engines
        self._lock = threading.RLock()
        self._model_map: Dict[str, InferenceEngine] = {}
        self._model_key_map: Dict[str, str] = {}
        self._last_refresh: float = 0.0
        self._refresh_map()

    def _refresh_map(self) -> None:
        with self._lock:
            model_map: Dict[str, InferenceEngine] = {}
            key_map: Dict[str, str] = {}
            for key, engine in self._engines:
                try:
                    model_ids = engine.list_models()
                except Exception as exc:
                    logger.debug("Failed to list models for %s: %s", key, exc)
                    # A transient discovery outage must not erase known ownership
                    # and let a private org/model request switch to a cloud route.
                    model_ids = [
                        model
                        for model, owner in self._model_map.items()
                        if owner is engine and self._model_key_map.get(model) == key
                    ]
                for model_id in model_ids:
                    model_map[model_id] = engine
                    key_map[model_id] = key
            self._model_map = model_map
            self._model_key_map = key_map
            self._last_refresh = time.monotonic()

    def _maybe_refresh_map(self, cooldown: float) -> None:
        with self._lock:
            if time.monotonic() - self._last_refresh < cooldown:
                return
            self._refresh_map()

    _CLOUD_PREFIXES = ("gpt-", "o1-", "o3-", "o4-", "claude-", "gemini-", "openrouter/")

    def _engine_for(self, model: str) -> InferenceEngine:
        """Find the engine that owns a model, refreshing the map once if needed."""
        with self._lock:
            engine = self._model_map.get(model)
            if engine is not None:
                return engine
        # Refresh (rate-limited by cooldown) and retry if a new model was pulled.
        self._maybe_refresh_map(self._REFRESH_COOLDOWN_SECONDS)
        with self._lock:
            engine = self._model_map.get(model)
            if engine is not None:
                return engine
            known = sorted(self._model_map.keys())
        # If model looks like a cloud model, route to the cloud engine
        # rather than falling back to the local engine (which would 404).
        if any(model.startswith(p) for p in self._CLOUD_PREFIXES):
            for key, eng in self._engines:
                if key == "cloud":
                    logger.info("Routing cloud model %r to cloud engine", model)
                    return eng
        # Non-cloud models: do NOT silently fall back to cloud. A transient
        # vLLM outage during a long agentic run would otherwise route every
        # call to cloud, producing confusing "invalid model ID" errors
        # across all tasks.
        raise ValueError(
            f"Model {model!r} not found in any engine "
            f"(known: {', '.join(known) or '<none>'}). "
            f"Check that the expected backend (e.g. vLLM server) is reachable."
        )

    def generate(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        return self._engine_for(model).generate(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        async for token in self._engine_for(model).stream(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        ):
            yield token

    async def stream_full(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        **kwargs: Any,
    ) -> AsyncIterator["StreamChunk"]:
        """Delegate stream_full() to the engine that owns the model."""
        engine = self._engine_for(model)
        async for chunk in engine.stream_full(messages, model=model, **kwargs):
            yield chunk

    def list_models(self) -> List[str]:
        self._maybe_refresh_map(self._LIST_MODELS_TTL_SECONDS)
        with self._lock:
            return list(self._model_map.keys())

    def engine_key_for(self, model: str) -> str | None:
        """Return the registry key of the engine advertising *model*."""
        with self._lock:
            key = self._model_key_map.get(model)
            if key is not None:
                return key
        self._maybe_refresh_map(self._REFRESH_COOLDOWN_SECONDS)
        with self._lock:
            return self._model_key_map.get(model)

    def health(self) -> bool:
        if not self._engines:
            return False
        pool = ThreadPoolExecutor(max_workers=len(self._engines))
        futures = [pool.submit(engine.health) for _key, engine in self._engines]
        try:
            for future in as_completed(futures):
                try:
                    if future.result():
                        return True
                except Exception as exc:
                    logger.debug("Engine health check failed: %s", exc)
            return False
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def close(self) -> None:
        for _key, engine in self._engines:
            engine.close()


__all__ = ["MultiEngine"]
