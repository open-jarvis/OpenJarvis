"""Tests for ApprovalStore-backed tool confirmation in managed agents (#1373)."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from openjarvis.agents.executor import AgentExecutor
from openjarvis.agents.manager import AgentManager
from openjarvis.core.events import EventBus, EventType
from openjarvis.core.registry import AgentRegistry, ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.server.tool_approval import (
    ACTION_TYPE_TOOL_CONFIRMATION,
    make_approval_confirm_callback,
)
from openjarvis.tools._stubs import BaseTool, ToolSpec
from openjarvis.tools.approval_store import (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_EXECUTED,
    STATUS_EXPIRED,
    TIER_HIGH,
    ApprovalStore,
)
from openjarvis.tools.proactive_tools import ExecutePendingActionsTool
from openjarvis.traces.store import TraceStore
from tests.agents.fake_engine import FakeEngine

try:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False


class _ConfirmProbeTool(BaseTool):
    tool_id = "confirm_probe_shell"
    calls: list[dict] = []

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description="Probe tool requiring human confirmation",
            parameters={
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
            requires_confirmation=True,
        )

    def execute(self, **params) -> ToolResult:
        type(self).calls.append(dict(params))
        return ToolResult(
            tool_name=self.tool_id,
            content=f"ran:{params.get('command', '')}",
            success=True,
        )


def _register_orchestrator_and_probe() -> None:
    from openjarvis.agents.orchestrator import OrchestratorAgent

    AgentRegistry.register_value("orchestrator", OrchestratorAgent)
    ToolRegistry.register_value(_ConfirmProbeTool.tool_id, _ConfirmProbeTool)
    _ConfirmProbeTool.calls = []


def _make_system(engine: FakeEngine) -> SimpleNamespace:
    return SimpleNamespace(
        engine=engine,
        model="test-model",
        memory_backend=None,
        channel_backend=None,
        tool_executor=None,
        tools=[],
        mcp_tools=[],
        _mcp_clients=[],
        config=None,
        session_store=None,
        capability_policy=None,
        rate_limiter=None,
    )


def _wait_for_pending(store: ApprovalStore, timeout: float = 3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pending = store.list_pending()
        if pending:
            return pending[0]
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for pending tool confirmation action")


@pytest.mark.skipif(not HAS_FASTAPI, reason="fastapi not installed")
def test_approval_callback_approve_via_api_executes_tool(tmp_path):
    import openjarvis.server.approval_routes as ar

    _register_orchestrator_and_probe()
    store = ApprovalStore(db_path=str(tmp_path / "approvals.db"))
    original_store = ar._store
    ar._store = store

    app = FastAPI()
    app.include_router(ar.router)
    client = TestClient(app)

    mgr = AgentManager(db_path=str(tmp_path / "agents.db"))
    trace_store = TraceStore(db_path=str(tmp_path / "traces.db"))
    bus = EventBus(record_history=True)
    engine = FakeEngine(
        [
            {
                "tool_calls": [
                    {
                        "id": "call-1",
                        "name": _ConfirmProbeTool.tool_id,
                        "arguments": '{"command": "pwd"}',
                    }
                ]
            },
            {"content": "Completed pwd command."},
        ]
    )

    try:
        agent = mgr.create_agent(
            "shell-agent",
            agent_type="orchestrator",
            config={
                "model": "test-model",
                "tools": [_ConfirmProbeTool.tool_id],
                "instruction": "Run pwd",
                "mcp_tools": False,
            },
        )
        cb = make_approval_confirm_callback(
            agent_id=agent["id"],
            store_factory=lambda: store,
            timeout_seconds=5.0,
            poll_interval=0.02,
        )
        executor = AgentExecutor(
            manager=mgr,
            event_bus=bus,
            system=_make_system(engine),
            trace_store=trace_store,
            confirm_callback=cb,
        )

        worker = threading.Thread(target=executor.execute_tick, args=(agent["id"],))
        worker.start()

        action = _wait_for_pending(store)
        assert action.action_type == ACTION_TYPE_TOOL_CONFIRMATION
        assert action.tier == TIER_HIGH
        assert action.payload["agent_id"] == agent["id"]
        assert _ConfirmProbeTool.tool_id in action.description

        pending_resp = client.get("/v1/approvals/pending")
        assert pending_resp.status_code == 200
        assert pending_resp.json()["count"] == 1

        approve_resp = client.post(f"/v1/approvals/{action.id}/approve")
        assert approve_resp.status_code == 200

        worker.join(timeout=5.0)
        assert not worker.is_alive()

        assert _ConfirmProbeTool.calls == [{"command": "pwd"}]
        updated = store.get_action(action.id)
        assert updated is not None and updated.status == STATUS_EXECUTED
        assert store.list_approved() == []

        traces = trace_store.list_traces(agent=agent["id"])
        assert len(traces) == 1
        assert traces[0].outcome == "success"
        assert len(traces[0].steps) >= 1
    finally:
        ar._store = original_store
        store.close()
        mgr.close()
        trace_store.close()


@pytest.mark.skipif(not HAS_FASTAPI, reason="fastapi not installed")
def test_approval_callback_deny_via_api_blocks_tool_and_marks_trace_blocked(tmp_path):
    import openjarvis.server.approval_routes as ar

    _register_orchestrator_and_probe()
    store = ApprovalStore(db_path=str(tmp_path / "approvals.db"))
    original_store = ar._store
    ar._store = store

    app = FastAPI()
    app.include_router(ar.router)
    client = TestClient(app)

    mgr = AgentManager(db_path=str(tmp_path / "agents.db"))
    trace_store = TraceStore(db_path=str(tmp_path / "traces.db"))
    bus = EventBus(record_history=True)
    engine = FakeEngine(
        [
            {
                "tool_calls": [
                    {
                        "id": "call-deny",
                        "name": _ConfirmProbeTool.tool_id,
                        "arguments": '{"command": "rm -rf /tmp/x"}',
                    }
                ]
            },
            {"content": "The user denied execution."},
        ]
    )

    try:
        agent = mgr.create_agent(
            "shell-deny-agent",
            agent_type="orchestrator",
            config={
                "model": "test-model",
                "tools": [_ConfirmProbeTool.tool_id],
                "instruction": "Run command",
                "mcp_tools": False,
            },
        )
        cb = make_approval_confirm_callback(
            agent_id=agent["id"],
            store_factory=lambda: store,
            timeout_seconds=5.0,
            poll_interval=0.02,
        )
        executor = AgentExecutor(
            manager=mgr,
            event_bus=bus,
            system=_make_system(engine),
            trace_store=trace_store,
            confirm_callback=cb,
        )

        worker = threading.Thread(target=executor.execute_tick, args=(agent["id"],))
        worker.start()

        action = _wait_for_pending(store)
        deny_resp = client.post(f"/v1/approvals/{action.id}/deny")
        assert deny_resp.status_code == 200

        worker.join(timeout=5.0)
        assert not worker.is_alive()

        assert _ConfirmProbeTool.calls == []
        updated = store.get_action(action.id)
        assert updated is not None and updated.status == STATUS_DENIED

        traces = trace_store.list_traces(agent=agent["id"])
        assert len(traces) == 1
        assert traces[0].outcome == "blocked"
        assert len(traces[0].steps) >= 1
        assert traces[0].metadata.get("blocked_tools") == [_ConfirmProbeTool.tool_id]

        tick_ends = [e for e in bus.history if e.event_type == EventType.AGENT_TICK_END]
        assert tick_ends[-1].data["status"] == "blocked"
    finally:
        ar._store = original_store
        store.close()
        mgr.close()
        trace_store.close()


def test_approval_callback_timeout_expires_and_fails_closed(tmp_path):
    store = ApprovalStore(db_path=str(tmp_path / "approvals.db"))
    try:
        cb = make_approval_confirm_callback(
            agent_id="agent-timeout",
            store_factory=lambda: store,
            timeout_seconds=0.12,
            poll_interval=0.02,
        )
        assert cb("Allow shell_exec?") is False
        assert store.list_pending() == []
        row = store._conn.execute(
            "SELECT status FROM pending_actions WHERE action_type = ?",
            (ACTION_TYPE_TOOL_CONFIRMATION,),
        ).fetchone()
        assert row is not None and row[0] == STATUS_EXPIRED
    finally:
        store.close()


def test_approval_callback_storage_error_fails_closed():
    def _broken_store():
        raise RuntimeError("sqlite unavailable")

    cb = make_approval_confirm_callback(
        agent_id="agent-err",
        store_factory=_broken_store,
        timeout_seconds=1.0,
    )
    assert cb("Allow shell_exec?") is False


def test_missing_callback_stays_fail_closed_and_records_blocked_trace(tmp_path):
    _register_orchestrator_and_probe()
    mgr = AgentManager(db_path=str(tmp_path / "agents.db"))
    trace_store = TraceStore(db_path=str(tmp_path / "traces.db"))
    engine = FakeEngine(
        [
            {
                "tool_calls": [
                    {
                        "id": "call-no-cb",
                        "name": _ConfirmProbeTool.tool_id,
                        "arguments": '{"command": "pwd"}',
                    }
                ]
            },
            {"content": "Tool required confirmation."},
        ]
    )

    try:
        agent = mgr.create_agent(
            "no-cb-agent",
            agent_type="orchestrator",
            config={
                "model": "test-model",
                "tools": [_ConfirmProbeTool.tool_id],
                "instruction": "Run pwd",
                "mcp_tools": False,
            },
        )
        executor = AgentExecutor(
            manager=mgr,
            event_bus=EventBus(),
            system=_make_system(engine),
            trace_store=trace_store,
        )
        executor.execute_tick(agent["id"])

        assert _ConfirmProbeTool.calls == []
        traces = trace_store.list_traces(agent=agent["id"])
        assert len(traces) == 1
        assert traces[0].outcome == "blocked"
        assert len(traces[0].steps) == 1
        assert "requires confirmation" in traces[0].steps[0].output["result"]
    finally:
        mgr.close()
        trace_store.close()


def test_executor_confirm_callback_factory_propagates_per_agent_id(tmp_path):
    _register_orchestrator_and_probe()
    mgr = AgentManager(db_path=str(tmp_path / "agents.db"))
    seen_agent_ids: list[str] = []
    seen_prompts: list[str] = []

    def _factory(aid: str):
        seen_agent_ids.append(aid)

        def _cb(prompt: str) -> bool:
            seen_prompts.append(prompt)
            return True

        return _cb

    engine = FakeEngine(
        [
            {
                "tool_calls": [
                    {
                        "id": "call-sched",
                        "name": _ConfirmProbeTool.tool_id,
                        "arguments": '{"command": "ls"}',
                    }
                ]
            },
            {"content": "Done."},
        ]
    )

    try:
        agent = mgr.create_agent(
            "sched-agent",
            agent_type="orchestrator",
            config={
                "model": "test-model",
                "tools": [_ConfirmProbeTool.tool_id],
                "instruction": "Run ls",
                "mcp_tools": False,
            },
        )
        executor = AgentExecutor(
            manager=mgr,
            event_bus=EventBus(),
            system=_make_system(engine),
            confirm_callback_factory=_factory,
        )
        executor.execute_tick(agent["id"])

        assert seen_agent_ids == [agent["id"]]
        assert len(seen_prompts) == 1
        assert _ConfirmProbeTool.calls == [{"command": "ls"}]
    finally:
        mgr.close()


def test_proactive_execute_approved_skips_tool_confirmation_actions(tmp_path):
    store = ApprovalStore(db_path=str(tmp_path / "approvals.db"))
    try:
        action = store.queue_action(
            action_type=ACTION_TYPE_TOOL_CONFIRMATION,
            description="Allow shell_exec?",
            payload={"agent_id": "a1"},
            permission_key="tool_confirmation:a1",
            tier=TIER_HIGH,
        )
        store.update_status(action.id, STATUS_APPROVED)

        executed_ids: list[str] = []
        tool = ExecutePendingActionsTool(
            store=store,
            executor_fn=lambda a: (executed_ids.append(a.id) or True, "ok"),
        )
        res = tool.execute()
        assert res.success is True
        assert executed_ids == []
        # Still untouched for the waiting tool_approval callback to consume
        assert store.get_action(action.id).status == STATUS_APPROVED
    finally:
        store.close()


@pytest.mark.skipif(not HAS_FASTAPI, reason="fastapi not installed")
@pytest.mark.parametrize("route_kind", ["run", "immediate"])
def test_managed_routes_wire_approval_confirm_callback(
    tmp_path, monkeypatch, route_kind
):
    from openjarvis.agents import executor as executor_module
    from openjarvis.server.agent_manager_routes import create_agent_manager_router

    mgr = AgentManager(db_path=str(tmp_path / "agents.db"))
    app = FastAPI()
    for router in create_agent_manager_router(mgr):
        app.include_router(router)
    app.state.engine = MagicMock()
    app.state.model = "test-model"
    app.state.config = None
    client = TestClient(app)

    captured_kwargs: list[dict] = []

    class _CapturingExecutor:
        def __init__(self, **kwargs):
            captured_kwargs.append(kwargs)

        def set_system(self, system):
            pass

        def execute_tick(self, *args, **kwargs):
            pass

    monkeypatch.setattr(executor_module, "AgentExecutor", _CapturingExecutor)
    monkeypatch.setattr(
        "openjarvis.server.agent_manager_routes._start_managed_worker",
        lambda state, target, **kwargs: target(),
    )

    try:
        agent = mgr.create_agent(name=f"approval-{route_kind}", agent_type="simple")
        if route_kind == "run":
            resp = client.post(f"/v1/managed-agents/{agent['id']}/run")
        else:
            resp = client.post(
                f"/v1/managed-agents/{agent['id']}/messages",
                json={"content": "run pwd", "mode": "immediate", "stream": False},
            )
        assert resp.status_code == 200
        assert len(captured_kwargs) == 1
        cb = captured_kwargs[0].get("confirm_callback")
        assert callable(cb)
    finally:
        mgr.close()
