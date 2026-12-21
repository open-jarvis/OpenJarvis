"""Tests for DeepResearchAgent -- multi-hop retrieval with citations."""

from __future__ import annotations

import json
import time
from unittest.mock import MagicMock

import pytest

from openjarvis.agents._stubs import AgentResult
from openjarvis.agents.deep_research import DeepResearchAgent
from openjarvis.connectors.store import KnowledgeStore
from openjarvis.core.registry import AgentRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec
from openjarvis.tools.knowledge_search import KnowledgeSearchTool

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_engine():
    engine = MagicMock()
    engine.engine_id = "mock"
    engine.health.return_value = True
    return engine


@pytest.fixture
def store(tmp_path):
    s = KnowledgeStore(db_path=str(tmp_path / "dr_test.db"))
    s.store(
        content="Kubernetes migration proposed by Sarah",
        source="slack",
        doc_type="message",
        author="sarah",
        metadata={"_openjarvis_namespace": "rest:local"},
    )
    s.store(
        content="Cost analysis shows 40% increase",
        source="gdrive",
        doc_type="document",
        author="sarah",
        metadata={"_openjarvis_namespace": "rest:local"},
    )
    s.store(
        content="Migration approved March 8",
        source="gmail",
        doc_type="email",
        author="mike",
        metadata={"_openjarvis_namespace": "rest:local"},
    )
    return s


@pytest.fixture(autouse=True)
def _local_requester_context():
    from openjarvis.tools.request_context import request_context

    with request_context(
        requester_id="rest:local",
        chat_id="rest:rest:local",
        correlation_id="test-correlation",
    ):
        yield


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_engine_response(content, tool_calls=None):
    result = {
        "content": content,
        "usage": {
            "prompt_tokens": 50,
            "completion_tokens": 50,
            "total_tokens": 100,
        },
        "model": "test-model",
        "finish_reason": "stop",
    }
    if tool_calls:
        result["tool_calls"] = tool_calls
        result["finish_reason"] = "tool_calls"
    return result


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_agent_registration():
    """DeepResearchAgent registers under 'deep_research'."""
    AgentRegistry.register_value("deep_research", DeepResearchAgent)
    assert AgentRegistry.contains("deep_research")


def test_agent_produces_result(mock_engine, store):
    """Engine returns final answer directly -- verify AgentResult has content."""
    mock_engine.generate.return_value = _make_engine_response(
        "Based on my research, the Kubernetes migration was approved."
    )
    ks_tool = KnowledgeSearchTool(store=store)
    agent = DeepResearchAgent(mock_engine, "test-model", tools=[ks_tool])
    result = agent.run("What happened with the Kubernetes migration?")
    assert isinstance(result, AgentResult)
    assert "migration" in result.content.lower() or "Kubernetes" in result.content
    assert result.turns == 1
    assert result.tool_results == []


def test_agent_uses_knowledge_search(mock_engine, store):
    """Engine returns tool_call first, then final answer; verify tool was called."""
    tool_call_response = _make_engine_response(
        "",
        tool_calls=[
            {
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": "knowledge_search",
                    "arguments": json.dumps({"query": "Kubernetes migration"}),
                },
            }
        ],
    )
    final_response = _make_engine_response(
        "The Kubernetes migration was proposed by Sarah and approved by Mike."
    )
    mock_engine.generate.side_effect = [tool_call_response, final_response]

    ks_tool = KnowledgeSearchTool(store=store)
    agent = DeepResearchAgent(mock_engine, "test-model", tools=[ks_tool])
    result = agent.run("Tell me about the Kubernetes migration")

    assert result.turns == 2
    assert len(result.tool_results) == 1
    assert result.tool_results[0].tool_name == "knowledge_search"
    assert result.tool_results[0].success is True
    assert "migration" in result.content.lower() or "Kubernetes" in result.content


def test_agent_composes_outer_execution_deadline(mock_engine, store):
    from openjarvis.tools.request_context import execution_deadline

    agent = DeepResearchAgent(
        mock_engine,
        "test-model",
        tools=[KnowledgeSearchTool(store=store)],
    )
    with execution_deadline(0.01):
        result = agent.run(
            "Keep researching",
            timeout=5.0,
        )

    assert result.metadata.get("timed_out") is True


def test_agent_composes_nested_remaining_execution_deadline(mock_engine, store):
    from openjarvis.tools.request_context import execution_deadline

    mock_engine.generate.return_value = _make_engine_response(
        "The Kubernetes migration was approved."
    )
    agent = DeepResearchAgent(
        mock_engine,
        "test-model",
        tools=[KnowledgeSearchTool(store=store)],
    )

    with execution_deadline(1.2):
        with execution_deadline(1.1):
            result = agent.run(
                "Keep researching",
                timeout=5.0,
            )

    assert "migration" in result.content.lower()
    call_kwargs = mock_engine.generate.call_args.kwargs
    assert call_kwargs["timeout"] is not None
    assert call_kwargs["timeout"] <= 1.1


def test_agent_honors_overall_timeout_before_tool_execution(mock_engine, store):
    def slow_tool_response(*args, **kwargs):
        time.sleep(0.02)
        return _make_engine_response(
            "",
            tool_calls=[
                {
                    "id": "call_timeout",
                    "type": "function",
                    "function": {
                        "name": "knowledge_search",
                        "arguments": json.dumps({"query": "Kubernetes migration"}),
                    },
                }
            ],
        )

    mock_engine.generate.side_effect = slow_tool_response
    ks_tool = KnowledgeSearchTool(store=store)
    agent = DeepResearchAgent(mock_engine, "test-model", tools=[ks_tool])

    result = agent.run(
        "Keep researching until the deadline",
        timeout=0.01,
    )

    assert result.metadata.get("timed_out") is True
    assert result.tool_results == []
    assert "finish" in result.content.lower() or "סיים" in result.content


def test_agent_honors_overall_timeout_during_tool_execution(mock_engine):
    class SlowTool(BaseTool):
        tool_id = "slow_tool"

        @property
        def spec(self) -> ToolSpec:
            return ToolSpec(
                name="slow_tool",
                description="Slow test tool",
                timeout_seconds=1.0,
            )

        def execute(self, **params):
            time.sleep(5.0)
            return ToolResult(
                tool_name="slow_tool",
                content="too late",
                success=True,
            )

    mock_engine.generate.return_value = _make_engine_response(
        "",
        tool_calls=[
            {
                "id": "call_slow",
                "type": "function",
                "function": {
                    "name": "slow_tool",
                    "arguments": "{}",
                },
            }
        ],
    )
    agent = DeepResearchAgent(
        mock_engine,
        "test-model",
        tools=[SlowTool()],
    )

    result = agent.run(
        "Run the slow tool",
        timeout=0.05,
    )

    assert result.metadata.get("timed_out") is True


def test_agent_cooperative_tool_stops_when_cancel_event_is_set(mock_engine):
    side_effect_count = 0

    class CooperativeTool(BaseTool):
        tool_id = "cooperative_tool"

        @property
        def spec(self) -> ToolSpec:
            return ToolSpec(
                name="cooperative_tool",
                description="Cooperative cancellation test tool",
                timeout_seconds=1.0,
            )

        def execute(self, **params):
            nonlocal side_effect_count
            del params
            from openjarvis.tools.request_context import get_tool_cancel_event

            while True:
                cancel_event = get_tool_cancel_event()
                if cancel_event is not None and cancel_event.is_set():
                    break
                side_effect_count += 1
                time.sleep(0.005)
                if cancel_event is not None and cancel_event.is_set():
                    break

            return ToolResult(
                tool_name="cooperative_tool",
                content="cancelled",
                success=True,
            )

    mock_engine.generate.return_value = _make_engine_response(
        "",
        tool_calls=[
            {
                "id": "call_cooperative",
                "type": "function",
                "function": {
                    "name": "cooperative_tool",
                    "arguments": "{}",
                },
            }
        ],
    )
    agent = DeepResearchAgent(
        mock_engine,
        "test-model",
        tools=[CooperativeTool()],
    )

    result = agent.run(
        "Run the cooperative tool",
        timeout=1.05,
    )

    assert result.metadata.get("timed_out") is True
    assert side_effect_count > 0


def test_agent_respects_max_turns(mock_engine, store):
    """Engine always returns tool_calls; verify turns <= max_turns."""
    always_search = _make_engine_response(
        "",
        tool_calls=[
            {
                "id": "call_loop",
                "type": "function",
                "function": {
                    "name": "knowledge_search",
                    "arguments": json.dumps({"query": "migration"}),
                },
            }
        ],
    )
    mock_engine.generate.return_value = always_search

    ks_tool = KnowledgeSearchTool(store=store)
    agent = DeepResearchAgent(mock_engine, "test-model", tools=[ks_tool], max_turns=3)
    result = agent.run("Keep searching forever")

    assert result.turns == 3
    assert result.metadata.get("max_turns_exceeded") is True
    assert len(result.tool_results) == 3


def test_agent_system_prompt_mentions_research(mock_engine, store):
    """System message contains 'research' and 'source'."""
    mock_engine.generate.return_value = _make_engine_response("Done.")

    ks_tool = KnowledgeSearchTool(store=store)
    agent = DeepResearchAgent(mock_engine, "test-model", tools=[ks_tool])
    agent.run("test")

    call_args = mock_engine.generate.call_args
    messages = call_args[0][0]
    system_msg = messages[0]
    assert system_msg.role.value == "system"
    assert "research" in system_msg.content.lower()
    assert "source" in system_msg.content.lower()


def test_agent_prompt_persona_is_isolated_across_requester_contexts(
    mock_engine,
    tmp_path,
):
    from openjarvis.core.config import MemoryFilesConfig
    from openjarvis.prompt.builder import SystemPromptBuilder
    from openjarvis.tools.request_context import request_context

    soul = tmp_path / "SOUL.md"
    memory = tmp_path / "MEMORY.md"
    user = tmp_path / "USER.md"
    soul.write_text("public research soul", encoding="utf-8")
    memory.write_text("PRIVATE RESEARCH MEMORY", encoding="utf-8")
    user.write_text("PRIVATE RESEARCH PROFILE", encoding="utf-8")

    prompt_builder = SystemPromptBuilder(
        agent_template="Research agent",
        memory_files_config=MemoryFilesConfig(
            soul_path=str(soul),
            memory_path=str(memory),
            user_path=str(user),
        ),
        include_private_persona=True,
    )
    mock_engine.generate.return_value = _make_engine_response("Done.")
    agent = DeepResearchAgent(
        mock_engine,
        "test-model",
        tools=[],
        prompt_builder=prompt_builder,
    )

    agent.run("Local research")
    with request_context(
        requester_id="telegram:user:alice",
        chat_id="-222",
        lane="interactive",
    ):
        agent.run("Alice research")
    with request_context(
        requester_id="household:shared",
        owner_id="rest:local",
        shared_namespace="household:shared",
        lane="interactive",
    ):
        agent.run("Household research")
    with request_context(
        requester_id="rest:local",
        lane="scheduled",
    ):
        agent.run("Scheduled research")

    prompts = [call.args[0][0].content for call in mock_engine.generate.call_args_list]
    assert "PRIVATE RESEARCH MEMORY" in prompts[0]
    assert "PRIVATE RESEARCH PROFILE" in prompts[0]
    for prompt in prompts[1:]:
        assert "PRIVATE RESEARCH MEMORY" not in prompt
        assert "PRIVATE RESEARCH PROFILE" not in prompt


def test_agent_defaults():
    """Verify agent_id, default max_turns, temperature, max_tokens."""
    assert DeepResearchAgent.agent_id == "deep_research"
    assert DeepResearchAgent._default_max_turns == 8
    assert DeepResearchAgent._default_temperature == 0.3
    assert DeepResearchAgent._default_max_tokens == 4096
