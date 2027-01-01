import asyncio
import json
import threading
import unittest
from types import SimpleNamespace

from openjarvis.agents.live_stream import (
    LiveCancelled,
    LiveRun,
    collect_stream,
    current_live,
    execute,
    supports_preview,
)
from openjarvis.agents.orchestrator import OrchestratorAgent
from openjarvis.engine._stubs import StreamChunk
from openjarvis.engine.ollama import OllamaEngine
from openjarvis.security.guardrails import GuardrailsEngine
from openjarvis.security.types import RedactionMode
from openjarvis.server.models import ChatCompletionRequest
from openjarvis.server.routes import _handle_agent_stream


class FakeOllama(OllamaEngine):
    def __init__(self, chunks):
        self.chunks = chunks
        self.buffered = 0

    async def stream_full(self, messages, **kwargs):
        for chunk in self.chunks:
            await asyncio.sleep(0.002)
            yield chunk

    def generate(self, messages, **kwargs):
        self.buffered += 1
        return {"content": "buffered answer", "usage": {}, "finish_reason": "stop"}


class LiveTests(unittest.IsolatedAsyncioTestCase):
    def live(self):
        events = []
        return LiveRun(
            asyncio.get_running_loop(),
            lambda n, d: events.append((n, d)),
            threading.Event(),
        ), events

    async def test_preview_and_final(self):
        live, events = self.live()
        engine = FakeOllama(
            [
                StreamChunk(content="Hello world! "),
                StreamChunk(content="Streaming is working."),
                StreamChunk(
                    finish_reason="stop",
                    usage={"prompt_tokens": 5, "completion_tokens": 7},
                ),
            ]
        )
        result = await collect_stream(engine, [], live)
        self.assertEqual(
            "".join(d["delta"] for n, d in events if n == "agent_preview"),
            result["content"],
        )
        self.assertGreater(len(events), 1)
        self.assertEqual(result["usage"]["completion_tokens"], 7)

    async def test_tool_call_and_reset(self):
        live, events = self.live()
        call = {"function": {"name": "Snapshot", "arguments": {}}, "id": "call_0"}
        engine = FakeOllama(
            [
                StreamChunk(content="Looking at desktop"),
                StreamChunk(tool_calls=[call]),
                StreamChunk(finish_reason="tool_calls"),
            ]
        )
        result = await collect_stream(engine, [], live)
        self.assertEqual(result["tool_calls"][0]["name"], "Snapshot")
        self.assertEqual(result["tool_calls"][0]["arguments"], "{}")
        self.assertEqual(events[-1][0], "agent_preview_reset")

    async def test_incomplete_stream(self):
        live, _ = self.live()
        with self.assertRaises(RuntimeError):
            await collect_stream(
                FakeOllama([StreamChunk(content="unfinished")]), [], live
            )

    async def test_think_marker(self):
        live, events = self.live()
        await collect_stream(
            FakeOllama(
                [
                    StreamChunk(content="<thi"),
                    StreamChunk(content="nk>hidden</think>"),
                    StreamChunk(finish_reason="stop"),
                ]
            ),
            [],
            live,
        )
        self.assertFalse(any(n == "agent_preview" for n, d in events))

    async def test_guardrails_and_cancellation(self):
        engine = FakeOllama([])
        self.assertTrue(supports_preview(engine, "qwen3.5:27b"))
        self.assertFalse(
            supports_preview(
                GuardrailsEngine(engine, mode=RedactionMode.REDACT), "qwen3.5:27b"
            )
        )
        self.assertFalse(
            supports_preview(
                GuardrailsEngine(engine, mode=RedactionMode.BLOCK), "qwen3.5:27b"
            )
        )
        self.assertFalse(supports_preview(engine, "qwen3:30b"))
        live, _ = self.live()
        live.cancelled.set()
        token = current_live.set(live)
        try:
            with self.assertRaises(LiveCancelled):
                execute(
                    SimpleNamespace(
                        execute=lambda _: self.fail("cancelled tool invoked")
                    ),
                    SimpleNamespace(name="Click"),
                )
        finally:
            current_live.reset(token)

    async def test_real_agent_route(self):
        engine = FakeOllama(
            [
                StreamChunk(content="A live answer."),
                StreamChunk(content=" Second sentence."),
                StreamChunk(
                    finish_reason="stop",
                    usage={"prompt_tokens": 3, "completion_tokens": 4},
                ),
            ]
        )
        agent = OrchestratorAgent(engine, "qwen3.5:27b", max_turns=3)
        req = ChatCompletionRequest(
            model="qwen3.5:27b",
            messages=[{"role": "user", "content": "test"}],
            stream=True,
            jarvis_live=True,
        )
        response = await _handle_agent_stream(agent, req.model, req)
        items = [x async for x in response.body_iterator]
        self.assertTrue(any("event: agent_preview\n" in x for x in items), items)
        canonical = [json.loads(x[6:]) for x in items if x.startswith("data: {")]
        self.assertEqual(
            "".join(x["choices"][0]["delta"].get("content") or "" for x in canonical),
            "A live answer. Second sentence.",
        )
        self.assertEqual(engine.buffered, 0)
        self.assertEqual(canonical[-1]["usage"]["completion_tokens"], 4)
        req.jarvis_live = False
        response = await _handle_agent_stream(agent, req.model, req)
        items = [x async for x in response.body_iterator]
        self.assertEqual(engine.buffered, 1)
        self.assertFalse(any("agent_preview" in x for x in items))


if __name__ == "__main__":
    unittest.main(verbosity=2)
