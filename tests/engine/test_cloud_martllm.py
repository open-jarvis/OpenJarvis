"""Tests for MartLLM cloud-provider support.

MartLLM is an OpenAI-compatible marketplace whose model IDs are already
``vendor/model``, the same collision Atlas Cloud has: the substring rules
(``"claude" in model`` / ``"gemini" in model``) and the ``"/" in model means
OpenRouter`` fallback in the server-side cloud router must not claim a
``martllm/``-prefixed ID. These tests pin that routing, the client setup and
the prefix stripping on generate and stream.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

import pytest

from openjarvis.core.registry import EngineRegistry
from openjarvis.core.types import Message, Role
from openjarvis.engine._base import EngineConnectionError
from openjarvis.engine.cloud import (
    _MARTLLM_POPULAR,
    PRICING,
    CloudEngine,
    _is_anthropic_model,
    _is_google_model,
    _is_martllm_model,
    _is_openai_model,
    estimate_cost,
)
from openjarvis.intelligence.model_catalog import BUILTIN_MODELS
from openjarvis.server import cloud_router
from tests.engine.conftest import CLOUD_KEY_ENV_VARS

_ALL_CLOUD_KEYS = CLOUD_KEY_ENV_VARS
_DEFAULT_MODEL = "martllm/deepseek/deepseek-v4.1-flash"


def _make_cloud_engine(monkeypatch: pytest.MonkeyPatch) -> CloudEngine:
    """Create a CloudEngine with all API keys cleared."""
    for name in _ALL_CLOUD_KEYS:
        monkeypatch.delenv(name, raising=False)
    if not EngineRegistry.contains("cloud"):
        EngineRegistry.register_value("cloud", CloudEngine)
    return CloudEngine()


def _fake_response(
    content: str = "Hello from MartLLM!",
    model: str = "deepseek/deepseek-v4.1-flash",
    prompt_tokens: int = 10,
    completion_tokens: int = 5,
) -> SimpleNamespace:
    usage = SimpleNamespace(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
    )
    message = SimpleNamespace(content=content, tool_calls=None)
    choice = SimpleNamespace(message=message, finish_reason="stop")
    return SimpleNamespace(choices=[choice], usage=usage, model=model)


class TestMartLLMRouting:
    def test_is_martllm_model(self) -> None:
        assert _is_martllm_model(_DEFAULT_MODEL) is True
        assert _is_martllm_model("martllm/z-ai/glm-5.3") is True
        assert _is_martllm_model("openai/gpt-5.4-mini") is False
        assert _is_martllm_model("gpt-4o") is False
        assert _is_martllm_model("openrouter/openai/gpt-4o") is False

    def test_prefixed_claude_does_not_route_to_anthropic(self) -> None:
        assert _is_anthropic_model("claude-sonnet-4-6") is True
        assert _is_anthropic_model("martllm/anthropic/claude-sonnet-4-6") is False

    def test_prefixed_gemini_does_not_route_to_google(self) -> None:
        assert _is_google_model("gemini-3-pro") is True
        assert _is_google_model("martllm/google/gemini-3.1-flash-lite") is False

    def test_prefixed_model_is_not_a_direct_openai_model(self) -> None:
        assert _is_openai_model("gpt-4o") is True
        assert _is_openai_model(_DEFAULT_MODEL) is False

    def test_popular_models_carry_the_prefix_and_have_prices(self) -> None:
        assert _MARTLLM_POPULAR
        for model in _MARTLLM_POPULAR:
            assert model.startswith("martllm/"), model
            assert model in PRICING, model
        assert estimate_cost(_DEFAULT_MODEL, 1_000_000, 1_000_000) > 0

    def test_catalog_lists_martllm_models(self) -> None:
        ids = {spec.model_id for spec in BUILTIN_MODELS if spec.provider == "martllm"}
        assert set(_MARTLLM_POPULAR).issubset(ids)


class TestMartLLMRouter:
    def test_get_provider_and_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MARTLLM_API_KEY", "martllm-test-key")
        assert cloud_router.get_provider(_DEFAULT_MODEL) == "martllm"
        assert cloud_router.is_cloud_model(_DEFAULT_MODEL) is True
        assert cloud_router._load_keys().get("MARTLLM_API_KEY") == "martllm-test-key"

    def test_plain_vendor_slash_still_routes_to_openrouter(self) -> None:
        assert cloud_router.get_provider("meta-llama/llama-3-8b") == "openrouter"


class TestMartLLMInit:
    def test_init_with_api_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in _ALL_CLOUD_KEYS:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("MARTLLM_API_KEY", "apikey-test")
        fake_openai = mock.MagicMock()
        with mock.patch.dict("sys.modules", {"openai": fake_openai}):
            if not EngineRegistry.contains("cloud"):
                EngineRegistry.register_value("cloud", CloudEngine)
            engine = CloudEngine()
        assert engine._martllm_client is not None
        fake_openai.OpenAI.assert_called_once_with(
            base_url="https://api.martllm.com/v1", api_key="apikey-test"
        )

    def test_list_models_only_when_configured(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        assert _DEFAULT_MODEL not in engine.list_models()
        engine._martllm_client = mock.MagicMock()
        assert set(_MARTLLM_POPULAR).issubset(set(engine.list_models()))

    def test_can_serve_requires_the_martllm_client(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        assert engine.can_serve(_DEFAULT_MODEL) is False
        engine._martllm_client = mock.MagicMock()
        assert engine.can_serve(_DEFAULT_MODEL) is True

    def test_close_releases_the_client(self, monkeypatch: pytest.MonkeyPatch) -> None:
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        engine._martllm_client = client
        engine.close()
        client.close.assert_called_once()
        assert engine._martllm_client is None


class TestMartLLMGenerate:
    def test_generate_strips_the_prefix(self, monkeypatch: pytest.MonkeyPatch) -> None:
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        client.chat.completions.create.return_value = _fake_response()
        engine._martllm_client = client

        result = engine.generate(
            [Message(role=Role.USER, content="Hi")], model=_DEFAULT_MODEL
        )

        sent = client.chat.completions.create.call_args.kwargs
        assert sent["model"] == "deepseek/deepseek-v4.1-flash"
        assert result["content"] == "Hello from MartLLM!"
        assert result["usage"]["total_tokens"] == 15
        assert result["cost_usd"] > 0

    def test_generate_without_a_client_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        with pytest.raises(EngineConnectionError, match="MartLLM"):
            engine.generate(
                [Message(role=Role.USER, content="Hi")], model=_DEFAULT_MODEL
            )


class TestMartLLMStream:
    @pytest.mark.asyncio
    async def test_stream_yields_content_deltas(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        client.chat.completions.create.return_value = [
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=c))])
            for c in ("Hel", "lo")
        ] + [SimpleNamespace(choices=[])]
        engine._martllm_client = client

        tokens = [
            t
            async for t in engine.stream(
                [Message(role=Role.USER, content="Hi")], model=_DEFAULT_MODEL
            )
        ]

        assert tokens == ["Hel", "lo"]
        sent = client.chat.completions.create.call_args.kwargs
        assert sent["model"] == "deepseek/deepseek-v4.1-flash"
        assert sent["stream"] is True

    @pytest.mark.asyncio
    async def test_stream_without_a_client_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        with pytest.raises(EngineConnectionError, match="MartLLM"):
            async for _ in engine.stream(
                [Message(role=Role.USER, content="Hi")], model=_DEFAULT_MODEL
            ):
                pass
