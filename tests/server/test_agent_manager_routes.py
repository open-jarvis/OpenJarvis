"""Tests for Agent Manager API routes."""

from __future__ import annotations

import json
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from openjarvis.agents.manager import AgentManager


@pytest.fixture
def manager():
    with tempfile.TemporaryDirectory() as tmpdir:
        mgr = AgentManager(db_path=str(Path(tmpdir) / "agents.db"))
        yield mgr
        mgr.close()


@pytest.mark.parametrize(
    ("raw_timeout", "expected"),
    [
        (30.0, 30.0),
        (120.0, 120.0),
        (600.0, 120.0),
        (0.0, 120.0),
        (-1.0, 120.0),
        (float("nan"), 120.0),
        (float("inf"), 120.0),
        ("invalid", 120.0),
        (True, 120.0),
        (False, 120.0),
    ],
)
def test_managed_agent_timeout_is_bounded(raw_timeout, expected):
    from openjarvis.server.agent_manager_routes import _managed_agent_timeout

    assert _managed_agent_timeout(raw_timeout) == expected


@pytest.mark.parametrize(
    ("config_value", "expected"),
    [
        (600.0, 120.0),
        ("invalid", 120.0),
        (-1.0, 120.0),
        (True, 120.0),
        (False, 120.0),
        ({"seconds": 30}, 120.0),
        ([30], 120.0),
    ],
)
def test_managed_agent_config_timeout_resolves_to_120(config_value, expected):
    from openjarvis.server.agent_manager_routes import (
        _managed_agent_timeout_for_agent,
    )

    assert (
        _managed_agent_timeout_for_agent({"config": {"timeout": config_value}})
        == expected
    )


@pytest.mark.parametrize(
    "agent_record",
    [
        {"config": None},
        {"config": "not-a-mapping"},
        {"config": ["not", "a", "mapping"]},
        {"config": 42},
        {"config": {"timeout": True}},
        {"config": {"timeout": False}},
        {"config": {"timeout": {"seconds": 30}}},
        {"config": {"timeout_seconds": {"seconds": 30}}},
        SimpleNamespace(config=[]),
        SimpleNamespace(config={"timeout": True}),
    ],
)
def test_managed_agent_malformed_config_defaults_to_120(agent_record):
    from openjarvis.server.agent_manager_routes import (
        _managed_agent_timeout_for_agent,
    )

    assert _managed_agent_timeout_for_agent(agent_record) == 120.0


def test_managed_agent_remaining_budget_is_absolute(monkeypatch):
    from openjarvis.server import agent_manager_routes as amr

    monkeypatch.setattr(
        amr.time,
        "monotonic",
        lambda: 70.0,
    )
    assert amr._managed_agent_remaining_timeout(100.0) == 30.0
    monkeypatch.setattr(
        amr.time,
        "monotonic",
        lambda: 101.0,
    )
    assert amr._managed_agent_remaining_timeout(100.0) == 0.0


def test_managed_agent_absolute_deadline_uses_outer_short_deadline(monkeypatch):
    from openjarvis.server import agent_manager_routes as amr
    from openjarvis.tools.request_context import request_context

    monkeypatch.setattr(amr.time, "monotonic", lambda: 100.0)
    with request_context(deadline_timeout=10.0):
        deadline = amr._managed_agent_absolute_deadline(120.0)

    assert deadline == 110.0


def test_managed_agent_remaining_budget_uses_outer_short_deadline(monkeypatch):
    from openjarvis.server import agent_manager_routes as amr
    from openjarvis.tools.request_context import (
        reset_execution_deadline,
        set_execution_deadline,
    )

    monkeypatch.setattr(amr.time, "monotonic", lambda: 105.0)
    deadline_token = set_execution_deadline(110.0)
    try:
        remaining = amr._managed_agent_remaining_timeout(120.0)
    finally:
        reset_execution_deadline(deadline_token)

    assert remaining == 5.0


try:
    from fastapi.testclient import TestClient

    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False


@pytest.mark.skipif(not HAS_FASTAPI, reason="fastapi not installed")
class TestAgentManagerRoutes:
    @pytest.fixture
    def client(self, manager):
        from fastapi import FastAPI

        from openjarvis.server.agent_manager_routes import create_agent_manager_router

        app = FastAPI()
        routers = create_agent_manager_router(manager)
        for r in routers:
            app.include_router(r)
        return TestClient(app)

    def test_list_agents_empty(self, client):
        resp = client.get("/v1/managed-agents")
        assert resp.status_code == 200
        assert resp.json()["agents"] == []

    def test_sendblue_verify_uses_async_http_client(self, client):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = [
            "+15551234567",
            {"phone_number": "+15557654321"},
            None,
        ]

        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = mock_client_cls.return_value.__aenter__.return_value
            instance.get = AsyncMock(return_value=mock_resp)
            resp = client.post(
                "/v1/channels/sendblue/verify",
                json={"api_key_id": "key-id", "api_secret_key": "secret"},
            )

        assert resp.status_code == 200
        assert resp.json()["valid"] is True
        assert resp.json()["numbers"] == ["+15551234567", "+15557654321"]
        instance.get.assert_awaited_once()

    def test_sendblue_register_webhook_uses_async_http_client(self, client):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"ok": True}

        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = mock_client_cls.return_value.__aenter__.return_value
            instance.post = AsyncMock(return_value=mock_resp)
            resp = client.post(
                "/v1/channels/sendblue/register-webhook",
                json={
                    "api_key_id": "key-id",
                    "api_secret_key": "secret",
                    "webhook_url": "https://example.com/webhooks/sendblue",
                },
            )

        assert resp.status_code == 200
        assert resp.json()["registered"] is True
        instance.post.assert_awaited_once()

    def test_sendblue_test_message_uses_async_http_client(self, client):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"ok": True}

        with patch("httpx.AsyncClient") as mock_client_cls:
            instance = mock_client_cls.return_value.__aenter__.return_value
            instance.post = AsyncMock(return_value=mock_resp)
            resp = client.post(
                "/v1/channels/sendblue/test",
                json={
                    "api_key_id": "key-id",
                    "api_secret_key": "secret",
                    "from_number": "+15550000000",
                    "to_number": "+15551234567",
                },
            )

        assert resp.status_code == 200
        assert resp.json()["sent"] is True
        instance.post.assert_awaited_once()

    def test_create_agent(self, client):
        resp = client.post(
            "/v1/managed-agents",
            json={
                "name": "researcher",
                "agent_type": "monitor_operative",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["name"] == "researcher"
        assert data["status"] == "idle"

    def test_get_agent(self, client):
        create_resp = client.post("/v1/managed-agents", json={"name": "test"})
        agent_id = create_resp.json()["id"]
        resp = client.get(f"/v1/managed-agents/{agent_id}")
        assert resp.status_code == 200
        assert resp.json()["id"] == agent_id

    def test_alice_agent_is_not_visible_to_local_or_bob_owner(
        self,
        manager,
        client,
    ):
        alice = manager.create_agent(
            name="Alice private",
            owner_id="alice",
        )
        bob = manager.create_agent(
            name="Bob private",
            owner_id="bob",
        )

        assert client.get(f"/v1/managed-agents/{alice['id']}").status_code == 404
        assert client.get(f"/v1/managed-agents/{bob['id']}").status_code == 404

        alice_task = manager.create_task(
            alice["id"],
            "Alice task",
            requester_id="alice",
        )
        assert (
            client.get(
                f"/v1/managed-agents/{alice['id']}/tasks/{alice_task['id']}"
            ).status_code
            == 404
        )
        assert (
            client.get(f"/v1/managed-agents/{alice['id']}/messages").status_code == 404
        )

    def test_get_agent_not_found(self, client):
        resp = client.get("/v1/managed-agents/nonexistent")
        assert resp.status_code == 404

    def test_update_agent(self, client):
        create_resp = client.post("/v1/managed-agents", json={"name": "old"})
        agent_id = create_resp.json()["id"]
        resp = client.patch(f"/v1/managed-agents/{agent_id}", json={"name": "new"})
        assert resp.status_code == 200
        assert resp.json()["name"] == "new"

    def test_delete_agent(self, client):
        create_resp = client.post("/v1/managed-agents", json={"name": "doomed"})
        agent_id = create_resp.json()["id"]
        resp = client.delete(f"/v1/managed-agents/{agent_id}")
        assert resp.status_code == 200

    def test_pause_resume(self, client):
        create_resp = client.post("/v1/managed-agents", json={"name": "pausable"})
        agent_id = create_resp.json()["id"]
        client.post(f"/v1/managed-agents/{agent_id}/pause")
        resp = client.get(f"/v1/managed-agents/{agent_id}")
        assert resp.json()["status"] == "paused"
        client.post(f"/v1/managed-agents/{agent_id}/resume")
        resp = client.get(f"/v1/managed-agents/{agent_id}")
        assert resp.json()["status"] == "idle"

    def test_create_task(self, client):
        create_resp = client.post("/v1/managed-agents", json={"name": "worker"})
        agent_id = create_resp.json()["id"]
        resp = client.post(
            f"/v1/managed-agents/{agent_id}/tasks",
            json={
                "description": "Find papers on reasoning",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["description"] == "Find papers on reasoning"

    def test_list_tasks(self, client):
        create_resp = client.post("/v1/managed-agents", json={"name": "worker"})
        agent_id = create_resp.json()["id"]
        client.post(f"/v1/managed-agents/{agent_id}/tasks", json={"description": "t1"})
        client.post(f"/v1/managed-agents/{agent_id}/tasks", json={"description": "t2"})
        resp = client.get(f"/v1/managed-agents/{agent_id}/tasks")
        assert len(resp.json()["tasks"]) == 2

    def test_channel_binding_crud(self, client):
        create_resp = client.post("/v1/managed-agents", json={"name": "slacker"})
        agent_id = create_resp.json()["id"]
        # Bind
        bind_resp = client.post(
            f"/v1/managed-agents/{agent_id}/channels",
            json={
                "channel_type": "slack",
                "config": {"channel": "#research"},
            },
        )
        assert bind_resp.status_code == 200
        binding_id = bind_resp.json()["id"]
        # List
        list_resp = client.get(f"/v1/managed-agents/{agent_id}/channels")
        assert len(list_resp.json()["bindings"]) == 1
        # Unbind
        url = f"/v1/managed-agents/{agent_id}/channels/{binding_id}"
        unbind_resp = client.delete(url)
        assert unbind_resp.status_code == 200

    def test_templates(self, client):
        resp = client.get("/v1/templates")
        assert resp.status_code == 200
        templates = resp.json()["templates"]
        assert any(t["id"] == "research_monitor" for t in templates)

    def test_recover_agent(self, manager, client):
        # Create agent, save checkpoint, set error status
        agent = manager.create_agent(name="err", agent_type="simple")
        manager.save_checkpoint(agent["id"], "tick-1", {"msgs": []}, {})
        manager.update_agent(agent["id"], status="error")

        res = client.post(f"/v1/managed-agents/{agent['id']}/recover")
        assert res.status_code == 200
        body = res.json()
        assert body["recovered"] is True
        assert body["checkpoint"]["tick_id"] == "tick-1"

    def test_recover_agent_no_checkpoint(self, manager, client):
        agent = manager.create_agent(name="err", agent_type="simple")
        manager.update_agent(agent["id"], status="error")
        res = client.post(f"/v1/managed-agents/{agent['id']}/recover")
        assert res.status_code == 200
        body = res.json()
        assert body["recovered"] is True
        assert body["checkpoint"] is None
        # Status should be reset to idle
        refreshed = manager.get_agent(agent["id"])
        assert refreshed["status"] == "idle"

    def test_list_error_agents(self, manager, client):
        manager.create_agent(name="ok", agent_type="simple")
        err = manager.create_agent(name="broken", agent_type="simple")
        manager.update_agent(err["id"], status="error")

        res = client.get("/v1/agents/errors")
        assert res.status_code == 200
        agents = res.json()["agents"]
        assert len(agents) == 1
        assert agents[0]["name"] == "broken"

    def test_send_and_list_messages(self, manager, client):
        agent = manager.create_agent(name="chat", agent_type="simple")

        res = client.post(
            f"/v1/managed-agents/{agent['id']}/messages",
            json={"content": "hello", "mode": "queued"},
        )
        assert res.status_code == 200

        res = client.get(f"/v1/managed-agents/{agent['id']}/messages")
        assert res.status_code == 200
        assert len(res.json()["messages"]) == 1

    def test_get_agent_state(self, manager, client):
        agent = manager.create_agent(name="stateful", agent_type="simple")
        res = client.get(f"/v1/managed-agents/{agent['id']}/state")
        assert res.status_code == 200
        state = res.json()
        assert "agent" in state
        assert "tasks" in state
        assert "channels" in state
        assert "messages" in state
        assert "checkpoint" in state

    def test_send_message_non_stream_unchanged(self, manager, client):
        """stream=False (default) returns a normal JSON message, not SSE."""
        agent = manager.create_agent(name="basic", agent_type="simple")
        res = client.post(
            f"/v1/managed-agents/{agent['id']}/messages",
            json={"content": "hello", "stream": False},
        )
        assert res.status_code == 200
        data = res.json()
        assert data["content"] == "hello"
        assert data["direction"] == "user_to_agent"

    def test_send_message_stream_not_found(self, manager, client):
        """Streaming to a non-existent agent returns 404."""
        res = client.post(
            "/v1/managed-agents/nonexistent/messages",
            json={"content": "hello", "stream": True},
        )
        assert res.status_code == 404

    def test_trace_routes_are_requester_scoped(self, manager, monkeypatch, tmp_path):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from openjarvis.core.types import Trace
        from openjarvis.server.agent_manager_routes import create_agent_manager_router
        from openjarvis.traces.store import TraceStore

        app = FastAPI()
        routers = create_agent_manager_router(manager)
        for router in routers:
            app.include_router(router)
        app.state.api_key = "test-key"

        @app.middleware("http")
        async def requester_identity(request, call_next):
            request.state.requester_id = request.headers.get("X-Test-Principal", "")
            return await call_next(request)

        traces_db = tmp_path / "traces.db"
        monkeypatch.setattr(
            "openjarvis.core.config.load_config",
            lambda: SimpleNamespace(traces=SimpleNamespace(db_path=str(traces_db))),
        )

        agent = manager.create_agent(name="trace-agent", owner_id="alice")
        store = TraceStore(traces_db)
        try:
            store.save(
                Trace(
                    trace_id="trace-alice",
                    agent=agent["id"],
                    query="alice trace",
                    result="a",
                    owner_id="alice",
                    requester_id="alice",
                )
            )
            store.save(
                Trace(
                    trace_id="trace-bob",
                    agent=agent["id"],
                    query="bob trace",
                    result="b",
                    owner_id="bob",
                    requester_id="bob",
                )
            )
        finally:
            store.close()

        client = TestClient(app)
        traces_resp = client.get(
            f"/v1/managed-agents/{agent['id']}/traces",
            headers={"X-Test-Principal": "alice"},
        )
        assert traces_resp.status_code == 200
        trace_ids = {item["id"] for item in traces_resp.json()["traces"]}
        assert "trace-alice" in trace_ids
        assert "trace-bob" not in trace_ids

        cross_owner = client.get(
            f"/v1/managed-agents/{agent['id']}/traces/trace-bob",
            headers={"X-Test-Principal": "alice"},
        )
        assert cross_owner.status_code == 404

    @pytest.mark.parametrize("route_kind", ["run", "immediate"])
    def test_remote_tick_facade_carries_policy_and_limiter(
        self, manager, client, monkeypatch, route_kind
    ):
        from openjarvis.agents import executor as executor_module

        captured = []
        captured_ticks = []

        class _CapturingExecutor:
            def __init__(self, **kwargs):
                pass

            def set_system(self, system):
                captured.append(system)

            def execute_tick(self, *args, **kwargs):
                captured_ticks.append(kwargs)

        policy = object()
        limiter = object()
        client.app.state.capability_policy = policy
        client.app.state.rate_limiter = limiter
        client.app.state.engine = MagicMock()
        client.app.state.model = "test-model"
        client.app.state.config = None
        monkeypatch.setattr(executor_module, "AgentExecutor", _CapturingExecutor)
        monkeypatch.setattr(
            "openjarvis.server.agent_manager_routes._start_managed_worker",
            lambda state, target, **kwargs: target(),
        )
        agent = manager.create_agent(name=f"remote-{route_kind}", agent_type="simple")

        if route_kind == "run":
            response = client.post(f"/v1/managed-agents/{agent['id']}/run")
        else:
            response = client.post(
                f"/v1/managed-agents/{agent['id']}/messages",
                json={"content": "now", "mode": "immediate", "stream": False},
            )

        assert response.status_code == 200
        assert len(captured) == 1
        assert captured[0].capability_policy is policy
        assert captured[0].rate_limiter is limiter
        assert len(captured_ticks) == 1
        assert captured_ticks[0]["requester_id"] == "rest:local"
        assert captured_ticks[0]["owner_id"] == "rest:local"
        assert captured_ticks[0]["chat_id"] == "rest:rest:local"
        assert captured_ticks[0]["correlation_id"]

    @pytest.mark.parametrize("route_kind", ["run", "immediate"])
    def test_expired_outer_deadline_blocks_direct_executor(
        self,
        manager,
        monkeypatch,
        route_kind,
    ):
        import time

        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from openjarvis.agents import executor as executor_module
        from openjarvis.server.agent_manager_routes import (
            create_agent_manager_router,
        )
        from openjarvis.tools.request_context import (
            request_context,
            reset_execution_deadline,
            set_execution_deadline,
        )

        executor_constructed = []

        class _MustNotConstructExecutor:
            def __init__(self, **kwargs):
                executor_constructed.append(True)

            def set_system(self, system):
                pass

            def execute_tick(self, *args, **kwargs):
                pass

        app = FastAPI()
        app.state.engine = MagicMock()
        app.state.model = "test-model"
        app.state.config = None
        app.state.bus = None
        for router in create_agent_manager_router(manager):
            app.include_router(router)

        @app.middleware("http")
        async def expired_request_context(request, call_next):
            with request_context(
                requester_id="rest:local",
                chat_id="rest:rest:local",
                correlation_id="expired-direct",
                owner_id="rest:local",
                lane="interactive",
            ):
                deadline_token = set_execution_deadline(time.monotonic() - 1.0)
                try:
                    return await call_next(request)
                finally:
                    reset_execution_deadline(deadline_token)

        monkeypatch.setattr(
            executor_module,
            "AgentExecutor",
            _MustNotConstructExecutor,
        )
        monkeypatch.setattr(
            "openjarvis.server.agent_manager_routes._start_managed_worker",
            lambda state, target, **kwargs: target(),
        )

        client = TestClient(app)
        agent = manager.create_agent(
            name=f"expired-direct-{route_kind}",
            agent_type="simple",
        )
        if route_kind == "run":
            response = client.post(f"/v1/managed-agents/{agent['id']}/run")
        else:
            response = client.post(
                f"/v1/managed-agents/{agent['id']}/messages",
                json={
                    "content": "now",
                    "mode": "immediate",
                    "stream": False,
                },
            )

        assert response.status_code == 200
        assert executor_constructed == []

    @pytest.mark.parametrize("route_kind", ["run", "immediate"])
    def test_setup_delay_blocks_direct_executor(
        self,
        manager,
        monkeypatch,
        route_kind,
    ):
        import time

        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from openjarvis.agents import executor as executor_module
        from openjarvis.server import agent_manager_routes as amr
        from openjarvis.server.agent_manager_routes import (
            create_agent_manager_router,
        )

        executor_calls = []

        class _DelayedSetupExecutor:
            def __init__(self, **kwargs):
                pass

            def set_system(self, system):
                pass

            def execute_tick(self, *args, **kwargs):
                executor_calls.append(kwargs)

        def _slow_system_setup(*args, **kwargs):
            time.sleep(0.05)
            return SimpleNamespace(
                capability_policy=None,
                rate_limiter=None,
            )

        app = FastAPI()
        app.state.engine = MagicMock()
        app.state.model = "test-model"
        app.state.config = None
        app.state.bus = None
        for router in create_agent_manager_router(manager):
            app.include_router(router)

        monkeypatch.setattr(amr, "_make_lightweight_system", _slow_system_setup)
        monkeypatch.setattr(
            executor_module,
            "AgentExecutor",
            _DelayedSetupExecutor,
        )
        monkeypatch.setattr(
            "openjarvis.server.agent_manager_routes._start_managed_worker",
            lambda state, target, **kwargs: target(),
        )

        client = TestClient(app)
        agent = manager.create_agent(
            name=f"delayed-direct-{route_kind}",
            agent_type="simple",
            config={"timeout": 0.001},
        )
        if route_kind == "run":
            response = client.post(f"/v1/managed-agents/{agent['id']}/run")
        else:
            response = client.post(
                f"/v1/managed-agents/{agent['id']}/messages",
                json={
                    "content": "now",
                    "mode": "immediate",
                    "stream": False,
                },
            )

        assert response.status_code == 200
        assert executor_calls == []


def test_run_agent_concurrent_returns_409(tmp_path):
    """Rapid Run Now clicks should not spawn multiple ticks."""
    from openjarvis.agents.manager import AgentManager

    mgr = AgentManager(db_path=str(tmp_path / "test.db"))
    agent = mgr.create_agent("Test", config={"schedule_type": "manual"})
    aid = agent["id"]

    # Simulate first click acquiring the tick
    mgr.start_tick(aid)

    # Second click should fail
    with pytest.raises(ValueError, match="already executing a tick"):
        mgr.start_tick(aid)

    mgr.end_tick(aid)


@pytest.mark.skipif(not HAS_FASTAPI, reason="fastapi not installed")
class TestAgentManagerStreaming:
    """Tests for the SSE streaming mode of the managed-agent messages endpoint.

    The new implementation uses engine.stream_full() for real token streaming
    instead of agent.run() + word-by-word replay.
    """

    @pytest.fixture
    def _mock_engine(self):
        """Create a mock engine with a working stream_full() method."""
        from openjarvis.engine._stubs import StreamChunk

        engine = MagicMock()
        engine.engine_id = "mock"
        engine._model = "test-model"
        engine.health.return_value = True

        # Default stream_full: echo the last user message token-by-token
        async def _stream_full(messages, *, model, **kwargs):
            # Find the last user message content
            last_content = ""
            for m in reversed(messages):
                if hasattr(m, "role") and m.role.value == "user":
                    last_content = m.content
                    break
            response = f"Echo: {last_content}"
            for token in response.split(" "):
                yield StreamChunk(content=token + " ")
            yield StreamChunk(finish_reason="stop")

        engine.stream_full = _stream_full
        return engine

    @pytest.fixture
    def stream_client(self, manager, _mock_engine):
        from fastapi import FastAPI

        from openjarvis.server.agent_manager_routes import create_agent_manager_router

        app = FastAPI()
        app.state.engine = _mock_engine
        app.state.bus = None

        routers = create_agent_manager_router(manager)
        for r in routers:
            app.include_router(r)
        return TestClient(app)

    def test_send_message_stream(self, manager, stream_client):
        """Test streaming mode returns SSE response with [DONE] sentinel."""
        agent = manager.create_agent(
            name="streamer",
            agent_type="simple",
        )
        resp = stream_client.post(
            f"/v1/managed-agents/{agent['id']}/messages",
            json={"content": "What is 2+2?", "stream": True},
        )
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers.get("content-type", "")

        # Parse SSE events
        lines = resp.text.strip().split("\n")
        data_lines = [ln for ln in lines if ln.startswith("data:")]
        assert len(data_lines) > 0
        # Last data line must be [DONE]
        assert data_lines[-1].strip() == "data: [DONE]"

    def test_generic_stream_passes_remaining_budget(
        self,
        manager,
        stream_client,
        _mock_engine,
    ):
        from openjarvis.engine._stubs import StreamChunk

        captured = {}

        async def _capturing_stream_full(messages, *, model, **kwargs):
            captured["timeout"] = kwargs.get("timeout")
            yield StreamChunk(content="ok")
            yield StreamChunk(finish_reason="stop")

        _mock_engine.stream_full = _capturing_stream_full
        agent = manager.create_agent(
            name="bounded-stream",
            agent_type="simple",
            config={"timeout": 600},
        )

        resp = stream_client.post(
            f"/v1/managed-agents/{agent['id']}/messages",
            json={"content": "hello", "stream": True},
        )

        assert resp.status_code == 200
        assert captured["timeout"] is not None
        assert 0 < captured["timeout"] <= 120.0

    def test_generic_stream_timeout_exception_is_reported(
        self,
        manager,
        stream_client,
        _mock_engine,
    ):
        import httpx

        from openjarvis.engine._base import EngineConnectionError
        from openjarvis.engine._stubs import StreamChunk

        async def _timeout_stream_full(messages, *, model, **kwargs):
            try:
                raise httpx.ReadTimeout("read timed out")
            except httpx.ReadTimeout as exc:
                raise EngineConnectionError("managed agent engine timed out") from exc
            yield StreamChunk(content="unreachable")

        _mock_engine.stream_full = _timeout_stream_full
        agent = manager.create_agent(
            name="timeout-stream",
            agent_type="simple",
            config={"timeout": 600},
        )

        resp = stream_client.post(
            f"/v1/managed-agents/{agent['id']}/messages",
            json={"content": "hello", "stream": True},
        )

        assert resp.status_code == 200
        assert "timed out" in resp.text.lower()
        assert '"timed_out": true' in resp.text.lower()

    def test_generic_stream_falls_back_when_engine_rejects_timeout(
        self,
        manager,
        stream_client,
        _mock_engine,
    ):
        from openjarvis.engine._stubs import StreamChunk

        captured = {}

        async def _capturing_stream_full(
            messages,
            *,
            model,
            temperature=None,
            max_tokens=None,
        ):
            captured["called"] = True
            yield StreamChunk(content="ok")
            yield StreamChunk(finish_reason="stop")

        _mock_engine.stream_full = _capturing_stream_full
        agent = manager.create_agent(
            name="generic-stream-no-timeout",
            agent_type="simple",
            config={"timeout": 30},
        )

        resp = stream_client.post(
            f"/v1/managed-agents/{agent['id']}/messages",
            json={"content": "hello", "stream": True},
        )

        assert resp.status_code == 200
        assert captured["called"] is True

    @pytest.mark.asyncio
    async def test_generic_stream_propagates_remaining_budget_to_tool(
        self,
        monkeypatch,
    ):
        import time

        from openjarvis.core.types import ToolResult
        from openjarvis.engine._stubs import StreamChunk
        from openjarvis.server import agent_manager_routes as amr

        captured = {}

        class _ToolCallingEngine:
            def __init__(self):
                self.calls = 0

            async def stream_full(self, messages, *, model, **kwargs):
                self.calls += 1
                captured.setdefault("engine_timeout", kwargs.get("timeout"))
                if self.calls == 1:
                    yield StreamChunk(
                        tool_calls=[
                            {
                                "index": 0,
                                "id": "call-probe",
                                "function": {
                                    "name": "probe",
                                    "arguments": "{}",
                                },
                            }
                        ],
                        finish_reason="tool_calls",
                    )
                else:
                    yield StreamChunk(content="done")
                    yield StreamChunk(finish_reason="stop")

        class _CapturingToolExecutor:
            def __init__(self, *args, **kwargs):
                pass

            def begin_session(self, messages):
                pass

            def execute(self, tool_call, timeout_override=None):
                captured["tool_timeout"] = timeout_override
                return ToolResult(
                    tool_name=tool_call.name,
                    content="ok",
                    success=True,
                )

        engine = _ToolCallingEngine()
        toolkit = SimpleNamespace(
            openai_specs=[
                {
                    "type": "function",
                    "function": {
                        "name": "probe",
                        "description": "probe",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ],
            instances=[],
            by_name={"probe": object()},
            mcp_clients=[],
            close=lambda: None,
        )
        monkeypatch.setattr(amr, "resolve_agent_tools", lambda *a, **k: toolkit)
        monkeypatch.setattr(
            amr,
            "_get_or_create_memory_backend",
            lambda *a, **k: None,
        )
        monkeypatch.setattr(
            "openjarvis.tools._stubs.ToolExecutor",
            _CapturingToolExecutor,
        )

        manager = MagicMock()
        manager.list_messages.return_value = []
        manager.add_learning_log.return_value = None
        manager.mark_message_delivered.return_value = None
        app_state = SimpleNamespace(
            config=None,
            model="test-model",
            engine=engine,
            bus=None,
            memory_backend=None,
        )
        response = await amr._stream_managed_agent(
            manager=manager,
            agent_record={
                "id": "tool-budget",
                "name": "Tool budget",
                "agent_type": "simple",
                "config": {
                    "timeout": 600,
                    "mcp_tools": False,
                    "max_turns": 3,
                },
            },
            user_content="use probe",
            message_id="message-tool-budget",
            engine=engine,
            bus=None,
            app_state=app_state,
            requester_id="rest:local",
            owner_id="rest:local",
            chat_id="rest:rest:local",
            correlation_id="correlation-tool-budget",
            request_deadline=time.monotonic() + 120.0,
        )

        async for _ in response.body_iterator:
            pass

        assert captured["engine_timeout"] is not None
        assert 0 < captured["engine_timeout"] <= 120.0
        assert captured["tool_timeout"] is not None
        assert 0 < captured["tool_timeout"] <= captured["engine_timeout"]

    @pytest.mark.asyncio
    async def test_direct_stream_falls_back_when_engine_and_tool_reject_timeout(
        self,
        monkeypatch,
    ):
        from openjarvis.core.types import ToolResult
        from openjarvis.engine._stubs import StreamChunk
        from openjarvis.server import agent_manager_routes as amr

        captured = {"engine": 0, "tool": 0}

        class _ToolCallingEngine:
            def __init__(self):
                self.calls = 0

            async def stream_full(
                self,
                messages,
                *,
                model,
                temperature=None,
                max_tokens=None,
                tools=None,
            ):
                captured["engine"] += 1
                self.calls += 1
                if self.calls == 1:
                    yield StreamChunk(
                        tool_calls=[
                            {
                                "index": 0,
                                "id": "call-fallback",
                                "function": {
                                    "name": "fallback_probe",
                                    "arguments": "{}",
                                },
                            }
                        ],
                        finish_reason="tool_calls",
                    )
                else:
                    yield StreamChunk(content="done")
                    yield StreamChunk(finish_reason="stop")

        class _FallbackToolExecutor:
            def __init__(self, *args, **kwargs):
                pass

            def begin_session(self, messages):
                pass

            def execute(self, tool_call):
                captured["tool"] += 1
                return ToolResult(
                    tool_name=tool_call.name,
                    content="ok",
                    success=True,
                )

        engine = _ToolCallingEngine()
        toolkit = SimpleNamespace(
            openai_specs=[
                {
                    "type": "function",
                    "function": {
                        "name": "fallback_probe",
                        "description": "fallback probe",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ],
            instances=[],
            by_name={"fallback_probe": object()},
            mcp_clients=[],
            close=lambda: None,
        )
        monkeypatch.setattr(amr, "resolve_agent_tools", lambda *a, **k: toolkit)
        monkeypatch.setattr(
            amr,
            "_get_or_create_memory_backend",
            lambda *a, **k: None,
        )
        monkeypatch.setattr(
            "openjarvis.tools._stubs.ToolExecutor",
            _FallbackToolExecutor,
        )

        manager = MagicMock()
        manager.list_messages.return_value = []
        manager.add_learning_log.return_value = None
        manager.mark_message_delivered.return_value = None
        app_state = SimpleNamespace(
            config=None,
            model="test-model",
            engine=engine,
            bus=None,
            memory_backend=None,
        )
        response = await amr._stream_managed_agent(
            manager=manager,
            agent_record={
                "id": "direct-stream-fallback",
                "name": "Direct stream fallback",
                "agent_type": "simple",
                "config": {
                    "timeout": 30,
                    "mcp_tools": False,
                    "max_turns": 3,
                },
            },
            user_content="use fallback",
            message_id="message-direct-fallback",
            engine=engine,
            bus=None,
            app_state=app_state,
            requester_id="rest:local",
            owner_id="rest:local",
            chat_id="rest:rest:local",
            correlation_id="correlation-direct-fallback",
        )

        async for _ in response.body_iterator:
            pass

        assert captured["engine"] == 2
        assert captured["tool"] == 1

    @pytest.mark.asyncio
    async def test_post_deadline_stream_does_not_call_engine(self, monkeypatch):
        import time

        from openjarvis.engine._stubs import StreamChunk
        from openjarvis.server import agent_manager_routes as amr

        class _ExpiredEngine:
            def __init__(self):
                self.calls = 0

            async def stream_full(self, messages, *, model, **kwargs):
                self.calls += 1
                yield StreamChunk(content="should-not-run")
                yield StreamChunk(finish_reason="stop")

        engine = _ExpiredEngine()
        toolkit = SimpleNamespace(
            openai_specs=[],
            instances=[],
            by_name={},
            mcp_clients=[],
            close=lambda: None,
        )
        monkeypatch.setattr(amr, "resolve_agent_tools", lambda *a, **k: toolkit)
        monkeypatch.setattr(
            amr,
            "_get_or_create_memory_backend",
            lambda *a, **k: None,
        )
        manager = MagicMock()
        manager.list_messages.return_value = []
        manager.mark_message_delivered.return_value = None
        app_state = SimpleNamespace(
            config=None,
            model="test-model",
            engine=engine,
            bus=None,
            memory_backend=None,
        )
        response = await amr._stream_managed_agent(
            manager=manager,
            agent_record={
                "id": "expired-stream",
                "name": "Expired stream",
                "agent_type": "simple",
                "config": {"timeout": 600, "mcp_tools": False},
            },
            user_content="hello",
            message_id="message-expired",
            engine=engine,
            bus=None,
            app_state=app_state,
            requester_id="rest:local",
            owner_id="rest:local",
            chat_id="rest:rest:local",
            correlation_id="correlation-expired",
            request_deadline=time.monotonic() - 1.0,
        )

        chunks = [chunk async for chunk in response.body_iterator]

        assert engine.calls == 0
        assert any("deadline reached" in chunk for chunk in chunks)

    @pytest.mark.asyncio
    async def test_engine_acceptance_setup_delay_blocks_stream_call(
        self,
        monkeypatch,
    ):
        import time

        from openjarvis.engine._stubs import StreamChunk
        from openjarvis.server import agent_manager_routes as amr

        class _DelayedEngine:
            def __init__(self):
                self.calls = 0

            async def stream_full(self, messages, *, model, **kwargs):
                self.calls += 1
                yield StreamChunk(content="should-not-run")
                yield StreamChunk(finish_reason="stop")

        def _delayed_acceptance(*args, **kwargs):
            time.sleep(0.05)
            return True

        engine = _DelayedEngine()
        toolkit = SimpleNamespace(
            openai_specs=[],
            instances=[],
            by_name={},
            mcp_clients=[],
            close=lambda: None,
        )
        monkeypatch.setattr(amr, "_managed_agent_accepts_timeout", _delayed_acceptance)
        monkeypatch.setattr(amr, "resolve_agent_tools", lambda *a, **k: toolkit)
        monkeypatch.setattr(
            amr,
            "_get_or_create_memory_backend",
            lambda *a, **k: None,
        )

        manager = MagicMock()
        manager.list_messages.return_value = []
        manager.mark_message_delivered.return_value = None
        app_state = SimpleNamespace(
            config=None,
            model="test-model",
            engine=engine,
            bus=None,
            memory_backend=None,
        )
        response = await amr._stream_managed_agent(
            manager=manager,
            agent_record={
                "id": "delayed-engine-stream",
                "name": "Delayed engine stream",
                "agent_type": "simple",
                "config": {"timeout": 0.001, "mcp_tools": False},
            },
            user_content="hello",
            message_id="message-delayed-engine",
            engine=engine,
            bus=None,
            app_state=app_state,
            requester_id="rest:local",
            owner_id="rest:local",
            chat_id="rest:rest:local",
            correlation_id="correlation-delayed-engine",
            request_deadline=time.monotonic() + 0.001,
        )

        chunks = [chunk async for chunk in response.body_iterator]

        assert engine.calls == 0
        assert any("deadline reached" in chunk for chunk in chunks)

    @pytest.mark.asyncio
    async def test_direct_run_acceptance_setup_delay_blocks_run(
        self,
        monkeypatch,
    ):
        import time

        from openjarvis.server import agent_manager_routes as amr

        run_calls = []

        class _DelayedDeepResearchAgent:
            def __init__(self, *args, **kwargs):
                self._executor = SimpleNamespace(
                    execute=lambda *a, **k: None,
                )

            def run(self, *args, **kwargs):
                run_calls.append(kwargs)
                return SimpleNamespace(
                    content="should-not-run",
                    metadata={"timed_out": False},
                )

        def _delayed_acceptance(*args, **kwargs):
            time.sleep(0.05)
            return True

        monkeypatch.setattr(
            "openjarvis.agents.deep_research.DeepResearchAgent",
            _DelayedDeepResearchAgent,
        )
        monkeypatch.setattr(amr, "_managed_agent_accepts_timeout", _delayed_acceptance)
        monkeypatch.setattr(
            "openjarvis.server.agent_manager_routes._start_managed_worker",
            lambda state, target, **kwargs: target(),
        )

        toolkit = SimpleNamespace(
            openai_specs=[],
            instances=[object()],
            by_name={},
            mcp_clients=[],
            close=lambda: None,
        )
        monkeypatch.setattr(amr, "resolve_agent_tools", lambda *a, **k: toolkit)
        monkeypatch.setattr(
            amr,
            "_get_or_create_memory_backend",
            lambda *a, **k: None,
        )

        manager = MagicMock()
        manager.list_messages.return_value = []
        manager.mark_message_delivered.return_value = None
        manager.add_learning_log.return_value = None
        app_state = SimpleNamespace(
            config=None,
            model="test-model",
            engine=MagicMock(),
            bus=None,
            memory_backend=None,
        )
        response = await amr._stream_managed_agent(
            manager=manager,
            agent_record={
                "id": "delayed-direct-run",
                "name": "Delayed direct run",
                "agent_type": "deep_research",
                "config": {"timeout": 0.001, "mcp_tools": False},
            },
            user_content="hello",
            message_id="message-delayed-direct-run",
            engine=app_state.engine,
            bus=None,
            app_state=app_state,
            requester_id="rest:local",
            owner_id="rest:local",
            chat_id="rest:rest:local",
            correlation_id="correlation-delayed-direct-run",
            request_deadline=time.monotonic() + 0.001,
        )

        chunks = [chunk async for chunk in response.body_iterator]

        assert run_calls == []
        assert any("timed out" in chunk.lower() for chunk in chunks)

    @pytest.mark.asyncio
    async def test_outer_expired_stream_calls_no_engine_or_tool(self, monkeypatch):
        import time

        from openjarvis.core.types import ToolResult
        from openjarvis.engine._stubs import StreamChunk
        from openjarvis.server import agent_manager_routes as amr
        from openjarvis.tools.request_context import (
            request_context,
            reset_execution_deadline,
            set_execution_deadline,
        )

        class _ExpiredEngine:
            def __init__(self):
                self.calls = 0

            async def stream_full(self, messages, *, model, **kwargs):
                self.calls += 1
                yield StreamChunk(
                    tool_calls=[
                        {
                            "index": 0,
                            "id": "call-expired",
                            "function": {
                                "name": "expired_probe",
                                "arguments": "{}",
                            },
                        }
                    ],
                    finish_reason="tool_calls",
                )

        class _NeverRunToolExecutor:
            def __init__(self, *args, **kwargs):
                self.calls = 0

            def begin_session(self, messages):
                pass

            def execute(self, tool_call, timeout_override=None):
                self.calls += 1
                return ToolResult(
                    tool_name=tool_call.name,
                    content="should-not-run",
                    success=False,
                )

        tool_executor = _NeverRunToolExecutor()
        engine = _ExpiredEngine()
        toolkit = SimpleNamespace(
            openai_specs=[],
            instances=[],
            by_name={"expired_probe": object()},
            mcp_clients=[],
            close=lambda: None,
        )
        monkeypatch.setattr(amr, "resolve_agent_tools", lambda *a, **k: toolkit)
        monkeypatch.setattr(
            amr,
            "_get_or_create_memory_backend",
            lambda *a, **k: None,
        )
        monkeypatch.setattr(
            "openjarvis.tools._stubs.ToolExecutor",
            lambda *a, **k: tool_executor,
        )

        manager = MagicMock()
        manager.list_messages.return_value = []
        manager.mark_message_delivered.return_value = None
        app_state = SimpleNamespace(
            config=None,
            model="test-model",
            engine=engine,
            bus=None,
            memory_backend=None,
        )

        with request_context(
            requester_id="rest:local",
            chat_id="rest:rest:local",
            correlation_id="correlation-outer-expired",
            owner_id="rest:local",
            lane="interactive",
        ):
            deadline_token = set_execution_deadline(time.monotonic() - 1.0)
            try:
                response = await amr._stream_managed_agent(
                    manager=manager,
                    agent_record={
                        "id": "outer-expired-stream",
                        "name": "Outer expired stream",
                        "agent_type": "simple",
                        "config": {"timeout": 120, "mcp_tools": False},
                    },
                    user_content="hello",
                    message_id="message-outer-expired",
                    engine=engine,
                    bus=None,
                    app_state=app_state,
                    requester_id="rest:local",
                    owner_id="rest:local",
                    chat_id="rest:rest:local",
                    correlation_id="correlation-outer-expired",
                )
                chunks = [chunk async for chunk in response.body_iterator]
            finally:
                reset_execution_deadline(deadline_token)

        assert engine.calls == 0
        assert tool_executor.calls == 0
        assert any("deadline reached" in chunk for chunk in chunks)

    def test_send_message_stream_real_tokens(self, manager, stream_client):
        """Content arrives as real tokens, not word-burst after completion."""
        agent = manager.create_agent(
            name="streamer_tokens",
            agent_type="simple",
        )
        resp = stream_client.post(
            f"/v1/managed-agents/{agent['id']}/messages",
            json={"content": "Hello world", "stream": True},
        )
        assert resp.status_code == 200

        # Collect content tokens from stream
        content_chunks = []
        for line in resp.text.strip().split("\n"):
            if line.startswith("data:") and "[DONE]" not in line:
                raw = line[5:].strip()
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                choices = data.get("choices", [{}])
                delta_content = choices[0].get("delta", {}).get("content")
                if delta_content:
                    content_chunks.append(delta_content)

        # Should have multiple token chunks (real streaming, not single burst)
        assert len(content_chunks) > 1
        full_content = "".join(content_chunks)
        assert "Echo:" in full_content
        assert "Hello world" in full_content

    def test_send_message_stream_stores_response(self, manager, stream_client):
        """After streaming, agent response is persisted in the DB."""
        agent = manager.create_agent(
            name="streamer3",
            agent_type="simple",
        )
        resp = stream_client.post(
            f"/v1/managed-agents/{agent['id']}/messages",
            json={"content": "persist me", "stream": True},
        )
        assert resp.status_code == 200

        # Check messages in DB
        messages = manager.list_messages(agent["id"])
        # Should have both the user message and the agent response
        assert len(messages) == 2
        directions = {m["direction"] for m in messages}
        assert "user_to_agent" in directions
        assert "agent_to_user" in directions
        agent_msg = next(m for m in messages if m["direction"] == "agent_to_user")
        assert "persist me" in agent_msg["content"]

    def test_send_message_stream_finish_reason(self, manager, stream_client):
        """The final chunk before [DONE] has finish_reason='stop'."""
        agent = manager.create_agent(
            name="streamer4",
            agent_type="simple",
        )
        resp = stream_client.post(
            f"/v1/managed-agents/{agent['id']}/messages",
            json={"content": "check finish", "stream": True},
        )
        # Collect all data chunks (excluding [DONE])
        chunks = []
        for line in resp.text.strip().split("\n"):
            if line.startswith("data:") and "[DONE]" not in line:
                raw = line[5:].strip()
                try:
                    chunks.append(json.loads(raw))
                except json.JSONDecodeError:
                    continue

        # Last chunk should have finish_reason="stop"
        assert chunks[-1]["choices"][0]["finish_reason"] == "stop"

    def test_send_message_stream_error_handling(self, manager):
        """Engine errors are reported gracefully via SSE."""

        error_engine = MagicMock()
        error_engine.engine_id = "error"
        error_engine._model = "test-model"

        async def _stream_full_error(messages, *, model, **kwargs):
            raise RuntimeError("LLM connection failed")
            yield  # make it a generator  # noqa: E501

        error_engine.stream_full = _stream_full_error

        from fastapi import FastAPI
        from fastapi.testclient import TestClient as TC

        from openjarvis.server.agent_manager_routes import create_agent_manager_router

        app = FastAPI()
        app.state.engine = error_engine
        app.state.bus = None
        routers = create_agent_manager_router(manager)
        for r in routers:
            app.include_router(r)
        client = TC(app)

        agent = manager.create_agent(name="err_agent", agent_type="simple")
        resp = client.post(
            f"/v1/managed-agents/{agent['id']}/messages",
            json={"content": "fail", "stream": True},
        )
        assert resp.status_code == 200
        assert "Error:" in resp.text or "error" in resp.text.lower()
        assert "data: [DONE]" in resp.text
        assert manager.get_agent(agent["id"])["status"] == "idle"

    def test_streaming_requests_share_tick_guard(self, manager, tmp_path, monkeypatch):
        """A second stream for the same agent must not start another tick."""
        import asyncio

        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from openjarvis.engine._stubs import StreamChunk
        from openjarvis.server.agent_manager_routes import (
            create_agent_manager_router,
        )

        class SlowEngine:
            engine_id = "slow"
            _model = "test-model"

            def __init__(self):
                self.calls = 0
                self.lock = threading.Lock()
                self.first_started = threading.Event()
                self.second_started = threading.Event()
                self.release = threading.Event()

            async def stream_full(self, messages, *, model, **kwargs):
                with self.lock:
                    self.calls += 1
                    call = self.calls
                if call == 1:
                    self.first_started.set()
                else:
                    self.second_started.set()
                while not self.release.is_set():
                    await asyncio.sleep(0.01)
                yield StreamChunk(content=f"response-{call}")
                yield StreamChunk(finish_reason="stop")

        monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "runtime"))
        engine = SlowEngine()
        app = FastAPI()
        app.state.engine = engine
        app.state.bus = None
        for router in create_agent_manager_router(manager):
            app.include_router(router)

        agent = manager.create_agent(name="stream-race", agent_type="simple")
        url = f"/v1/managed-agents/{agent['id']}/messages"

        def send(client):
            return client.post(url, json={"content": "hello", "stream": True})

        client1 = TestClient(app)
        client2 = TestClient(app)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(send, client1)
            assert engine.first_started.wait(5)
            second = pool.submit(send, client2)
            try:
                assert not engine.second_started.wait(0.5)
                second_response = second.result(timeout=5)
                assert second_response.status_code == 409
            finally:
                engine.release.set()

            first_response = first.result(timeout=10)

        assert first_response.status_code == 200
        assert engine.calls == 1
        assert manager.get_agent(agent["id"])["status"] == "idle"

    def test_stream_initialization_failure_releases_tick_guard(self, manager):
        """A stream setup error must not leave the agent marked as running."""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient as TC

        from openjarvis.server.agent_manager_routes import (
            create_agent_manager_router,
        )

        app = FastAPI()
        app.state.engine = MagicMock()
        app.state.bus = None
        for router in create_agent_manager_router(manager):
            app.include_router(router)
        client = TC(app, raise_server_exceptions=False)

        agent = manager.create_agent(name="stream-init-error", agent_type="simple")
        with patch(
            "openjarvis.server.agent_manager_routes._stream_managed_agent",
            new=AsyncMock(side_effect=RuntimeError("stream setup failed")),
        ):
            resp = client.post(
                f"/v1/managed-agents/{agent['id']}/messages",
                json={"content": "fail during setup", "stream": True},
            )

        assert resp.status_code == 500
        assert manager.get_agent(agent["id"])["status"] == "idle"


@pytest.mark.skipif(not HAS_FASTAPI, reason="fastapi not installed")
class TestResolveToolSpecs:
    """Unit tests for _resolve_tool_specs — converts template string
    tool names into OpenAI-format function specs so the engine can
    actually bind them to the model.
    """

    @pytest.fixture
    def _registered_tools(self):
        """Re-register tools after the autouse conftest fixture clears them."""
        import importlib
        import sys

        from openjarvis.core.registry import ToolRegistry

        for mod_name in list(sys.modules):
            if (
                mod_name.startswith("openjarvis.tools.")
                and not mod_name.endswith("_stubs")
                and not mod_name.endswith("agent_tools")
            ):
                try:
                    importlib.reload(sys.modules[mod_name])
                except Exception:
                    pass
        yield ToolRegistry

    def test_string_names_resolve_to_openai_specs(self, _registered_tools):
        from openjarvis.server.agent_manager_routes import _resolve_tool_specs

        specs = _resolve_tool_specs(["file_read", "think"])
        assert len(specs) == 2
        names = [s["function"]["name"] for s in specs]
        assert "file_read" in names
        assert "think" in names
        for s in specs:
            assert s["type"] == "function"
            assert "description" in s["function"]
            assert "parameters" in s["function"]

    def test_unknown_names_dropped(self, _registered_tools):
        from openjarvis.server.agent_manager_routes import _resolve_tool_specs

        specs = _resolve_tool_specs(["file_read", "nonexistent_tool_xyz"])
        assert len(specs) == 1
        assert specs[0]["function"]["name"] == "file_read"

    def test_dict_entries_passed_through(self, _registered_tools):
        from openjarvis.server.agent_manager_routes import _resolve_tool_specs

        full_spec = {
            "type": "function",
            "function": {
                "name": "custom",
                "description": "x",
                "parameters": {"type": "object"},
            },
        }
        specs = _resolve_tool_specs([full_spec, "file_read"])
        assert len(specs) == 2
        assert specs[0] is full_spec

    def test_empty_and_none_return_empty_list(self):
        from openjarvis.server.agent_manager_routes import _resolve_tool_specs

        assert _resolve_tool_specs(None) == []
        assert _resolve_tool_specs([]) == []


class TestLightweightSystemEngineResolution:
    """Regression for #477 / #514: the managed-agent lightweight system must
    resolve the user's *configured* engine (preferred_engine, else
    engine.default), not a hardcoded OllamaEngine. We assert the key passed to
    ``get_engine`` — captured before the system is built — rather than the final
    (telemetry-wrapped) engine object.
    """

    @staticmethod
    def _cfg(preferred, default):
        # context_from_memory absent on .agent -> memory backend resolves to None
        return SimpleNamespace(
            intelligence=SimpleNamespace(preferred_engine=preferred),
            engine=SimpleNamespace(default=default, ollama=SimpleNamespace(host="")),
            agent=SimpleNamespace(),
        )

    def _capture_get_engine(self, monkeypatch):
        captured = {}

        def fake_get_engine(cfg, key):
            captured["key"] = key
            return ("resolved", MagicMock())

        monkeypatch.setattr("openjarvis.engine._discovery.get_engine", fake_get_engine)
        return captured

    def test_resolves_preferred_engine_over_default(self, monkeypatch):
        pytest.importorskip("fastapi")
        from openjarvis.server import agent_manager_routes as amr

        captured = self._capture_get_engine(monkeypatch)
        amr._make_lightweight_system(
            engine=MagicMock(), model="m", config=self._cfg("vllm", "ollama")
        )
        assert captured["key"] == "vllm"

    def test_falls_back_to_engine_default_without_preference(self, monkeypatch):
        pytest.importorskip("fastapi")
        from openjarvis.server import agent_manager_routes as amr

        captured = self._capture_get_engine(monkeypatch)
        amr._make_lightweight_system(
            engine=MagicMock(), model="m", config=self._cfg(None, "llamacpp")
        )
        assert captured["key"] == "llamacpp"

    def test_instrumented_engine_uses_runtime_event_bus(self, monkeypatch):
        pytest.importorskip("fastapi")
        from openjarvis.core.events import EventBus
        from openjarvis.server import agent_manager_routes as amr
        from openjarvis.telemetry import instrumented_engine

        resolved_engine = MagicMock()
        wrapped_engine = MagicMock()
        runtime_bus = EventBus()
        runtime = SimpleNamespace(
            bus=runtime_bus,
            memory_backend=object(),
            channel_backend=None,
            channel_bridge=None,
            knowledge_db_path=None,
        )
        monkeypatch.setattr(
            "openjarvis.engine._discovery.get_engine",
            MagicMock(return_value=("resolved", resolved_engine)),
        )
        instrumented = MagicMock(return_value=wrapped_engine)
        monkeypatch.setattr(instrumented_engine, "InstrumentedEngine", instrumented)

        system = amr._make_lightweight_system(
            engine=MagicMock(),
            model="m",
            config=self._cfg("vllm", "ollama"),
            runtime=runtime,
        )

        instrumented.assert_called_once_with(resolved_engine, runtime_bus)
        assert system.engine is wrapped_engine

    def test_caches_tool_memory_backend_when_prompt_context_is_disabled(
        self,
        monkeypatch,
    ):
        pytest.importorskip("fastapi")
        from openjarvis.server import agent_manager_routes as amr

        backend = object()
        resolver = MagicMock(return_value=backend)
        monkeypatch.setattr(amr, "_resolve_memory_backend", resolver)
        config = SimpleNamespace(
            agent=SimpleNamespace(context_from_memory=False),
            memory=SimpleNamespace(default_backend="sqlite", db_path="memory.db"),
        )
        runtime = SimpleNamespace(
            memory_backend=None,
            _owns_memory_backend=False,
            channel_backend=None,
            channel_bridge=None,
            knowledge_db_path=None,
        )

        system = amr._LightweightSystem(
            engine=MagicMock(),
            model="m",
            config=config,
            runtime=runtime,
        )

        resolver.assert_called_once_with(config)
        assert system.memory_backend is backend
        assert runtime.memory_backend is backend
        assert runtime._owns_memory_backend is True

    def test_lightweight_system_carries_runtime_policy_and_limiter(self):
        from openjarvis.server import agent_manager_routes as amr

        policy = object()
        limiter = object()
        runtime = SimpleNamespace(
            capability_policy=policy,
            rate_limiter=limiter,
            memory_backend=object(),
            channel_backend=None,
            channel_bridge=None,
            knowledge_db_path=None,
        )

        system = amr._LightweightSystem(
            engine=MagicMock(),
            model="m",
            config=SimpleNamespace(),
            runtime=runtime,
        )

        assert system.capability_policy is policy
        assert system.rate_limiter is limiter

    def test_memory_backend_lazy_init_is_synchronized(self, monkeypatch):
        pytest.importorskip("fastapi")
        from openjarvis.server import agent_manager_routes as amr

        backend = object()
        resolver_calls = 0
        calls_lock = threading.Lock()
        duplicate_entered = threading.Event()
        start = threading.Barrier(8)

        def _resolve(config):
            nonlocal resolver_calls
            with calls_lock:
                resolver_calls += 1
                call_number = resolver_calls
                if call_number > 1:
                    duplicate_entered.set()
            # A check-then-create race lets another worker enter while the
            # first resolver is blocked here. The locked implementation times
            # out once, publishes the backend, and all other workers reuse it.
            if call_number == 1:
                duplicate_entered.wait(timeout=0.2)
            return backend

        monkeypatch.setattr(amr, "_resolve_memory_backend", _resolve)
        config = SimpleNamespace()
        runtime = SimpleNamespace(
            memory_backend=None,
            _owns_memory_backend=False,
            _managed_runtime_stopping=False,
        )

        def _get_backend():
            start.wait(timeout=2)
            return amr._get_or_create_memory_backend(runtime, config)

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: _get_backend(), range(8)))

        assert resolver_calls == 1
        assert results == [backend] * 8
        assert runtime.memory_backend is backend
        assert runtime._owns_memory_backend is True


def test_preloaded_mcp_tools_apply_read_only_filter(monkeypatch, tmp_path):
    from openjarvis.core.types import ToolResult
    from openjarvis.server import agent_manager_routes as amr
    from openjarvis.tools._stubs import BaseTool, ToolSpec

    class _PreloadedTool(BaseTool):
        def __init__(self, name: str) -> None:
            self.tool_id = name
            self._name = name

        @property
        def spec(self) -> ToolSpec:
            return ToolSpec(
                name=self._name,
                description="preloaded",
                metadata={
                    "_openjarvis_source": "mcp",
                    "_openjarvis_mcp_server": "homeassistant",
                },
            )

        def execute(self, **params):
            return ToolResult(tool_name=self._name, content="ok")

    cfg = SimpleNamespace(
        tools=SimpleNamespace(
            mcp=SimpleNamespace(
                enabled=True,
                servers=json.dumps(
                    [
                        {
                            "name": "homeassistant",
                            "url": "http://localhost:8123/api/mcp",
                            "read_only": True,
                        }
                    ]
                ),
            )
        ),
        _config_dir=tmp_path,
    )
    monkeypatch.setattr(
        "openjarvis.core.config.load_config",
        lambda: cfg,
    )
    monkeypatch.setattr(
        "openjarvis.core.config.resolve_mcp_servers",
        lambda blob, config_dir: json.loads(blob),
    )

    app_state = SimpleNamespace(
        mcp_tools=[
            _PreloadedTool("ha_search"),
            _PreloadedTool("ha_call_write_tool"),
        ],
        _managed_runtime_stopping=False,
        _mcp_read_only_server_names={"homeassistant"},
    )

    openai_tools, adapters = amr._get_mcp_tools_locked(app_state)
    names = [item["function"]["name"] for item in openai_tools]

    assert names == ["ha_search"]
    assert set(adapters) == {"ha_search"}
