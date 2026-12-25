"""Tests for Ollama runtime option wiring (num_ctx / num_gpu / sampling)."""

from __future__ import annotations

import json
from typing import Any, Dict, List

import httpx
import pytest

from openjarvis.core.types import Message, Role
from openjarvis.engine.ollama import OllamaEngine, _ollama_request_options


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


def test_sampling_kwargs_use_ollama_option_names() -> None:
    opts = _ollama_request_options(
        temperature=0.7,
        max_tokens=1024,
        kwargs={
            "top_p": 0.8,
            "top_k": 20,
            "min_p": 0.05,
            "repetition_penalty": 1.2,
            "frequency_penalty": 0.3,
            "presence_penalty": 0.4,
            "stop": ["END", "STOP"],
        },
    )
    assert opts["top_p"] == 0.8
    assert opts["top_k"] == 20
    assert opts["min_p"] == 0.05
    assert opts["repeat_penalty"] == 1.2
    assert "repetition_penalty" not in opts
    assert opts["frequency_penalty"] == 0.3
    assert opts["presence_penalty"] == 0.4
    assert opts["stop"] == ["END", "STOP"]


@pytest.mark.parametrize("kwargs", [{}, {"top_p": None, "stop": None}])
def test_unset_sampling_kwargs_are_omitted(kwargs: Dict[str, Any]) -> None:
    opts = _ollama_request_options(temperature=0.7, max_tokens=1024, kwargs=kwargs)
    assert set(opts) == {"temperature", "num_predict", "num_ctx"}


def test_single_stop_string_is_sent_as_list() -> None:
    """Ollama only accepts an array for ``stop``; OpenAI also allows a string."""
    opts = _ollama_request_options(
        temperature=0.7, max_tokens=1024, kwargs={"stop": "END"}
    )
    assert opts["stop"] == ["END"]


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["generate", "stream", "stream_full"])
async def test_sampling_kwargs_reach_the_request(method: str) -> None:
    sent: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"message": {"content": "Hi"}, "done": True})

    engine = OllamaEngine(host="http://testhost:11434")
    engine._client = httpx.Client(
        base_url="http://testhost:11434", transport=httpx.MockTransport(handler)
    )
    engine._async_transport = httpx.MockTransport(handler)
    messages = [Message(role=Role.USER, content="Hi")]
    kwargs: Dict[str, Any] = {"model": "qwen3:8b", "top_p": 0.8}

    if method == "generate":
        engine.generate(messages, **kwargs)
    else:
        async for _ in getattr(engine, method)(messages, **kwargs):
            pass

    assert sent[0]["options"]["top_p"] == 0.8
