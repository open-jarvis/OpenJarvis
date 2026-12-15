"""The agent streaming route sends text as the agent writes it.

``_handle_agent_stream`` used to send nothing until the agent had finished.
It now feeds a ``ReplyStream`` to the worker thread and forwards each piece.
"""

from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("fastapi")

from openjarvis.agents._stubs import AgentResult  # noqa: E402
from openjarvis.engine.streaming import current_reply  # noqa: E402
from openjarvis.server.models import (  # noqa: E402
    ChatCompletionRequest,
    ChatMessage,
)
from openjarvis.server.routes import _handle_agent_stream  # noqa: E402


class FakeAgent:
    _model = "test-model"

    def __init__(self, pieces, final="", fail=False):
        self.pieces = pieces
        self.final = final
        self.fail = fail

    def run(self, input_text, context=None, **kwargs):
        reply = current_reply()
        for piece in self.pieces:
            if reply is not None:
                reply.feed(piece)
        if self.fail:
            raise RuntimeError("boom")
        return AgentResult(content=self.final, turns=1)


def _collect(agent) -> list:
    req = ChatCompletionRequest(
        model="test-model",
        messages=[ChatMessage(role="user", content="hi")],
        stream=True,
    )

    async def run() -> list:
        streaming = await _handle_agent_stream(agent, "test-model", req)
        out = []
        async for raw in streaming.body_iterator:
            for line in raw.splitlines():
                if line.startswith("data: "):
                    data = line[len("data: "):]
                    out.append(data if data == "[DONE]" else json.loads(data))
        return out

    return asyncio.run(run())


def _contents(payloads) -> list[str]:
    return [
        p["choices"][0]["delta"]["content"]
        for p in payloads
        if p != "[DONE]"
        and p["choices"]
        and p["choices"][0].get("delta", {}).get("content")
    ]


def test_agent_stream_yields_pieces_before_finish():
    final = "Hello there. How are you?"
    payloads = _collect(FakeAgent(["Hello there. ", "How are you?"], final))
    finish = next(
        i for i, p in enumerate(payloads)
        if p != "[DONE]" and p["choices"][0].get("finish_reason") == "stop"
    )
    before = _contents(payloads[:finish])
    assert len(before) >= 2
    assert "".join(_contents(payloads)) == final
    assert payloads[-1] == "[DONE]"


def test_agent_stream_nonstreaming_agent_sends_final_once():
    payloads = _collect(FakeAgent([], "The answer."))
    assert _contents(payloads) == ["The answer."]


def test_agent_stream_error_after_partial_text():
    payloads = _collect(FakeAgent(["Partial. "], fail=True))
    contents = _contents(payloads)
    assert contents[0] == "Partial. "
    assert contents[-1].startswith("Sorry, an error occurred")
    assert payloads[-1] == "[DONE]"
