"""Tests for the generic OpenAI-compatible cloud gateway engine."""

from __future__ import annotations

import importlib

import pytest

from openjarvis.core.config import JarvisConfig
from openjarvis.core.registry import EngineRegistry
from openjarvis.engine._base import EngineConnectionError
from openjarvis.engine.gateway import GatewayEngine


def test_gateway_requires_a_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a configured endpoint the engine refuses to be constructed."""
    monkeypatch.delenv("GATEWAY_HOST", raising=False)
    with pytest.raises(EngineConnectionError):
        GatewayEngine()


def test_gateway_reads_host_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GATEWAY_HOST", "https://example.invalid/v1")
    monkeypatch.delenv("GATEWAY_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    engine = GatewayEngine()
    # The trailing /v1 is stripped: the engine appends the API prefix itself.
    assert engine._host == "https://example.invalid"
    assert engine._api_key is None


def test_gateway_reads_api_key_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GATEWAY_HOST", "https://example.invalid")
    monkeypatch.setenv("GATEWAY_API_KEY", "test-token")
    engine = GatewayEngine()
    assert engine._api_key == "test-token"


def test_gateway_is_marked_as_cloud() -> None:
    assert GatewayEngine.is_cloud is True


def test_gateway_is_registered() -> None:
    # The shared conftest clears the registries between tests, so the module
    # is reloaded to run its registration decorator again.
    importlib.reload(importlib.import_module("openjarvis.engine.gateway"))
    assert EngineRegistry.contains("gateway")


def test_gateway_host_comes_from_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GATEWAY_HOST", raising=False)
    cfg = JarvisConfig()
    cfg.engine.gateway.host = "https://config.invalid"
    importlib.reload(importlib.import_module("openjarvis.engine.gateway"))
    from openjarvis.engine._discovery import _make_engine

    engine = _make_engine("gateway", cfg)
    # The module was reloaded above, so compare by identity of the engine
    # rather than by class object.
    assert engine.engine_id == "gateway"
    assert engine._host == "https://config.invalid"
