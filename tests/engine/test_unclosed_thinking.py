"""An answer written inside a thinking block that was never closed.

After a tool result, Qwen3.5's template opens ``<think>`` and the model
sometimes writes its final answer straight into it without ``</think>``.
llama-server then returns everything as ``reasoning_content`` and an empty
``content``, so the user saw a blank reply.
"""

from __future__ import annotations

import httpx

from openjarvis.core.types import Message, Role
from openjarvis.engine.openai_compat_engines import LlamaCppEngine


def _engine(message: dict, finish_reason: str = "stop") -> LlamaCppEngine:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": message, "finish_reason": finish_reason}]},
        )

    engine = LlamaCppEngine(host="http://testhost:8080")
    engine._client.close()
    engine._client = httpx.Client(
        base_url="http://testhost:8080", transport=httpx.MockTransport(handler)
    )
    return engine


def _generate(engine: LlamaCppEngine) -> dict:
    try:
        return engine.generate(
            [Message(role=Role.USER, content="weekend?")], model="qwen3.5:9b"
        )
    finally:
        engine.close()


def test_answer_left_in_unclosed_thinking_becomes_content():
    result = _generate(
        _engine(
            {
                "role": "assistant",
                "content": "",
                "reasoning_content": "You have no events planned this weekend.",
            }
        )
    )
    assert result["content"] == "You have no events planned this weekend."


def test_real_content_is_kept_and_reasoning_ignored():
    result = _generate(
        _engine(
            {
                "role": "assistant",
                "content": "Nothing planned.",
                "reasoning_content": "The user asks about the weekend...",
            }
        )
    )
    assert result["content"] == "Nothing planned."


def test_thinking_cut_off_by_the_token_cap_is_not_shown():
    # finish_reason=length means the thought was cut off, not finished:
    # the agent's retry-with-more-room path handles that.
    result = _generate(
        _engine(
            {"role": "assistant", "content": "", "reasoning_content": "Let me"},
            finish_reason="length",
        )
    )
    assert result["content"] == ""


def test_tool_call_replies_keep_empty_content():
    result = _generate(
        _engine(
            {
                "role": "assistant",
                "content": "",
                "reasoning_content": "I should check the calendar.",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "calendar_list_events", "arguments": "{}"},
                    }
                ],
            },
            finish_reason="tool_calls",
        )
    )
    assert result["content"] == ""
    assert result["tool_calls"][0]["name"] == "calendar_list_events"
