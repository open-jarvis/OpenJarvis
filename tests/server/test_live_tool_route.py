import asyncio

from openjarvis.agents.orchestrator import OrchestratorAgent
from openjarvis.core.types import ToolResult
from openjarvis.engine._stubs import StreamChunk
from openjarvis.engine.ollama import OllamaEngine
from openjarvis.server.models import ChatCompletionRequest
from openjarvis.server.routes import _handle_agent_stream
from openjarvis.tools._stubs import BaseTool, ToolSpec


class Dummy(BaseTool):
    tool_id = "dummy_readonly"
    calls = 0

    @property
    def spec(self):
        return ToolSpec(
            name=self.tool_id,
            description="Test only",
            parameters={"type": "object", "properties": {}},
        )

    def execute(self, **params):
        self.calls += 1
        return ToolResult(tool_name=self.tool_id, content="test result", success=True)


class Engine(OllamaEngine):
    def __init__(self):
        self.calls = 0

    async def stream_full(self, messages, **kwargs):
        self.calls += 1
        if self.calls == 1:
            yield StreamChunk(
                tool_calls=[{"function": {"name": "dummy_readonly", "arguments": "{}"}}]
            )
            yield StreamChunk(finish_reason="tool_calls")
        else:
            yield StreamChunk(content="Test successful.")
            yield StreamChunk(finish_reason="stop")


async def main():
    tool = Dummy()
    agent = OrchestratorAgent(Engine(), "qwen3.5:27b", tools=[tool], max_turns=3)
    req = ChatCompletionRequest(
        model="qwen3.5:27b",
        messages=[{"role": "user", "content": "test"}],
        stream=True,
        jarvis_live=True,
    )
    r = await _handle_agent_stream(agent, req.model, req)
    events = [x async for x in r.body_iterator]
    assert tool.calls == 1, events
    assert any("event: tool_call_start" in x for x in events), events
    assert any(
        "event: tool_call_end" in x and '"success": true' in x for x in events
    ), events
    assert any("Test successful." in x for x in events), events
    print(
        "Real orchestrator + dummy read-only tool: "
        "start/end, execution and final response passed"
    )


def test_tool_route():
    asyncio.run(main())
