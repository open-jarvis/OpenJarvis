"""Streaming ``generate`` for OpenAI-compatible engines (reply sink)."""

from __future__ import annotations

import json
from typing import Iterator

import httpx
import pytest

from openjarvis.core.registry import EngineRegistry
from openjarvis.core.types import Message, Role
from openjarvis.engine.openai_compat_engines import VLLMEngine
from openjarvis.engine.streaming import engine_text_sink

_MSGS = [Message(role=Role.USER, content="Hello")]


def _chunk(delta: dict, finish: str | None = None) -> str:
    body = {"choices": [{"index": 0, "finish_reason": finish, "delta": delta}]}
    return "data: " + json.dumps(body)


def _usage(completion: int = 98, prompt: int = 275) -> str:
    body = {
        "choices": [],
        "model": "qwen3.5:9b",
        "usage": {
            "completion_tokens": completion,
            "prompt_tokens": prompt,
            "total_tokens": completion + prompt,
        },
    }
    return "data: " + json.dumps(body)


def _install(engine: VLLMEngine, lines: list[str], seen: list | None = None) -> None:
    body = "\n\n".join(lines) + "\n\n"

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(json.loads(request.content))
        return httpx.Response(
            200, text=body, headers={"content-type": "text/event-stream"}
        )

    engine._client.close()
    engine._client = httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://testhost:8000"
    )


@pytest.fixture()
def engine() -> Iterator[VLLMEngine]:
    EngineRegistry.register_value("vllm", VLLMEngine)
    eng = VLLMEngine(host="http://testhost:8000")
    yield eng
    eng._client.close()


def _run(engine: VLLMEngine, **kwargs):
    sunk: list[str] = []
    with engine_text_sink(sunk.append):
        result = engine.generate(_MSGS, model="m", **kwargs)
    return result, sunk


def test_stream_emits_content_deltas_in_order(engine: VLLMEngine) -> None:
    seen: list = []
    _install(
        engine,
        [
            _chunk({"role": "assistant", "content": None}),
            _chunk({"content": "Hel"}),
            _chunk({"content": "lo"}),
            _chunk({}, "stop"),
            _usage(2, 10),
            "data: [DONE]",
        ],
        seen,
    )
    result, sunk = _run(engine)
    assert sunk == ["Hel", "lo"]
    assert result["content"] == "Hello"
    assert result["finish_reason"] == "stop"
    assert seen[0]["stream"] is True
    assert seen[0]["stream_options"] == {"include_usage": True}


def test_stream_assembles_tool_calls(engine: VLLMEngine) -> None:
    _install(
        engine,
        [
            _chunk({"role": "assistant", "content": None}),
            _chunk({"reasoning_content": "list files"}),
            _chunk(
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "c1",
                            "type": "function",
                            "function": {"name": "files_list", "arguments": '{"path":'},
                        }
                    ]
                }
            ),
            _chunk(
                {"tool_calls": [{"index": 0, "function": {"arguments": ' "~"}'}}]}
            ),
            _chunk({}, "tool_calls"),
            _usage(),
            "data: [DONE]",
        ],
    )
    result, sunk = _run(engine)
    assert result["tool_calls"] == [
        {"id": "c1", "name": "files_list", "arguments": '{"path": "~"}'}
    ]
    assert result["finish_reason"] == "tool_calls"
    assert result["content"] == ""
    assert sunk == []


def test_stream_reasoning_only_answer_not_emitted_but_returned(
    engine: VLLMEngine,
) -> None:
    _install(
        engine,
        [
            _chunk({"reasoning_content": "The answer"}),
            _chunk({"reasoning_content": " is 4."}),
            _chunk({}, "stop"),
            _usage(),
            "data: [DONE]",
        ],
    )
    result, sunk = _run(engine)
    assert sunk == []
    assert result["content"] == "The answer is 4."


def test_stream_length_cut_reasoning_stays_empty(engine: VLLMEngine) -> None:
    _install(
        engine,
        [
            _chunk({"reasoning_content": "The user wants"}),
            _chunk({}, "length"),
            _usage(),
            "data: [DONE]",
        ],
    )
    result, sunk = _run(engine)
    assert sunk == []
    assert result["content"] == ""
    assert result["finish_reason"] == "length"


def test_stream_usage_from_final_chunk(engine: VLLMEngine) -> None:
    _install(
        engine,
        [_chunk({"content": "Hi"}), _chunk({}, "stop"), _usage(98, 275)],
    )
    result, _ = _run(engine)
    assert result["usage"]["completion_tokens"] == 98
    assert result["usage"]["prompt_tokens"] == 275
    assert result["usage"]["total_tokens"] == 373
    assert result["model"] == "qwen3.5:9b"


def test_stream_missing_usage_defaults(engine: VLLMEngine) -> None:
    _install(engine, [_chunk({"content": "Hi"}), _chunk({}, "stop")])
    result, _ = _run(engine)
    assert result["usage"]["completion_tokens"] == 0
    assert result["usage"]["prompt_tokens"] > 0


def test_stream_sink_error_propagates(engine: VLLMEngine) -> None:
    _install(engine, [_chunk({"content": "Hi"}), _chunk({}, "stop")])

    def boom(_text: str) -> None:
        raise RuntimeError("sink broke")

    with engine_text_sink(boom), pytest.raises(RuntimeError, match="sink broke"):
        engine.generate(_MSGS, model="m")


def test_stream_400_with_tools_retries_without_tools(engine: VLLMEngine) -> None:
    seen: list = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        seen.append(payload)
        if "tools" in payload:
            return httpx.Response(400, text="no tools")
        return httpx.Response(
            200, text=_chunk({"content": "ok"}) + "\n\n" + _chunk({}, "stop") + "\n\n"
        )

    engine._client.close()
    engine._client = httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://testhost:8000"
    )
    result, sunk = _run(engine, tools=[{"type": "function", "function": {}}])
    assert len(seen) == 2 and "tools" not in seen[1]
    assert result["content"] == "ok"
    assert sunk == ["ok"]


def test_stream_http_error_maps_to_connection_error(engine: VLLMEngine) -> None:
    from openjarvis.engine._base import EngineConnectionError

    engine._client.close()
    engine._client = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(500, text="bad")),
        base_url="http://testhost:8000",
    )
    with engine_text_sink(lambda t: None), pytest.raises(
        EngineConnectionError, match="HTTP 500: bad"
    ):
        engine.generate(_MSGS, model="m")


def test_no_sink_uses_non_streaming_request(engine: VLLMEngine) -> None:
    seen: list = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    engine._client.close()
    engine._client = httpx.Client(
        transport=httpx.MockTransport(handler), base_url="http://testhost:8000"
    )
    result = engine.generate(_MSGS, model="m")
    assert seen[0]["stream"] is False
    assert "stream_options" not in seen[0]
    assert result["content"] == "ok"
