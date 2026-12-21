"""Tests for MonitorOperativeAgent."""

from unittest.mock import MagicMock

from openjarvis.agents.monitor_operative import MonitorOperativeAgent
from openjarvis.core.registry import AgentRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec


def _make_engine(content: str = "Hello") -> MagicMock:
    engine = MagicMock()
    engine.engine_id = "mock"
    engine.generate.return_value = {
        "content": content,
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        "model": "test-model",
        "finish_reason": "stop",
    }
    return engine


class TestMonitorOperativeAgent:
    def test_registration(self) -> None:
        # Import triggers registration; re-register after autouse fixture
        # clears the registry (same pattern as test_monitor.py)
        import openjarvis.agents.monitor_operative  # noqa: F401

        if not AgentRegistry.contains("monitor_operative"):
            AgentRegistry.register_value("monitor_operative", MonitorOperativeAgent)
        assert AgentRegistry.contains("monitor_operative")
        cls = AgentRegistry.get("monitor_operative")
        assert cls is MonitorOperativeAgent

    def test_instantiation(self) -> None:
        engine = _make_engine()
        agent = MonitorOperativeAgent(engine, "test-model")
        assert agent.agent_id == "monitor_operative"
        assert agent.accepts_tools is True

    def test_default_strategies(self) -> None:
        engine = _make_engine()
        agent = MonitorOperativeAgent(engine, "test-model")
        assert agent._memory_extraction == "causality_graph"
        assert agent._observation_compression == "summarize"
        assert agent._retrieval_strategy == "hybrid_with_self_eval"
        assert agent._task_decomposition == "phased"

    def test_custom_strategies(self) -> None:
        engine = _make_engine()
        agent = MonitorOperativeAgent(
            engine,
            "test-model",
            memory_extraction="scratchpad",
            observation_compression="none",
            retrieval_strategy="keyword",
            task_decomposition="monolithic",
        )
        assert agent._memory_extraction == "scratchpad"
        assert agent._observation_compression == "none"

    def test_simple_run(self) -> None:
        engine = _make_engine("The answer is 42.")
        agent = MonitorOperativeAgent(engine, "test-model")
        result = agent.run("What is the answer?")
        assert result.content == "The answer is 42."
        assert result.turns >= 1

    def test_tool_receives_remaining_request_deadline(self) -> None:
        class FastTool(BaseTool):
            tool_id = "fast_tool"

            @property
            def spec(self) -> ToolSpec:
                return ToolSpec(
                    name="fast_tool",
                    description="Fast test tool",
                    timeout_seconds=10,
                )

            def execute(self, **params) -> ToolResult:
                return ToolResult(
                    tool_name="fast_tool",
                    content="done",
                    success=True,
                )

        engine = MagicMock()
        engine.engine_id = "mock"
        engine.generate.side_effect = [
            {
                "content": "",
                "tool_calls": [
                    {
                        "id": "call-1",
                        "name": "fast_tool",
                        "arguments": "{}",
                    }
                ],
            },
            {"content": "Finished."},
        ]
        agent = MonitorOperativeAgent(
            engine,
            "test-model",
            tools=[FastTool()],
        )
        wrapped_execute = MagicMock(wraps=agent._executor.execute)
        agent._executor.execute = wrapped_execute

        result = agent.run("Run it.", timeout=5.0)

        assert result.content == "Finished."
        assert wrapped_execute.call_count >= 1
        override = wrapped_execute.call_args_list[0].kwargs.get("timeout_override")
        assert override is not None
        assert 0 < override <= 5.0

    def test_blank_result_does_not_replace_persisted_state(self) -> None:
        memory = MagicMock()
        agent = MonitorOperativeAgent(
            _make_engine(),
            "test-model",
            operator_id="watcher",
            memory_backend=memory,
        )

        agent._auto_persist_state(" \n\t")

        memory.store.assert_not_called()

    def test_explicit_interactive_store_persists_state(self) -> None:
        from openjarvis.tools.request_context import request_context

        memory = MagicMock()
        agent = MonitorOperativeAgent(
            _make_engine("remembered result"),
            "test-model",
            operator_id="watcher",
            memory_backend=memory,
        )

        with request_context(
            requester_id="rest:local",
            lane="interactive",
            explicit_memory_write=True,
            explicit_memory_action="store",
        ):
            agent._auto_persist_state("remembered result")

        memory.store.assert_called_once()

    def test_implicit_interactive_lane_does_not_persist_findings(self) -> None:
        from openjarvis.tools.request_context import request_context

        memory = MagicMock()
        agent = MonitorOperativeAgent(
            _make_engine("ordinary result"),
            "test-model",
            operator_id="watcher",
            memory_backend=memory,
        )

        with request_context(
            requester_id="rest:local",
            lane="interactive",
            explicit_memory_write=False,
            explicit_memory_action="",
        ):
            agent._auto_persist_state("ordinary result")
            agent._extract_and_store(
                "tool",
                "ordinary tool output",
            )

        memory.store.assert_not_called()

    def test_scheduled_lane_does_not_persist_state(self) -> None:
        from openjarvis.tools.request_context import request_context

        memory = MagicMock()
        agent = MonitorOperativeAgent(
            _make_engine("scheduled result"),
            "test-model",
            operator_id="watcher",
            memory_backend=memory,
        )

        with request_context(
            requester_id="rest:local",
            lane="scheduled",
        ):
            agent._auto_persist_state("scheduled result")
            agent._extract_and_store(
                "tool",
                "scheduled tool output",
            )

        memory.store.assert_not_called()
