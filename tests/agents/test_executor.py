"""Tests for AgentExecutor single-tick execution."""

from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from openjarvis.agents._stubs import AgentResult
from openjarvis.agents.errors import FatalError, RetryableError
from openjarvis.core.events import EventBus, EventType
from openjarvis.core.types import ToolResult


@pytest.fixture
def manager():
    from openjarvis.agents.manager import AgentManager

    with tempfile.TemporaryDirectory() as tmpdir:
        mgr = AgentManager(db_path=str(Path(tmpdir) / "agents.db"))
        yield mgr
        mgr.close()


@pytest.fixture
def event_bus():
    return EventBus()


@pytest.fixture
def executor(manager, event_bus):
    from openjarvis.agents.executor import AgentExecutor

    mock_system = MagicMock()
    ex = AgentExecutor(manager=manager, event_bus=event_bus)
    ex.set_system(mock_system)
    return ex


class TestExecutorBasic:
    def test_tick_passes_owner_into_request_context_and_agent_context(
        self,
        executor,
        manager,
    ):
        agent = manager.create_agent(
            name="owned",
            agent_type="simple",
            owner_id="alice",
        )
        observed = {}

        def fake_invoke(_agent):
            from openjarvis.tools.request_context import get_owner_id

            observed["owner_id"] = get_owner_id()
            observed["pending"] = manager.get_pending_messages(
                agent["id"],
                requester_id="alice",
            )
            return AgentResult(content="Owner isolated")

        manager.send_message(
            agent["id"],
            "Alice instruction",
            requester_id="alice",
            chat_id="-111",
            correlation_id="alice-correlation",
        )
        with patch.object(executor, "_invoke_agent", side_effect=fake_invoke):
            executor.execute_tick(
                agent["id"],
                requester_id="alice",
                chat_id="-111",
                correlation_id="alice-correlation",
                owner_id="alice",
            )

        assert observed["owner_id"] == "alice"
        assert observed["pending"][0]["owner_id"] == "alice"

    def test_immediate_tick_isolated_by_requester(
        self,
        executor,
        manager,
    ):
        agent = manager.create_agent(name="isolated", agent_type="simple")
        alice = manager.send_message(
            agent["id"],
            "Alice secret",
            mode="immediate",
            requester_id="alice",
            chat_id="-111",
            correlation_id="alice-correlation",
        )
        bob = manager.send_message(
            agent["id"],
            "Bob secret",
            mode="queued",
            requester_id="bob",
            chat_id="-222",
            correlation_id="bob-correlation",
        )

        observed = {}

        def fake_invoke(_agent):
            from openjarvis.tools.request_context import (
                get_chat_id,
                get_correlation_id,
                get_requester_id,
            )

            observed["requester_id"] = get_requester_id()
            observed["chat_id"] = get_chat_id()
            observed["correlation_id"] = get_correlation_id()
            observed["pending"] = manager.get_pending_messages(
                agent["id"],
                requester_id="alice",
            )
            return AgentResult(content="Alice only")

        with patch.object(executor, "_invoke_agent", side_effect=fake_invoke):
            executor.execute_tick(
                agent["id"],
                requester_id="alice",
                chat_id="-111",
                correlation_id="alice-correlation",
            )

        assert observed["requester_id"] == "alice"
        assert observed["chat_id"] == "-111"
        assert observed["correlation_id"] == "alice-correlation"
        assert [item["id"] for item in observed["pending"]] == [alice["id"]]
        bob_pending = manager.get_pending_messages(
            agent["id"],
            requester_id="bob",
        )
        assert bob_pending[0]["id"] == bob["id"]

    def test_tick_with_missing_pending_requester_fails_closed(
        self,
        executor,
        manager,
    ):
        agent = manager.create_agent(name="no-identity", agent_type="simple")
        manager.send_message(
            agent["id"],
            "No owner",
            mode="immediate",
            requester_id="",
            chat_id="",
            correlation_id="",
        )

        with patch.object(executor, "_invoke_agent") as invoke:
            executor.execute_tick(agent["id"])

        invoke.assert_not_called()
        assert manager.get_agent(agent["id"])["status"] == "error"

    def test_execute_tick_publishes_start_end_events(
        self, executor, manager, event_bus
    ):
        agent = manager.create_agent(name="test", agent_type="monitor_operative")
        events = []
        event_bus.subscribe(EventType.AGENT_TICK_START, lambda e: events.append(e))
        event_bus.subscribe(EventType.AGENT_TICK_END, lambda e: events.append(e))

        rv = AgentResult(content="result text")
        with patch.object(executor, "_invoke_agent", return_value=rv):
            executor.execute_tick(agent["id"])

        assert len(events) == 2
        assert events[0].event_type == EventType.AGENT_TICK_START
        assert events[1].event_type == EventType.AGENT_TICK_END

    def test_execute_tick_updates_run_stats(self, executor, manager):
        agent = manager.create_agent(name="test", agent_type="monitor_operative")

        rv = AgentResult(content="result text")
        with patch.object(executor, "_invoke_agent", return_value=rv):
            executor.execute_tick(agent["id"])

        updated = manager.get_agent(agent["id"])
        assert updated["total_runs"] == 1
        assert updated["status"] == "idle"

    def test_execute_tick_sets_running_then_idle(self, executor, manager):
        agent = manager.create_agent(name="test", agent_type="monitor_operative")
        statuses = []

        original_start = manager.start_tick

        def track_start(aid):
            original_start(aid)
            statuses.append(manager.get_agent(aid)["status"])

        manager.start_tick = track_start

        rv = AgentResult(content="result")
        with patch.object(executor, "_invoke_agent", return_value=rv):
            executor.execute_tick(agent["id"])

        assert statuses == ["running"]
        assert manager.get_agent(agent["id"])["status"] == "idle"

    def test_execute_tick_handles_fatal_error(self, executor, manager, event_bus):
        agent = manager.create_agent(name="test", agent_type="monitor_operative")
        errors = []
        event_bus.subscribe(EventType.AGENT_TICK_ERROR, lambda e: errors.append(e))

        with patch.object(
            executor, "_invoke_agent", side_effect=FatalError("bad config")
        ):
            executor.execute_tick(agent["id"])

        assert manager.get_agent(agent["id"])["status"] == "error"
        assert len(errors) == 1

    def test_execute_tick_retries_retryable_error(self, executor, manager):
        agent = manager.create_agent(name="test", agent_type="monitor_operative")
        call_count = 0

        def flaky_invoke(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise RetryableError("rate limit")
            return AgentResult(content="success")

        with patch.object(executor, "_invoke_agent", side_effect=flaky_invoke):
            with patch("openjarvis.agents.executor.retry_delay", return_value=0):
                executor.execute_tick(agent["id"])

        assert call_count == 3
        assert manager.get_agent(agent["id"])["status"] == "idle"

    def test_execute_tick_gives_up_after_max_retries(self, executor, manager):
        agent = manager.create_agent(name="test", agent_type="monitor_operative")

        with patch.object(
            executor, "_invoke_agent", side_effect=RetryableError("always fails")
        ):
            with patch("openjarvis.agents.executor.retry_delay", return_value=0):
                executor.execute_tick(agent["id"])

        assert manager.get_agent(agent["id"])["status"] == "error"

    def test_execute_tick_concurrency_guard(self, executor, manager):
        agent = manager.create_agent(name="test", agent_type="monitor_operative")
        manager.start_tick(agent["id"])  # Simulate already running

        # Second tick should handle the ValueError from start_tick
        rv = AgentResult(content="result")
        with patch.object(executor, "_invoke_agent", return_value=rv):
            executor.execute_tick(agent["id"])

        # Agent should still be running (first tick owns it)
        assert manager.get_agent(agent["id"])["status"] == "running"


def test_empty_turn_with_tool_result_is_not_retried() -> None:
    from openjarvis.agents.executor import _should_retry_empty_result

    result = AgentResult(
        content="  ",
        tool_results=[ToolResult(tool_name="channel_send", content="sent")],
    )

    assert _should_retry_empty_result(result) is False
    assert _should_retry_empty_result(AgentResult(content="")) is True


def test_finalize_tick_reads_agent_result_metadata(tmp_path):
    """_finalize_tick() accumulates cost/tokens from AgentResult.metadata."""
    from openjarvis.agents.executor import AgentExecutor
    from openjarvis.agents.manager import AgentManager

    mgr = AgentManager(str(tmp_path / "test.db"))
    bus = EventBus()
    executor = AgentExecutor(mgr, bus)

    agent = mgr.create_agent("budget-agent")
    mgr.start_tick(agent["id"])

    result = AgentResult(
        content="done",
        metadata={"tokens_used": 500, "cost": 0.05},
    )
    executor._finalize_tick(agent["id"], result, error=None, duration=1.0)

    updated = mgr.get_agent(agent["id"])
    assert updated["total_tokens"] == 500
    assert updated["total_cost"] == 0.05
    assert updated["stall_retries"] == 0
    mgr.close()


def test_tick_model_prefers_system_default_before_legacy_fallback() -> None:
    from openjarvis.agents.executor import _resolve_tick_model

    system = MagicMock(model="qwen3:8b")

    assert _resolve_tick_model({}, system) == "qwen3:8b"
    assert _resolve_tick_model({"model": "agent-model"}, system) == "agent-model"


def test_managed_router_receives_every_actual_engine_model() -> None:
    from openjarvis.agents.executor import _available_tick_models
    from openjarvis.learning.routing.router import (
        HeuristicRouter,
        build_routing_context,
    )

    engine = MagicMock()
    engine.list_models.return_value = [
        "qwen3:8b",
        "tiny:1b",
        "code-coder:32b",
        "qwen3:8b",
        "",
    ]

    available = _available_tick_models(engine, "qwen3:8b")
    selected = HeuristicRouter(available_models=available).select_model(
        build_routing_context("Write a Python function with tests")
    )

    assert available == ["qwen3:8b", "tiny:1b", "code-coder:32b"]
    assert selected == "code-coder:32b"
    engine.list_models.assert_called_once_with()


def test_managed_router_excludes_unavailable_fallback_model() -> None:
    from openjarvis.agents.executor import _available_tick_models

    engine = MagicMock()
    engine.list_models.return_value = ["tiny:1b", "large:32b"]

    assert _available_tick_models(engine, "missing:legacy") == [
        "tiny:1b",
        "large:32b",
    ]


def test_managed_router_retains_resolved_model_when_discovery_fails() -> None:
    from openjarvis.agents.executor import _available_tick_models

    engine = MagicMock()
    engine.list_models.side_effect = RuntimeError("offline")

    assert _available_tick_models(engine, "remote:model") == ["remote:model"]


def test_new_agent_without_model_keeps_system_default_unpinned(manager) -> None:
    agent = manager.create_agent("inherits-system-model", config={})

    assert "model" not in agent["config"]
