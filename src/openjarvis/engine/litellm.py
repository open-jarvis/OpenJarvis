"""LiteLLM inference engine — unified access to 100+ LLM providers."""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator, Sequence
from typing import Any, Dict, List

import httpx

from openjarvis.core._network import _endpoint_hostname, endpoint_is_local_network
from openjarvis.core.registry import EngineRegistry
from openjarvis.core.types import Message
from openjarvis.engine._base import InferenceEngine, messages_to_dicts

logger = logging.getLogger(__name__)


def _is_self_hosted_endpoint(endpoint: str | None) -> bool:
    """Return True when *endpoint* targets a local, LAN, or container host."""
    if not endpoint:
        return False
    if endpoint_is_local_network(endpoint):
        return True
    hostname = _endpoint_hostname(endpoint)
    # Single-label hostnames (e.g. Docker Compose service names like
    # ``http://litellm:4000``) live on private container/local networks.
    return hostname is not None and "." not in hostname and ":" not in hostname


@EngineRegistry.register("litellm")
class LiteLLMEngine(InferenceEngine):
    """Inference via LiteLLM — routes to any supported provider.

    LiteLLM normalizes all providers (OpenAI, Anthropic, Google, DeepSeek,
    Groq, Together, Fireworks, OpenRouter, Mistral, Cohere, xAI, Perplexity,
    etc.) to OpenAI-format input/output.  Model selection uses LiteLLM's
    ``provider/model`` convention, e.g. ``anthropic/claude-sonnet-4-20250514``,
    or self-hosted OpenAI-compatible LiteLLM proxy endpoints configured via
    ``host`` / ``api_base`` and ``api_key``.

    API keys are read from ``api_key``, ``LITELLM_API_KEY``, or environment
    variables following each provider's convention (OPENAI_API_KEY,
    ANTHROPIC_API_KEY, GROQ_API_KEY, etc.).
    """

    engine_id = "litellm"
    # Conservative class-level default when unconfigured; instances pointing at
    # a local/LAN/container proxy update ``self.is_cloud = False``.
    is_cloud = True

    def __init__(
        self,
        *,
        host: str | None = None,
        api_base: str | None = None,
        api_key: str | None = None,
        default_model: str | None = None,
        openai_compatible: bool | None = None,
    ) -> None:
        raw_base = (
            api_base
            or host
            or os.environ.get("LITELLM_API_BASE")
            or os.environ.get("LITELLM_HOST")
        )
        if raw_base:
            raw_base = raw_base.strip().rstrip("/")
            # Normalize bare ``host`` values (e.g. ``http://litellm:4000``) to
            # include ``/v1`` for LiteLLM's OpenAI-compatible client, while
            # preserving explicit ``api_base`` values verbatim.
            if not api_base and not raw_base.endswith("/v1"):
                raw_base = f"{raw_base}/v1"
        self._api_base = raw_base or None
        self._api_key = (
            api_key
            or os.environ.get("LITELLM_API_KEY")
            or (os.environ.get("OPENAI_API_KEY") if self._api_base else None)
            or None
        )
        self._default_model = default_model
        self._openai_compatible = (
            bool(self._api_base) if openai_compatible is None else openai_compatible
        )
        self.is_cloud = not _is_self_hosted_endpoint(self._api_base)

    def _models_url(self) -> str | None:
        if not self._api_base:
            return None
        base = self._api_base.rstrip("/")
        if base.endswith("/v1"):
            return f"{base}/models"
        return f"{base}/v1/models"

    def _auth_headers(self) -> Dict[str, str]:
        if self._api_key:
            return {"Authorization": f"Bearer {self._api_key}"}
        return {}

    def _build_call_kwargs(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float,
        max_tokens: int,
        stream: bool = False,
        extra: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        call_kwargs: Dict[str, Any] = {
            "model": model,
            "messages": messages_to_dicts(messages),
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if stream:
            call_kwargs["stream"] = True
        if self._api_base:
            call_kwargs["api_base"] = self._api_base
        if self._api_key:
            call_kwargs["api_key"] = self._api_key
        # Explicitly select the OpenAI-compatible adapter for proxy mode so
        # namespaced proxy aliases containing ``/`` (e.g. ``labteam/demo``)
        # do not trigger LiteLLM provider-resolution errors.
        if self._openai_compatible and not model.startswith("litellm_proxy/"):
            call_kwargs["custom_llm_provider"] = "openai"
        if extra:
            if "tools" in extra:
                call_kwargs["tools"] = extra.pop("tools")
            call_kwargs.update(extra)
        return call_kwargs

    def generate(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        import litellm

        call_kwargs = self._build_call_kwargs(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            extra=kwargs,
        )

        resp = litellm.completion(**call_kwargs)

        choice = resp.choices[0]
        usage = resp.usage
        prompt_tokens = usage.prompt_tokens if usage else 0
        completion_tokens = usage.completion_tokens if usage else 0

        result: Dict[str, Any] = {
            "content": choice.message.content or "",
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": (usage.total_tokens if usage else 0),
            },
            "model": resp.model,
            "finish_reason": choice.finish_reason or "stop",
        }

        # Extract tool_calls in flat format (id, name, arguments)
        if hasattr(choice.message, "tool_calls") and choice.message.tool_calls:
            result["tool_calls"] = [
                {
                    "id": tc.id,
                    "name": tc.function.name,
                    "arguments": tc.function.arguments,
                }
                for tc in choice.message.tool_calls
            ]

        # Cost tracking via litellm's built-in cost calculation
        try:
            cost = litellm.completion_cost(completion_response=resp)
            result["cost_usd"] = cost
        except Exception as exc:
            logger.debug("Failed to compute cost for LiteLLM call: %s", exc)
            result["cost_usd"] = 0.0

        return result

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        import litellm

        call_kwargs = self._build_call_kwargs(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
            extra=kwargs,
        )

        # ``acompletion`` + ``async for``: the sync ``litellm.completion`` used
        # before made a blocking network call (and blocking per-chunk reads)
        # inside this ``async def``, stalling the whole event loop between
        # tokens — the same bug the httpx engines' streaming paths had.
        resp = await litellm.acompletion(**call_kwargs)
        async for chunk in resp:
            delta = chunk.choices[0].delta if chunk.choices else None
            if delta and delta.content:
                yield delta.content

    def list_models(self) -> List[str]:
        models_url = self._models_url()
        if models_url:
            try:
                resp = httpx.get(
                    models_url,
                    headers=self._auth_headers(),
                    timeout=3.0,
                )
                resp.raise_for_status()
                data = resp.json()
                models = [
                    str(item["id"])
                    for item in data.get("data", [])
                    if isinstance(item, dict) and item.get("id")
                ]
                if models:
                    return models
            except Exception as exc:
                logger.debug(
                    "Failed to fetch models from LiteLLM proxy at %s: %s",
                    models_url,
                    exc,
                )
        if self._default_model:
            return [self._default_model]
        return []

    def health(self) -> bool:
        try:
            import litellm  # noqa: F401
        except ImportError:
            return False

        models_url = self._models_url()
        if not models_url:
            return True
        try:
            resp = httpx.get(
                models_url,
                headers=self._auth_headers(),
                timeout=3.0,
            )
            return resp.status_code == 200
        except Exception as exc:
            logger.debug(
                "LiteLLM proxy health check failed at %s: %s",
                models_url,
                exc,
            )
            return False


__all__ = ["LiteLLMEngine"]
