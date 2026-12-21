"""Tests for extended API routes."""

import inspect
from types import SimpleNamespace

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI, HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from openjarvis.core.events import EventBus, EventType  # noqa: E402
from openjarvis.security.capabilities import CapabilityPolicy  # noqa: E402
from openjarvis.server.api_routes import (  # noqa: E402
    _memory_requester_namespace,
    include_all_routes,
    memory_index,
    memory_search,
    memory_stats,
    memory_store,
)


def _make_app():
    app = FastAPI()
    include_all_routes(app)
    return app


def test_upload_namespace_rejects_household_shared_principal():
    from openjarvis.server.upload_router import _upload_namespace

    request = SimpleNamespace(
        state=SimpleNamespace(requester_id="household:shared"),
        app=SimpleNamespace(state=SimpleNamespace(api_key="")),
    )

    with pytest.raises(HTTPException) as exc:
        _upload_namespace(request)  # type: ignore[arg-type]

    assert exc.value.status_code == 403


def test_upload_namespace_allows_explicit_household_shared_namespace():
    from openjarvis.server.upload_router import _upload_namespace

    request = SimpleNamespace(
        state=SimpleNamespace(
            requester_id="household:shared",
            shared_namespace="household:shared",
            owner_id="alice",
        ),
        app=SimpleNamespace(state=SimpleNamespace(api_key="")),
    )

    assert _upload_namespace(request) == "household:shared"


@pytest.mark.parametrize(
    "requester_id",
    [
        "household:shared",
        "shared:family",
        "synthetic:probe",
        "process:scheduled",
        "daemon:cron",
        "worker:operative",
    ],
)
def test_memory_namespace_rejects_shared_and_synthetic_principals(requester_id):
    request = SimpleNamespace(
        state=SimpleNamespace(requester_id=requester_id),
        app=SimpleNamespace(state=SimpleNamespace(api_key="shared-key")),
    )

    with pytest.raises(HTTPException) as exc:
        _memory_requester_namespace(request)  # type: ignore[arg-type]

    assert exc.value.status_code == 403


def test_shared_api_key_cannot_access_personal_chat():
    app = FastAPI()
    from openjarvis.server.routes import router

    app.include_router(router)
    app.state.engine = SimpleNamespace()
    app.state.api_key = "shared-key"

    @app.middleware("http")
    async def shared_identity(request, call_next):
        request.state.requester_id = "rest:key:test-fingerprint"
        request.state.owner_id = "rest:key:test-fingerprint"
        request.state.chat_id = "rest:rest:key:test-fingerprint"
        request.state.correlation_id = "test-correlation"
        return await call_next(request)

    client = TestClient(app)
    response = client.post(
        "/v1/chat/completions",
        json={
            "model": "test-model",
            "messages": [{"role": "user", "content": "hello"}],
            "stream": False,
        },
    )
    assert response.status_code == 403


def test_shared_api_key_cannot_spawn_legacy_agent():
    from openjarvis.tools.agent_tools import _SPAWNED_AGENTS

    app = FastAPI()
    include_all_routes(app)
    app.state.api_key = "shared-key"

    @app.middleware("http")
    async def shared_identity(request, call_next):
        request.state.requester_id = "rest:key:test-fingerprint"
        request.state.owner_id = "rest:key:test-fingerprint"
        request.state.chat_id = "rest:rest:key:test-fingerprint"
        request.state.correlation_id = "test-correlation"
        return await call_next(request)

    _SPAWNED_AGENTS.clear()
    client = TestClient(app)
    response = client.post(
        "/v1/agents",
        json={"agent_type": "simple"},
    )
    assert response.status_code in (400, 403)
    assert _SPAWNED_AGENTS == {}


class TestAgentRoutes:
    def test_list_agents(self):
        client = TestClient(_make_app())
        resp = client.get("/v1/agents")
        assert resp.status_code == 200
        data = resp.json()
        assert "registered" in data
        assert "running" in data

    def test_create_agent(self):
        client = TestClient(_make_app())
        resp = client.post("/v1/agents", json={"agent_type": "simple"})
        # May succeed or fail depending on agent_tools availability
        assert resp.status_code in (200, 501)

    def test_kill_nonexistent(self):
        client = TestClient(_make_app())
        resp = client.delete("/v1/agents/nonexistent")
        assert resp.status_code in (404, 501)

    def test_admin_lifecycle_is_capability_gated_before_mutation(self):
        from openjarvis.tools.agent_tools import _SPAWNED_AGENTS

        app = _make_app()
        app.state.bus = EventBus(record_history=True)
        app.state.capability_policy = CapabilityPolicy(default_deny=True)
        app.state.rate_limiter = None
        _SPAWNED_AGENTS.pop("forbidden-api-agent", None)

        resp = TestClient(app).post(
            "/v1/agents",
            json={
                "agent_type": "simple",
                "agent_id": "forbidden-api-agent",
            },
        )

        assert resp.status_code == 403
        assert "forbidden-api-agent" not in _SPAWNED_AGENTS
        denied = [
            event
            for event in app.state.bus.history
            if event.event_type == EventType.CAPABILITY_DENIED
        ]
        assert denied[-1].data == {
            "agent_id": "server:api",
            "capability": "system:admin",
            "tool": "agent_spawn",
        }

    def test_agent_listing_is_capability_gated_before_disclosure(self):
        from openjarvis.tools.agent_tools import _SPAWNED_AGENTS

        app = _make_app()
        app.state.bus = EventBus(record_history=True)
        app.state.capability_policy = CapabilityPolicy(default_deny=True)
        app.state.rate_limiter = None
        _SPAWNED_AGENTS["private-api-agent"] = {
            "agent_id": "private-api-agent",
            "agent_type": "simple",
            "status": "running",
            "created_at": 0.0,
        }
        try:
            resp = TestClient(app).get("/v1/agents")
        finally:
            _SPAWNED_AGENTS.pop("private-api-agent", None)

        assert resp.status_code == 403
        assert "private-api-agent" not in resp.text
        assert any(
            event.event_type == EventType.CAPABILITY_DENIED
            and event.data
            == {
                "agent_id": "server:api",
                "capability": "system:admin",
                "tool": "agent_list",
            }
            for event in app.state.bus.history
        )

    def test_admin_lifecycle_is_rate_limited_before_mutation(self):
        from openjarvis.tools.agent_tools import _SPAWNED_AGENTS

        class _DenyLimiter:
            def __init__(self) -> None:
                self.keys = []

            def check(self, key: str):
                self.keys.append(key)
                return False, 2.5

        app = _make_app()
        app.state.bus = EventBus(record_history=True)
        policy = CapabilityPolicy(default_deny=True)
        policy.grant("server:api", "system:admin")
        limiter = _DenyLimiter()
        app.state.capability_policy = policy
        app.state.rate_limiter = limiter
        _SPAWNED_AGENTS.pop("limited-api-agent", None)

        resp = TestClient(app).post(
            "/v1/agents",
            json={"agent_type": "simple", "agent_id": "limited-api-agent"},
        )

        assert resp.status_code == 429
        assert "limited-api-agent" not in _SPAWNED_AGENTS
        assert limiter.keys == ["server:api:agent_spawn"]
        assert any(
            event.event_type == EventType.RATE_LIMITED
            and event.data["agent_id"] == "server:api"
            for event in app.state.bus.history
        )

    def test_agent_listing_is_rate_limited_before_disclosure(self):
        class _DenyLimiter:
            def __init__(self) -> None:
                self.keys = []

            def check(self, key: str):
                self.keys.append(key)
                return False, 2.5

        app = _make_app()
        app.state.bus = EventBus(record_history=True)
        policy = CapabilityPolicy(default_deny=True)
        policy.grant("server:api", "system:admin")
        limiter = _DenyLimiter()
        app.state.capability_policy = policy
        app.state.rate_limiter = limiter

        resp = TestClient(app).get("/v1/agents")

        assert resp.status_code == 429
        assert limiter.keys == ["server:api:agent_list"]
        assert any(
            event.event_type == EventType.RATE_LIMITED
            and event.data["agent_id"] == "server:api"
            and event.data["tool"] == "agent_list"
            for event in app.state.bus.history
        )


class TestMemoryRoutes:
    # SQLite fallback keeps memory usable without the native extension. 500/503
    # remain acceptable only for genuinely broken backend/config conditions.
    _BACKEND_OPTIONAL = (200,)

    def test_blocking_memory_handlers_use_starlette_threadpool(self):
        """Sync endpoints are automatically dispatched to worker threads."""
        for handler in (memory_store, memory_search, memory_stats, memory_index):
            assert not inspect.iscoroutinefunction(handler)

    def test_search(self):
        client = TestClient(_make_app())
        resp = client.post("/v1/memory/search", json={"query": "test"})
        # May fail if SQLite not set up, that's ok
        assert resp.status_code in self._BACKEND_OPTIONAL

    def test_stats(self):
        client = TestClient(_make_app())
        resp = client.get("/v1/memory/stats")
        assert resp.status_code in self._BACKEND_OPTIONAL

    def test_shared_api_key_cannot_access_personal_memory(self):
        app = FastAPI()
        include_all_routes(app)
        app.state.api_key = "shared-key"

        @app.middleware("http")
        async def shared_identity(request, call_next):
            request.state.requester_id = "rest:key:test-fingerprint"
            return await call_next(request)

        client = TestClient(app)
        assert (
            client.post(
                "/v1/memory/search",
                json={"query": "private"},
            ).status_code
            == 403
        )

    @pytest.mark.parametrize(
        ("path", "payload"),
        [
            ("store", {"content": "must not persist"}),
            ("index", {"path": "."}),
        ],
    )
    def test_synthetic_principal_cannot_write_personal_memory(self, path, payload):
        app = FastAPI()
        include_all_routes(app)
        app.state.api_key = "shared-key"

        @app.middleware("http")
        async def synthetic_identity(request, call_next):
            request.state.requester_id = "synthetic:scheduled"
            return await call_next(request)

        client = TestClient(app)
        resp = client.post(f"/v1/memory/{path}", json=payload)
        assert resp.status_code == 403


class TestMemorySQLiteFallback:
    """Regression: missing Rust acceleration must use the SQLite fallback."""

    @staticmethod
    def _client(monkeypatch):
        # Force the same failure mode as a venv without the compiled extension.
        def _boom():
            raise ImportError("No module named 'openjarvis_rust'")

        import openjarvis._rust_bridge as bridge

        monkeypatch.setattr(bridge, "get_rust_module", _boom)
        return TestClient(_make_app())

    def test_store_uses_sqlite_fallback(self, monkeypatch):
        client = self._client(monkeypatch)
        resp = client.post("/v1/memory/store", json={"content": "hi"})
        assert resp.status_code == 200
        assert resp.json()["status"] == "stored"

    def test_index_uses_sqlite_fallback(self, monkeypatch, tmp_path):
        (tmp_path / "note.txt").write_text("hello world some content here")
        monkeypatch.setenv("OPENJARVIS_WORKSPACE", str(tmp_path))
        client = self._client(monkeypatch)
        resp = client.post("/v1/memory/index", json={"path": str(tmp_path)})
        assert resp.status_code == 200
        assert resp.json()["status"] in ("indexed", "ok")

    def test_config_reports_sqlite_fallback(self, monkeypatch):
        client = self._client(monkeypatch)
        resp = client.get("/v1/memory/config")
        assert resp.status_code == 200
        data = resp.json()
        assert data["available"] is True
        assert data["backend_type"] == "sqlite"


class TestBudgetRoutes:
    def test_get_budget(self):
        client = TestClient(_make_app())
        resp = client.get("/v1/budget")
        assert resp.status_code == 200
        data = resp.json()
        assert "limits" in data
        assert "usage" in data

    def test_set_limits(self):
        client = TestClient(_make_app())
        resp = client.put("/v1/budget/limits", json={"max_tokens_per_day": 100000})
        assert resp.status_code == 200
        assert resp.json()["limits"]["max_tokens_per_day"] == 100000


class TestMetricsRoute:
    def test_metrics_endpoint(self, tmp_path, monkeypatch):
        """An isolated empty config dir returns the exact no-data response.

        Pinning ``DEFAULT_CONFIG_DIR`` keeps the test independent of the
        machine's real telemetry database and makes any other response a
        regression rather than accepting all possible production states.
        """
        monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))

        client = TestClient(_make_app())
        resp = client.get("/metrics")
        assert resp.status_code == 200
        assert resp.text == "# no telemetry data\n"
        assert resp.headers["content-type"].startswith("text/plain")

    def test_metrics_endpoint_reports_real_stats(self, tmp_path, monkeypatch):
        """Regression for #760: /metrics must report actual aggregated
        stats instead of silently falling back to the placeholder text.

        The handler called ``stats.get(...)`` on ``AggregatedStats``, a
        dataclass with no ``.get()`` method -- every real request raised
        ``AttributeError``, caught by the broad ``except Exception`` and
        papered over as "No metrics available", even with real telemetry
        data present in ``telemetry.db``.
        """
        import time

        from openjarvis.core.types import TelemetryRecord
        from openjarvis.telemetry.store import TelemetryStore

        monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))

        db_path = tmp_path / "telemetry.db"
        store = TelemetryStore(db_path)
        store.record(
            TelemetryRecord(
                timestamp=time.time(),
                model_id="test-model",
                engine="ollama",
                prompt_tokens=10,
                completion_tokens=5,
                total_tokens=15,
                latency_seconds=2.0,
                cost_usd=0.001,
            )
        )
        store.close()

        client = TestClient(_make_app())
        resp = client.get("/metrics")
        assert resp.status_code == 200
        assert "No metrics available" not in resp.text
        assert "openjarvis_requests_total 1" in resp.text
        assert "openjarvis_tokens_total 15" in resp.text
        assert "openjarvis_latency_avg_ms 2000" in resp.text

    def test_metrics_endpoint_empty_db_no_division_by_zero(self, tmp_path, monkeypatch):
        """An existing but empty telemetry.db (total_calls=0) must not
        raise ZeroDivisionError when computing average latency."""
        from openjarvis.telemetry.store import TelemetryStore

        monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))

        db_path = tmp_path / "telemetry.db"
        TelemetryStore(db_path).close()  # creates the schema, no records

        client = TestClient(_make_app())
        resp = client.get("/metrics")
        assert resp.status_code == 200
        assert "No metrics available" not in resp.text
        assert "openjarvis_requests_total 0" in resp.text
        assert "openjarvis_latency_avg_ms 0" in resp.text

    def test_metrics_endpoint_uses_active_app_telemetry_path(self, tmp_path):
        import time

        from openjarvis.core.types import TelemetryRecord
        from openjarvis.telemetry.store import TelemetryStore

        db_path = tmp_path / "runtime" / "custom-telemetry.sqlite"
        store = TelemetryStore(db_path)
        store.record(
            TelemetryRecord(
                timestamp=time.time(),
                model_id="configured-model",
                engine="ollama",
                prompt_tokens=4,
                completion_tokens=3,
                total_tokens=7,
                latency_seconds=0.5,
                cost_usd=0.0,
            )
        )
        store.close()

        app = _make_app()
        app.state.config = SimpleNamespace(
            telemetry=SimpleNamespace(db_path=str(db_path))
        )
        resp = TestClient(app).get("/metrics")

        assert resp.status_code == 200
        assert "openjarvis_requests_total 1" in resp.text
        assert "openjarvis_tokens_total 7" in resp.text
        assert "openjarvis_latency_avg_ms 500" in resp.text


class TestSkillRoutes:
    def test_list_skills(self):
        client = TestClient(_make_app())
        resp = client.get("/v1/skills")
        assert resp.status_code == 200
        assert "skills" in resp.json()


class TestSessionRoutes:
    def test_list_sessions(self):
        client = TestClient(_make_app())
        resp = client.get("/v1/sessions")
        assert resp.status_code == 200

    def test_session_list_get_is_requester_isolated(
        self,
        tmp_path,
    ):
        from openjarvis.core.config import JarvisConfig
        from openjarvis.sessions.session import SessionStore

        app = FastAPI()
        include_all_routes(app)

        config = JarvisConfig()
        config.analytics.enabled = False
        config.traces.enabled = False
        config.sessions.db_path = str(tmp_path / "sessions.db")
        app.state.config = config
        app.state.api_key = "test-key"

        @app.middleware("http")
        async def test_identity(request, call_next):
            principal = request.headers.get("X-Test-Principal", "")
            if principal:
                request.state.requester_id = principal
            response = await call_next(request)
            return response

        store = SessionStore(
            db_path=config.sessions.db_path,
            max_age_hours=config.sessions.max_age_hours,
            consolidation_threshold=config.sessions.consolidation_threshold,
        )
        alice = store.get_or_create("alice")
        bob = store.get_or_create("bob")
        store.save_message(alice.session_id, "user", "Alice secret")
        store.save_message(bob.session_id, "user", "Bob secret")
        store.share_with(alice.session_id, ["bob"])
        store.close()

        client = TestClient(app)

        alice_list = client.get(
            "/v1/sessions",
            headers={"X-Test-Principal": "alice"},
        )
        assert alice_list.status_code == 200
        alice_ids = {item["session_id"] for item in alice_list.json()["sessions"]}
        assert alice.session_id in alice_ids
        assert bob.session_id not in alice_ids

        bob_list = client.get(
            "/v1/sessions",
            headers={"X-Test-Principal": "bob"},
        )
        assert bob_list.status_code == 200
        bob_ids = {item["session_id"] for item in bob_list.json()["sessions"]}
        assert alice.session_id in bob_ids
        assert bob.session_id in bob_ids

        assert (
            client.get(
                f"/v1/sessions/{alice.session_id}",
                headers={"X-Test-Principal": "bob"},
            ).status_code
            == 200
        )
        assert (
            client.get(
                f"/v1/sessions/{alice.session_id}",
                headers={"X-Test-Principal": "mallory"},
            ).status_code
            == 404
        )


class TestTraceRoutes:
    def test_list_traces(self):
        client = TestClient(_make_app())
        resp = client.get("/v1/traces")
        assert resp.status_code == 200

    def test_trace_list_get_are_requester_scoped(self, tmp_path):
        from openjarvis.core.types import Trace
        from openjarvis.traces.store import TraceStore

        app = FastAPI()
        include_all_routes(app)
        app.state.api_key = "test-key"

        @app.middleware("http")
        async def requester_identity(request, call_next):
            request.state.requester_id = request.headers.get("X-Test-Principal", "")
            return await call_next(request)

        store = TraceStore(tmp_path / "traces.db")
        app.state.trace_store = store
        alice = Trace(
            trace_id="trace-alice",
            query="alice secret",
            result="a",
            owner_id="alice",
            requester_id="alice",
        )
        bob = Trace(
            trace_id="trace-bob",
            query="bob secret",
            result="b",
            owner_id="bob",
            requester_id="bob",
        )
        store.save(alice)
        store.save(bob)

        client = TestClient(app)
        try:
            alice_list = client.get(
                "/v1/traces",
                headers={"X-Test-Principal": "alice"},
            )
            assert alice_list.status_code == 200
            ids = {item["id"] for item in alice_list.json()["traces"]}
            assert "trace-alice" in ids
            assert "trace-bob" not in ids

            assert (
                client.get(
                    "/v1/traces/trace-bob",
                    headers={"X-Test-Principal": "alice"},
                ).status_code
                == 404
            )
            assert (
                client.get(
                    "/v1/traces/trace-alice",
                    headers={"X-Test-Principal": "alice"},
                ).status_code
                == 200
            )
            assert (
                client.get(
                    "/v1/traces",
                    headers={"X-Test-Principal": "rest:key:shared"},
                ).status_code
                == 403
            )
        finally:
            store.close()

    def test_serialised_steps_have_viewer_fields(self):
        from openjarvis.core.types import StepType, Trace, TraceStep
        from openjarvis.server.api_routes import _serialise_trace

        trace = Trace(
            query="q",
            steps=[
                TraceStep(
                    step_type=StepType.GENERATE,
                    timestamp=1.0,
                    duration_seconds=1.2345,
                    input={"model": "m"},
                    output={"content": "hi", "tool_calls": []},
                    metadata={"ttft": 0.5},
                ),
                TraceStep(step_type=StepType.RESPOND, timestamp=2.0),
            ],
        )

        steps = _serialise_trace(trace)["steps"]

        assert steps[0]["step_type"] == "generate"
        assert steps[0]["duration_ms"] == 1234
        assert steps[0]["data"] == {"model": "m", "content": "hi", "ttft": 0.5}
        assert steps[0]["output"] == {"content": "hi", "tool_calls": []}
        assert steps[1]["duration_ms"] == 0
        assert steps[1]["data"] == {}


class TestFeedbackRoutes:
    def test_feedback_updates_are_requester_owner_scoped(self, tmp_path):
        from openjarvis.core.types import Trace
        from openjarvis.traces.store import TraceStore

        app = FastAPI()
        include_all_routes(app)
        app.state.api_key = "test-key"

        @app.middleware("http")
        async def requester_identity(request, call_next):
            requester = request.headers.get("X-Test-Principal", "")
            owner = request.headers.get("X-Test-Owner", "")
            request.state.requester_id = requester
            request.state.owner_id = owner or requester
            return await call_next(request)

        store = TraceStore(tmp_path / "traces-feedback.db")
        app.state.trace_store = store
        store.save(
            Trace(
                trace_id="trace-alice",
                query="alice",
                owner_id="alice",
                requester_id="alice",
            )
        )
        store.save(
            Trace(
                trace_id="trace-bob",
                query="bob",
                owner_id="bob",
                requester_id="bob",
            )
        )

        client = TestClient(app)
        try:
            own = client.post(
                "/v1/feedback",
                headers={"X-Test-Principal": "alice"},
                json={"trace_id": "trace-alice", "score": 0.9},
            )
            assert own.status_code == 200

            cross_owner = client.post(
                "/v1/feedback",
                headers={"X-Test-Principal": "alice"},
                json={"trace_id": "trace-bob", "score": 0.1},
            )
            assert cross_owner.status_code == 404

            alice_trace = store.get(
                "trace-alice",
                owner_id="alice",
                requester_id="alice",
            )
            bob_trace = store.get(
                "trace-bob",
                owner_id="bob",
                requester_id="bob",
            )
            assert alice_trace is not None
            assert bob_trace is not None
            assert alice_trace.feedback == pytest.approx(0.9)
            assert bob_trace.feedback is None
        finally:
            store.close()
