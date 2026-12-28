"""Tests for API server model selection."""

from __future__ import annotations

from openjarvis.cli.serve import _resolve_server_model
from openjarvis.core.config import JarvisConfig


class _FakeEngine:
    def __init__(self, models: list[str]) -> None:
        self._models = models

    def list_models(self) -> list[str]:
        return self._models


def test_server_model_falls_back_to_reachable_ollama_model() -> None:
    cfg = JarvisConfig()
    cfg.server.model = "mlx-community/Qwen2.5-7B-Instruct-4bit"
    cfg.intelligence.default_model = "mlx-community/Qwen2.5-7B-Instruct-4bit"
    cfg.intelligence.fallback_model = "qwen3.5:9b"

    model = _resolve_server_model(
        None,
        config=cfg,
        engine_name="multi",
        engine=_FakeEngine(["qwen3.5:9b"]),
        all_models={"multi": ["qwen3.5:9b"]},
    )

    assert model == "qwen3.5:9b"


def test_server_model_prefers_reachable_configured_model() -> None:
    cfg = JarvisConfig()
    cfg.server.model = "mlx-community/Qwen2.5-7B-Instruct-4bit"
    cfg.intelligence.default_model = "qwen3.5:9b"
    cfg.intelligence.fallback_model = "qwen3.5:9b"

    model = _resolve_server_model(
        None,
        config=cfg,
        engine_name="multi",
        engine=_FakeEngine(["mlx-community/Qwen2.5-7B-Instruct-4bit", "qwen3.5:9b"]),
        all_models={"multi": ["mlx-community/Qwen2.5-7B-Instruct-4bit"]},
    )

    assert model == "mlx-community/Qwen2.5-7B-Instruct-4bit"


def test_server_model_keeps_explicit_cli_model() -> None:
    cfg = JarvisConfig()
    cfg.server.model = "configured-model"
    cfg.intelligence.fallback_model = "fallback-model"

    model = _resolve_server_model(
        "explicit-model",
        config=cfg,
        engine_name="multi",
        engine=_FakeEngine(["fallback-model"]),
        all_models={"multi": ["fallback-model"]},
    )

    assert model == "explicit-model"


def _invoke_serve_and_capture_engine(
    tmp_path,
    monkeypatch,
    *,
    config: JarvisConfig,
    cli_args: list[str],
    local_engine_key: str,
    local_models: list[str],
):
    """Run ``jarvis serve`` through real engine discovery and MultiEngine assembly."""
    import importlib
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch

    import pytest
    from click.testing import CliRunner

    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")

    from openjarvis.cli import cli
    from openjarvis.core.registry import EngineRegistry
    from openjarvis.engine._base import InferenceEngine
    from openjarvis.engine.litellm import LiteLLMEngine

    serve_mod = importlib.import_module("openjarvis.cli.serve")

    generate_calls: list[str] = []

    class _LocalEngine(InferenceEngine):
        engine_id = local_engine_key
        is_cloud = False

        def __init__(self, **_kwargs) -> None:
            pass

        def generate(self, messages, *, model, **kwargs):
            generate_calls.append(f"{local_engine_key}:{model}")
            return {"content": f"from {local_engine_key}", "usage": {}}

        async def stream(self, messages, *, model, **kwargs):
            yield f"from {local_engine_key}"

        def list_models(self) -> list[str]:
            return list(local_models)

        def health(self) -> bool:
            return True

    config.agent_manager.enabled = False
    config.sessions.enabled = False
    config.memory.db_path = str(tmp_path / "memory.db")
    config.telemetry.enabled = False
    config.traces.enabled = False
    config.channel.enabled = False
    config.skills.enabled = False
    config.server.host = "127.0.0.1"
    config.server.port = 8123

    EngineRegistry.register_value(local_engine_key, _LocalEngine)
    EngineRegistry.register_value("litellm", LiteLLMEngine)

    captured: dict[str, object] = {}

    def _capture_create_app(engine, model_name, *, engine_name=None, **_kwargs):
        captured["engine"] = engine
        captured["engine_name"] = engine_name
        captured["model_name"] = model_name
        return MagicMock()

    fake_litellm = MagicMock()
    monkeypatch.setattr(serve_mod, "inject_credentials", lambda: None)
    monkeypatch.setattr(serve_mod, "load_config", lambda *a, **k: config)
    monkeypatch.setattr(serve_mod, "register_builtin_models", lambda: None)
    monkeypatch.setattr(
        "openjarvis.engine._discovery._maybe_register_mining_sidecar_engine",
        lambda: None,
    )
    monkeypatch.setattr(
        "openjarvis.security.setup_security",
        lambda cfg, eng, bus: SimpleNamespace(
            engine=eng,
            audit_logger=None,
            capability_policy=None,
            rate_limiter=None,
        ),
    )
    monkeypatch.setattr(
        "openjarvis.telemetry.energy_monitor.create_energy_monitor",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(
        "openjarvis.server.app.create_app",
        _capture_create_app,
    )
    monkeypatch.setattr("openjarvis.server.daemon.run_server", lambda *a, **k: None)

    for env_var in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OPENROUTER_API_KEY",
    ):
        monkeypatch.delenv(env_var, raising=False)

    runner = CliRunner()
    with patch.dict("sys.modules", {"litellm": fake_litellm}):
        result = runner.invoke(cli, ["serve", *cli_args])

    assert result.exit_code == 0, result.output
    return captured, generate_calls, fake_litellm


def test_serve_explicit_engine_keeps_authority_over_configured_litellm_preference(
    tmp_path, monkeypatch
) -> None:
    """Explicit --engine ollama keeps ownership over LiteLLM config defaults."""
    from openjarvis.core.types import Message, Role
    from openjarvis.engine.multi import MultiEngine

    cfg = JarvisConfig()
    cfg.engine.default = "litellm"
    cfg.intelligence.preferred_engine = "litellm"
    cfg.intelligence.default_model = "qwen3.5:0.8b"

    captured, generate_calls, fake_litellm = _invoke_serve_and_capture_engine(
        tmp_path,
        monkeypatch,
        config=cfg,
        cli_args=["--engine", "ollama"],
        local_engine_key="ollama",
        local_models=["qwen3.5:0.8b"],
    )

    engine = captured["engine"]
    assert isinstance(engine, MultiEngine)
    assert engine.engine_key_for("qwen3.5:0.8b") == "ollama"

    resp = engine.generate(
        [Message(role=Role.USER, content="hi")], model="qwen3.5:0.8b"
    )
    assert resp["content"] == "from ollama"
    assert generate_calls == ["ollama:qwen3.5:0.8b"]
    assert fake_litellm.completion.call_count == 0


def test_serve_mlx_slash_model_not_advertised_by_litellm(tmp_path, monkeypatch) -> None:
    """Local MLX slash model IDs must not be advertised or owned by LiteLLM."""
    from openjarvis.engine.multi import MultiEngine

    cfg = JarvisConfig()
    cfg.engine.default = "mlx"
    cfg.intelligence.default_model = "mlx-community/local-only-model"

    captured, _generate_calls, _fake_litellm = _invoke_serve_and_capture_engine(
        tmp_path,
        monkeypatch,
        config=cfg,
        cli_args=[],
        local_engine_key="mlx",
        local_models=["mlx-community/local-only-model"],
    )

    engine = captured["engine"]
    assert isinstance(engine, MultiEngine)
    assert engine.engine_key_for("mlx-community/local-only-model") == "mlx"
    litellm_entry = next(eng for key, eng in engine._engines if key == "litellm")
    assert litellm_entry.list_models() == []


def test_serve_explicit_litellm_cli_retains_cloud_model(tmp_path, monkeypatch) -> None:
    """Explicit --engine litellm retains the selected cloud model."""
    from openjarvis.engine.multi import MultiEngine

    cfg = JarvisConfig()
    cfg.engine.default = "ollama"
    cfg.intelligence.default_model = "qwen3.5:0.8b"

    captured, _generate_calls, _fake_litellm = _invoke_serve_and_capture_engine(
        tmp_path,
        monkeypatch,
        config=cfg,
        cli_args=["--engine", "litellm", "--model", "groq/llama-3.3-70b-versatile"],
        local_engine_key="ollama",
        local_models=["qwen3.5:0.8b"],
    )

    engine = captured["engine"]
    assert isinstance(engine, MultiEngine)
    assert captured["model_name"] == "groq/llama-3.3-70b-versatile"
    assert engine.engine_key_for("groq/llama-3.3-70b-versatile") == "litellm"
    assert engine.engine_key_for("qwen3.5:0.8b") == "ollama"
