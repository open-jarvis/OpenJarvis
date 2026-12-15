"""Agents stream only their own engine calls into the current reply."""

from __future__ import annotations

from openjarvis.agents.orchestrator import OrchestratorAgent
from openjarvis.core.types import ToolResult
from openjarvis.engine._stubs import InferenceEngine
from openjarvis.engine.streaming import (
    ReplyStream,
    current_engine_sink,
    stream_reply_to,
)
from openjarvis.tools._stubs import BaseTool, ToolSpec


class _FakeEngine(InferenceEngine):
    engine_id = "fake"

    def __init__(self, responses):
        self.responses = list(responses)
        self.sinks = []

    def generate(self, messages, *, model, **kwargs):
        sink = current_engine_sink()
        self.sinks.append(sink)
        response = self.responses.pop(0)
        if sink is not None and response.get("content"):
            sink(response["content"])
        return {
            "content": response.get("content", ""),
            "tool_calls": response.get("tool_calls", []),
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            "model": model,
            "finish_reason": "stop",
        }

    def stream(self, messages, *, model, **kwargs):
        raise NotImplementedError

    def list_models(self):
        return ["m"]

    def health(self):
        return True


class _EchoTool(BaseTool):
    tool_id = "echo"

    def __init__(self, engine=None):
        self._engine = engine

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="echo",
            description="Echo.",
            parameters={"type": "object", "properties": {}},
        )

    def execute(self, **params) -> ToolResult:
        if self._engine is not None:
            self._engine.generate([], model="m")
        return ToolResult(tool_name="echo", content="ok", success=True)


_CALL = {"id": "c1", "name": "echo", "arguments": "{}"}


def _agent(engine, tool=None):
    return OrchestratorAgent(engine, "m", tools=[tool or _EchoTool()])


def test_orchestrator_streams_preamble_and_answer():
    engine = _FakeEngine(
        [
            {"content": "I'll look.", "tool_calls": [_CALL]},
            {"content": "Found it."},
        ]
    )
    stream = ReplyStream(lambda t: None)
    with stream_reply_to(stream):
        result = _agent(engine).run("hi")
    assert stream.text == "I'll look.\n\nFound it."
    assert result.content == "Found it."


def test_tool_llm_calls_are_not_streamed():
    engine = _FakeEngine(
        [
            {"content": "Checking.", "tool_calls": [_CALL]},
            {"content": "tool-internal text"},
            {"content": "Done."},
        ]
    )
    # Responses are popped in call order: agent, tool, agent.
    stream = ReplyStream(lambda t: None)
    with stream_reply_to(stream):
        _agent(engine, _EchoTool(engine)).run("hi")
    assert stream.text == "Checking.\n\nDone."
    assert "tool-internal" not in stream.text


def test_without_stream_nothing_is_written():
    engine = _FakeEngine([{"content": "Hello."}])
    result = _agent(engine).run("hi")
    assert result.content == "Hello."
    assert engine.sinks == [None]


def test_warm_up_never_streams():
    engine = _FakeEngine([{"content": "x"}])
    stream = ReplyStream(lambda t: None)
    with stream_reply_to(stream):
        _agent(engine).warm_up()
    assert stream.text == ""
    assert engine.sinks == [None]
