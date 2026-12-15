"""Tests for Ollama runtime option wiring (num_ctx / num_gpu)."""

from __future__ import annotations

from openjarvis.engine.ollama import (
    _default_keep_alive,
    _ollama_keep_alive,
    _ollama_request_options,
)


def test_with_explicit_runtime_kwargs() -> None:
    opts = _ollama_request_options(
        temperature=0.5,
        max_tokens=512,
        kwargs={"num_ctx": 64000, "num_gpu": 12},
    )
    assert opts["num_ctx"] == 64000
    assert opts["num_gpu"] == 12


def test_default_num_ctx_when_omitted(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setenv("JARVIS_NUM_CTX", "24576")
    opts = _ollama_request_options(
        temperature=0.7,
        max_tokens=1024,
        kwargs={},
    )
    assert opts["num_ctx"] == 24576
    assert "num_gpu" not in opts


def test_default_keep_alive(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.delenv("OLLAMA_KEEP_ALIVE", raising=False)
    assert _default_keep_alive() == "30m"
    assert _ollama_keep_alive({}) == "30m"


def test_explicit_keep_alive(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setenv("OLLAMA_KEEP_ALIVE", "10m")
    assert _default_keep_alive() == "10m"
    assert _ollama_keep_alive({"keep_alive": "5m"}) == "5m"
