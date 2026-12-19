"""Tests for Fluence cloud-provider support.

Fluence is an OpenAI-compatible aggregator, so the interesting surface is
not the HTTP call (that is the shared OpenAI SDK) but the *routing*: its model
IDs are already ``vendor/model``, which collides with three existing rules -
the ``"claude" in model`` / ``"gemini" in model`` substring predicates and the
``"/" in model means OpenRouter`` fallback in the server-side cloud router.
These tests pin that a ``fluence/``-prefixed ID always reaches the Fluence
client and never leaks into another provider's.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest import mock

import pytest

from openjarvis.core.registry import EngineRegistry
from openjarvis.core.types import Message, Role
from openjarvis.engine._base import EngineConnectionError
from openjarvis.engine.cloud import (
    _FLUENCE_POPULAR,
    PRICING,
    CloudEngine,
    _is_anthropic_model,
    _is_fluence_model,
    _is_google_model,
    _is_minimax_model,
    _is_openai_model,
    estimate_cost,
)
from openjarvis.intelligence.model_catalog import BUILTIN_MODELS
from openjarvis.server import cloud_router
from tests.engine.conftest import CLOUD_KEY_ENV_VARS

_ALL_CLOUD_KEYS = CLOUD_KEY_ENV_VARS

_DEFAULT_MODEL = "fluence/openai/gpt-oss-120b"


def _make_cloud_engine(monkeypatch: pytest.MonkeyPatch) -> CloudEngine:
    """Create a CloudEngine with all API keys cleared."""
    for name in _ALL_CLOUD_KEYS:
        monkeypatch.delenv(name, raising=False)
    if not EngineRegistry.contains("cloud"):
        EngineRegistry.register_value("cloud", CloudEngine)
    return CloudEngine()


def _fake_response(
    content: str = "Hello from Fluence!",
    model: str = "openai/gpt-oss-120b",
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


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------


class TestFluenceRouting:
    def test_is_fluence_model(self) -> None:
        assert _is_fluence_model(_DEFAULT_MODEL) is True
        assert _is_fluence_model("fluence/qwen/qwen3.8-27b") is True
        assert _is_fluence_model("openai/gpt-oss-120b") is False
        assert _is_fluence_model("gpt-4o") is False
        assert _is_fluence_model("openrouter/openai/gpt-4o") is False

    def test_prefixed_claude_does_not_route_to_anthropic(self) -> None:
        """``"claude" in model`` would otherwise swallow the aggregator ID."""
        assert _is_anthropic_model("claude-sonnet-4-6") is True
        assert _is_anthropic_model("fluence/anthropic/claude-sonnet-4-6") is False

    def test_prefixed_gemini_does_not_route_to_google(self) -> None:
        assert _is_google_model("gemini-3-pro") is True
        assert _is_google_model("fluence/google/gemini-3-pro") is False

    def test_prefixed_minimax_does_not_route_to_minimax_direct(self) -> None:
        """Fluence serves a MiniMax model; direct-MiniMax must not claim it."""
        assert _is_minimax_model("MiniMax-M2.5") is True
        assert _is_minimax_model("fluence/minimax/minimax-m3.1-flash") is False

    def test_prefixed_gpt_does_not_route_to_openai_direct(self) -> None:
        assert _is_openai_model("gpt-4o") is True
        assert _is_openai_model(_DEFAULT_MODEL) is False

    def test_popular_models_all_carry_the_prefix(self) -> None:
        assert _FLUENCE_POPULAR
        for model in _FLUENCE_POPULAR:
            assert model.startswith("fluence/"), model

    def test_default_model_is_first(self) -> None:
        assert _FLUENCE_POPULAR[0] == _DEFAULT_MODEL


# ---------------------------------------------------------------------------
# Client init / lifecycle
# ---------------------------------------------------------------------------


class TestFluenceInit:
    def test_init_with_api_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in _ALL_CLOUD_KEYS:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("FLUENCE_API_KEY", "apikey-test")
        fake_openai = mock.MagicMock()
        with mock.patch.dict("sys.modules", {"openai": fake_openai}):
            if not EngineRegistry.contains("cloud"):
                EngineRegistry.register_value("cloud", CloudEngine)
            engine = CloudEngine()
        assert engine._fluence_client is not None
        fake_openai.OpenAI.assert_called_once_with(
            base_url="https://api.fluence.cloud/v1", api_key="apikey-test"
        )

    def test_health_with_fluence_key_only(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name in _ALL_CLOUD_KEYS:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("FLUENCE_API_KEY", "apikey-test")
        with mock.patch.dict("sys.modules", {"openai": mock.MagicMock()}):
            engine = CloudEngine()
        assert engine.health() is True

    def test_no_key_no_client(self, monkeypatch: pytest.MonkeyPatch) -> None:
        engine = _make_cloud_engine(monkeypatch)
        assert engine._fluence_client is None

    def test_list_models_only_when_configured(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        assert _DEFAULT_MODEL not in engine.list_models()
        engine._fluence_client = mock.MagicMock()
        assert set(_FLUENCE_POPULAR).issubset(set(engine.list_models()))

    def test_can_serve_requires_the_fluence_client(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        assert engine.can_serve(_DEFAULT_MODEL) is False
        engine._fluence_client = mock.MagicMock()
        assert engine.can_serve(_DEFAULT_MODEL) is True

    def test_close_releases_the_client(self, monkeypatch: pytest.MonkeyPatch) -> None:
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        engine._fluence_client = client
        engine.close()
        client.close.assert_called_once()
        assert engine._fluence_client is None


# ---------------------------------------------------------------------------
# generate()
# ---------------------------------------------------------------------------


class TestFluenceGenerate:
    def test_generate_strips_the_prefix_before_calling_the_gateway(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        client.chat.completions.create.return_value = _fake_response()
        engine._fluence_client = client

        result = engine.generate(
            [Message(role=Role.USER, content="Hi")], model=_DEFAULT_MODEL
        )

        sent = client.chat.completions.create.call_args.kwargs
        assert sent["model"] == "openai/gpt-oss-120b"
        assert result["content"] == "Hello from Fluence!"
        assert result["usage"]["prompt_tokens"] == 10
        assert result["usage"]["completion_tokens"] == 5
        assert result["finish_reason"] == "stop"

    def test_generate_empty_choices_surfaces_provider_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        fake_resp = SimpleNamespace(
            choices=None,
            error={"message": "Upstream error: Service temporarily overloaded"},
            usage=None,
            model="openai/gpt-oss-120b",
        )
        client.chat.completions.create.return_value = fake_resp
        engine._fluence_client = client

        with pytest.raises(EngineConnectionError) as exc_info:
            engine.generate(
                [Message(role=Role.USER, content="Hi")],
                model=_DEFAULT_MODEL,
            )

        assert "Fluence" in str(exc_info.value)
        assert "Service temporarily overloaded" in str(exc_info.value)

    def test_generate_retries_without_unsupported_temperature(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        calls: list[dict] = []

        def create(**kwargs):
            calls.append(kwargs)
            if "temperature" in kwargs:
                raise Exception(
                    "Error code: 400 - Unsupported value: 'temperature' "
                    "does not support 0.7"
                )
            return _fake_response(model="deepseek/deepseek-v4-flash")

        client.chat.completions.create.side_effect = create
        engine._fluence_client = client

        result = engine.generate(
            [Message(role=Role.USER, content="Hi")],
            model="fluence/deepseek/deepseek-v4-flash",
            temperature=0.7,
        )

        assert result["content"] == "Hello from Fluence!"
        assert len(calls) == 2
        assert calls[0]["model"] == calls[1]["model"] == "deepseek/deepseek-v4-flash"
        assert "temperature" in calls[0]
        assert "temperature" not in calls[1]

    @pytest.mark.parametrize("model", _FLUENCE_POPULAR)
    def test_every_listed_model_routes_to_the_fluence_client(
        self, monkeypatch: pytest.MonkeyPatch, model: str
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        client.chat.completions.create.return_value = _fake_response(model=model)
        engine._fluence_client = client
        # Every other provider client stays None: reaching one would raise.
        engine.generate([Message(role=Role.USER, content="Hi")], model=model)
        assert client.chat.completions.create.call_count == 1

    def test_generate_without_a_client_names_the_env_var(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        with pytest.raises(EngineConnectionError, match="FLUENCE_API_KEY"):
            engine.generate(
                [Message(role=Role.USER, content="Hi")], model=_DEFAULT_MODEL
            )

    def test_tools_and_tool_choice_are_forwarded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        client.chat.completions.create.return_value = _fake_response()
        engine._fluence_client = client
        tools = [{"type": "function", "function": {"name": "search"}}]

        engine.generate(
            [Message(role=Role.USER, content="Hi")],
            model=_DEFAULT_MODEL,
            tools=tools,
            tool_choice="auto",
        )

        sent = client.chat.completions.create.call_args.kwargs
        assert sent["tools"] == tools
        assert sent["tool_choice"] == "auto"

    def test_response_format_is_forwarded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Unlike OpenRouter, the gateway honours OpenAI JSON mode."""
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        client.chat.completions.create.return_value = _fake_response()
        engine._fluence_client = client

        engine.generate(
            [Message(role=Role.USER, content="Hi")],
            model=_DEFAULT_MODEL,
            response_format={"type": "json_object"},
        )

        sent = client.chat.completions.create.call_args.kwargs
        assert sent["response_format"] == {"type": "json_object"}

    def test_tool_calls_are_normalised(self, monkeypatch: pytest.MonkeyPatch) -> None:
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
        engine._fluence_client = client

        result = engine.generate(
            [Message(role=Role.USER, content="Hi")], model=_DEFAULT_MODEL
        )

        # Flat internal shape shared by every engine (#1088).
        assert result["tool_calls"] == [
            {"id": "call_1", "name": "search", "arguments": '{"q":"x"}'}
        ]


# ---------------------------------------------------------------------------
# stream()
# ---------------------------------------------------------------------------


class TestFluenceStream:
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
        engine._fluence_client = client

        tokens = [
            t
            async for t in engine.stream(
                [Message(role=Role.USER, content="Hi")], model=_DEFAULT_MODEL
            )
        ]

        assert tokens == ["Hel", "lo"]
        sent = client.chat.completions.create.call_args.kwargs
        assert sent["model"] == "openai/gpt-oss-120b"
        assert sent["stream"] is True

    @pytest.mark.asyncio
    async def test_stream_retries_without_unsupported_temperature(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        calls: list[dict] = []

        def create(**kwargs):
            calls.append(kwargs)
            if "temperature" in kwargs:
                raise Exception(
                    "Error code: 400 - Unsupported value: 'temperature' "
                    "does not support 0.7"
                )
            return [
                SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content="ok"))]
                )
            ]

        client.chat.completions.create.side_effect = create
        engine._fluence_client = client

        tokens = [
            token
            async for token in engine.stream(
                [Message(role=Role.USER, content="Hi")],
                model="fluence/deepseek/deepseek-v4-flash",
                temperature=0.7,
            )
        ]

        assert tokens == ["ok"]
        assert len(calls) == 2
        assert calls[0]["model"] == calls[1]["model"] == "deepseek/deepseek-v4-flash"
        assert calls[0]["stream"] is calls[1]["stream"] is True
        assert "temperature" in calls[0]
        assert "temperature" not in calls[1]

    @pytest.mark.asyncio
    async def test_stream_without_a_client_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = _make_cloud_engine(monkeypatch)
        with pytest.raises(EngineConnectionError, match="Fluence"):
            async for _ in engine.stream(
                [Message(role=Role.USER, content="Hi")], model=_DEFAULT_MODEL
            ):
                pass

    @pytest.mark.asyncio
    async def test_stream_full_strips_the_prefix(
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
        engine._fluence_client = client

        chunks = [
            c
            async for c in engine._stream_full_openai(
                [Message(role=Role.USER, content="Hi")],
                model="fluence/qwen/qwen3.8-27b",
                temperature=0.7,
                max_tokens=32,
            )
        ]

        assert client.chat.completions.create.call_args.kwargs["model"] == (
            "qwen/qwen3.8-27b"
        )
        assert [c.content for c in chunks] == ["hi"]


# ---------------------------------------------------------------------------
# Pricing / catalog
# ---------------------------------------------------------------------------


class TestFluencePricing:
    @pytest.mark.parametrize("model", _FLUENCE_POPULAR)
    def test_every_listed_model_has_a_rate(self, model: str) -> None:
        assert model in PRICING, f"{model} would silently cost $0"
        assert estimate_cost(model, 1_000_000, 1_000_000) > 0.0

    def test_cost_uses_the_fluence_rate_not_the_direct_vendor_rate(self) -> None:
        """``fluence/minimax/minimax-m3.1-flash`` and ``MiniMax-M2.5`` are
        different line items - a prefix collision here would misprice."""
        fluence_cost = estimate_cost("fluence/minimax/minimax-m3.1-flash", 1_000_000, 0)
        direct = estimate_cost("MiniMax-M2.5", 1_000_000, 0)
        assert fluence_cost == pytest.approx(0.042)
        assert direct == pytest.approx(0.30)

    def test_generate_reports_cost(self, monkeypatch: pytest.MonkeyPatch) -> None:
        engine = _make_cloud_engine(monkeypatch)
        client = mock.MagicMock()
        client.chat.completions.create.return_value = _fake_response(
            prompt_tokens=1_000_000, completion_tokens=1_000_000
        )
        engine._fluence_client = client

        result = engine.generate(
            [Message(role=Role.USER, content="Hi")], model=_DEFAULT_MODEL
        )

        assert result["cost_usd"] == pytest.approx(0.042 + 0.19)

    def test_catalog_entries_match_the_pricing_table(self) -> None:
        specs = {s.model_id: s for s in BUILTIN_MODELS if s.provider == "fluence"}
        assert set(specs) == set(_FLUENCE_POPULAR)
        for model_id, spec in specs.items():
            assert spec.requires_api_key is True
            assert spec.supported_engines == ("cloud",)
            rate_in, rate_out = PRICING[model_id]
            assert spec.metadata["pricing_input"] == pytest.approx(rate_in)
            assert spec.metadata["pricing_output"] == pytest.approx(rate_out)


# ---------------------------------------------------------------------------
# Server-side cloud router
# ---------------------------------------------------------------------------


class TestFluenceServerRouting:
    def test_provider_is_fluence_not_openrouter(self) -> None:
        """The router's ``"/" in model`` fallback means OpenRouter; the
        fluence prefix has to win before it."""
        assert cloud_router.get_provider(_DEFAULT_MODEL) == "fluence"
        assert cloud_router.get_provider("meta-llama/llama-3-8b") == "openrouter"

    def test_prefixed_claude_is_not_classified_as_anthropic(self) -> None:
        assert cloud_router.get_provider("claude-sonnet-4-6") == "anthropic"
        assert (
            cloud_router.get_provider("fluence/anthropic/claude-sonnet-4-6")
            == "fluence"
        )

    def test_is_cloud_model(self) -> None:
        assert cloud_router.is_cloud_model(_DEFAULT_MODEL) is True

    def test_local_hf_orgs_still_win(self) -> None:
        assert cloud_router.get_provider("unsloth/MiniMax-M2.5-GGUF") is None
