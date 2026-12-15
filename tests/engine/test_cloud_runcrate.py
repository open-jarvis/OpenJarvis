"""Tests for Runcrate cloud-provider support.

Runcrate is an OpenAI-compatible aggregator whose model IDs are already
``vendor/model``. These tests pin that ``runcrate/``-prefixed IDs route to the
Runcrate client and never leak into Anthropic, Google, or OpenRouter.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

import pytest

from openjarvis.core.registry import EngineRegistry
from openjarvis.core.types import Message, Role
from openjarvis.engine._base import EngineConnectionError
from openjarvis.engine.cloud import (
    _RUNCRATE_POPULAR,
    PRICING,
    CloudEngine,
    _is_anthropic_model,
    _is_deepseek_model,
    _is_google_model,
    _is_minimax_model,
    _is_openai_model,
    _is_runcrate_model,
    estimate_cost,
)
from openjarvis.intelligence.model_catalog import BUILTIN_MODELS
from openjarvis.server import cloud_router
from tests.engine.conftest import CLOUD_KEY_ENV_VARS

_ALL_CLOUD_KEYS = CLOUD_KEY_ENV_VARS
_DEFAULT_MODEL = "runcrate/deepseek-ai/DeepSeek-V4.1-Flash"


def _make_cloud_engine(monkeypatch: pytest.MonkeyPatch) -> CloudEngine:
    """Create a CloudEngine with all API keys cleared."""
    for name in _ALL_CLOUD_KEYS:
        monkeypatch.delenv(name, raising=False)
    if not EngineRegistry.contains("cloud"):
        EngineRegistry.register_value("cloud", CloudEngine)
    return CloudEngine()


def _fake_response(
    content: str = "Hello from Runcrate!",
    model: str = "deepseek-ai/DeepSeek-V4.1-Flash",
    prompt_tokens: int = 10,
    completion_tokens: int = 5,
    tool_calls: list | None = None,
) -> SimpleNamespace:
    usage = SimpleNamespace(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
    )
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    choice = SimpleNamespace(message=message, finish_reason="stop")
    return SimpleNamespace(choices=[choice], usage=usage, model=model)


class TestRuncrateRouting:
    def test_is_runcrate_model(self) -> None:
        assert _is_runcrate_model(_DEFAULT_MODEL) is True
        assert _is_runcrate_model("runcrate/zai-org/GLM-5.3") is True
        assert _is_runcrate_model("openai/gpt-oss-120b") is False
        assert _is_runcrate_model("gpt-4o") is False
        assert _is_runcrate_model("openrouter/openai/gpt-4o") is False
        assert _is_runcrate_model("atlascloud/openai/gpt-4.1-mini") is False

    def test_prefixed_models_do_not_leak_to_vendor_predicates(self) -> None:
        assert _is_anthropic_model("runcrate/anthropic/claude-sonnet-4-6") is False
        assert _is_google_model("runcrate/google/gemini-2.5-pro") is False
        assert _is_minimax_model("runcrate/minimaxai/minimax-m2.5") is False
        assert _is_deepseek_model(_DEFAULT_MODEL) is False
        assert _is_openai_model("runcrate/openai/gpt-oss-120b") is False

    def test_popular_list_entries_use_runcrate_prefix(self) -> None:
        assert _RUNCRATE_POPULAR
        for model in _RUNCRATE_POPULAR:
            assert model.startswith("runcrate/"), model
        assert _RUNCRATE_POPULAR[0] == _DEFAULT_MODEL


class TestRuncrateInit:
    def test_env_var_initializes_runcrate_client(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name in _ALL_CLOUD_KEYS:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("RUNCRATE_API_KEY", "rc-test-key")
        fake_openai = mock.MagicMock()
        with mock.patch.dict("sys.modules", {"openai": fake_openai}):
            if not EngineRegistry.contains("cloud"):
                EngineRegistry.register_value("cloud", CloudEngine)
            engine = CloudEngine()
        assert engine._runcrate_client is not None
        fake_openai.OpenAI.assert_called_once_with(
            base_url="https://api.runcrate.ai/v1", api_key="rc-test-key"
        )

    def test_health_with_runcrate_key_only(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name in _ALL_CLOUD_KEYS:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("RUNCRATE_API_KEY", "rc-test-key")
        with mock.patch.dict("sys.modules", {"openai": mock.MagicMock()}):
            engine = CloudEngine()
        assert engine.health() is True

    def test_no_key_no_client(self, monkeypatch: pytest.MonkeyPatch) -> None:
        engine = _make_cloud_engine(monkeypatch)
        assert engine._runcrate_client is None

    def test_list_models_only_when_configured(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        assert _DEFAULT_MODEL not in engine.list_models()
        engine._runcrate_client = mock.MagicMock()
        assert set(_RUNCRATE_POPULAR).issubset(set(engine.list_models()))

    def test_can_serve_requires_runcrate_client(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        assert engine.can_serve(_DEFAULT_MODEL) is False
        engine._runcrate_client = mock.MagicMock()
        assert engine.can_serve(_DEFAULT_MODEL) is True

    def test_close_releases_client(self, monkeypatch: pytest.MonkeyPatch) -> None:
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        engine._runcrate_client = client
        engine.close()
        client.close.assert_called_once()
        assert engine._runcrate_client is None


class TestRuncrateGenerate:
    def test_generate_strips_prefix_before_calling_gateway(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        client.chat.completions.create.return_value = _fake_response()
        engine._runcrate_client = client

        result = engine.generate(
            [Message(role=Role.USER, content="Hi")], model=_DEFAULT_MODEL
        )

        sent = client.chat.completions.create.call_args.kwargs
        assert sent["model"] == "deepseek-ai/DeepSeek-V4.1-Flash"
        assert result["content"] == "Hello from Runcrate!"
        assert result["usage"]["prompt_tokens"] == 10
        assert result["usage"]["completion_tokens"] == 5
        assert result["finish_reason"] == "stop"

    def test_generate_empty_choices_surfaces_provider_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        client.chat.completions.create.return_value = SimpleNamespace(
            choices=None,
            error={"message": "Runcrate gateway busy"},
            usage=None,
            model="deepseek-ai/DeepSeek-V4.1-Flash",
        )
        engine._runcrate_client = client

        with pytest.raises(EngineConnectionError) as exc_info:
            engine.generate(
                [Message(role=Role.USER, content="Hi")], model=_DEFAULT_MODEL
            )

        assert "Runcrate" in str(exc_info.value)
        assert "Runcrate gateway busy" in str(exc_info.value)

    @pytest.mark.parametrize("model", _RUNCRATE_POPULAR)
    def test_every_listed_model_routes_to_runcrate_client(
        self, monkeypatch: pytest.MonkeyPatch, model: str
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        client.chat.completions.create.return_value = _fake_response(model=model)
        engine._runcrate_client = client
        engine.generate([Message(role=Role.USER, content="Hi")], model=model)
        assert client.chat.completions.create.call_count == 1
        sent = client.chat.completions.create.call_args.kwargs
        assert sent["model"] == model.removeprefix("runcrate/")

    def test_generate_without_client_names_env_var(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        with pytest.raises(EngineConnectionError, match="RUNCRATE_API_KEY"):
            engine.generate(
                [Message(role=Role.USER, content="Hi")], model=_DEFAULT_MODEL
            )

    def test_tools_and_response_format_are_forwarded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        client.chat.completions.create.return_value = _fake_response(
            content="",
            tool_calls=[
                SimpleNamespace(
                    id="call_1",
                    type="function",
                    function=SimpleNamespace(name="search", arguments='{"q":"x"}'),
                )
            ],
        )
        engine._runcrate_client = client
        tools = [{"type": "function", "function": {"name": "search"}}]

        result = engine.generate(
            [Message(role=Role.USER, content="Hi")],
            model=_DEFAULT_MODEL,
            tools=tools,
            tool_choice="auto",
            response_format={"type": "json_object"},
        )

        sent = client.chat.completions.create.call_args.kwargs
        assert sent["tools"] == tools
        assert sent["tool_choice"] == "auto"
        assert sent["response_format"] == {"type": "json_object"}
        assert result["tool_calls"] == [
            {"id": "call_1", "name": "search", "arguments": '{"q":"x"}'}
        ]


class TestRuncrateStream:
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
        engine._runcrate_client = client

        tokens = [
            t
            async for t in engine.stream(
                [Message(role=Role.USER, content="Hi")], model=_DEFAULT_MODEL
            )
        ]

        assert tokens == ["Hel", "lo"]
        sent = client.chat.completions.create.call_args.kwargs
        assert sent["model"] == "deepseek-ai/DeepSeek-V4.1-Flash"
        assert sent["stream"] is True

    @pytest.mark.asyncio
    async def test_stream_without_client_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        with pytest.raises(EngineConnectionError, match="Runcrate"):
            async for _ in engine.stream(
                [Message(role=Role.USER, content="Hi")], model=_DEFAULT_MODEL
            ):
                pass

    @pytest.mark.asyncio
    async def test_stream_full_strips_prefix(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        client.chat.completions.create.return_value = [
            SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(content="hi", tool_calls=None),
                        finish_reason=None,
                    )
                ]
            )
        ]
        engine._runcrate_client = client

        chunks = [
            c
            async for c in engine._stream_full_openai(
                [Message(role=Role.USER, content="Hi")],
                model="runcrate/zai-org/GLM-5.3",
                temperature=0.7,
                max_tokens=32,
            )
        ]

        assert (
            client.chat.completions.create.call_args.kwargs["model"]
            == "zai-org/GLM-5.3"
        )
        assert [c.content for c in chunks] == ["hi"]


class TestRuncratePricingAndCatalog:
    @pytest.mark.parametrize("model", _RUNCRATE_POPULAR)
    def test_every_listed_model_has_a_rate(self, model: str) -> None:
        assert model in PRICING, f"{model} missing from PRICING"
        assert estimate_cost(model, 1_000_000, 1_000_000) > 0.0

    def test_catalog_entries_match_pricing_table(self) -> None:
        specs = {s.model_id: s for s in BUILTIN_MODELS if s.provider == "runcrate"}
        assert set(specs) == set(_RUNCRATE_POPULAR)
        for model_id, spec in specs.items():
            assert spec.requires_api_key is True
            assert spec.supported_engines == ("cloud",)
            rate_in, rate_out = PRICING[model_id]
            assert spec.metadata["pricing_input"] == pytest.approx(rate_in)
            assert spec.metadata["pricing_output"] == pytest.approx(rate_out)


class TestRuncrateServerRouting:
    def test_provider_is_runcrate_not_openrouter(self) -> None:
        assert cloud_router.get_provider(_DEFAULT_MODEL) == "runcrate"
        assert cloud_router.get_provider("runcrate/Qwen/Qwen3.8-Flash") == "runcrate"
        assert cloud_router.get_provider("meta-llama/llama-3-8b") == "openrouter"

    def test_prefixed_claude_is_not_anthropic(self) -> None:
        assert (
            cloud_router.get_provider("runcrate/anthropic/claude-sonnet-4-6")
            == "runcrate"
        )

    def test_is_cloud_model(self) -> None:
        assert cloud_router.is_cloud_model(_DEFAULT_MODEL) is True

    @pytest.mark.asyncio
    async def test_stream_cloud_forwards_to_runcrate_endpoint(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("RUNCRATE_API_KEY", "rc-test-key")
        captured: dict[str, str] = {}

        async def fake_stream_openai(
            model, messages, temperature, max_tokens, **kwargs
        ):
            captured["model"] = model
            captured["base_url"] = kwargs["base_url"]
            captured["api_key_name"] = kwargs["api_key_name"]
            yield "ok"

        monkeypatch.setattr(cloud_router, "_stream_openai", fake_stream_openai)

        tokens = [
            token
            async for token in cloud_router.stream_cloud(
                _DEFAULT_MODEL, [Message(role="user", content="hi")]
            )
        ]

        assert tokens == ["ok"]
        assert captured == {
            "model": "deepseek-ai/DeepSeek-V4.1-Flash",
            "base_url": "https://api.runcrate.ai/v1",
            "api_key_name": "RUNCRATE_API_KEY",
        }
