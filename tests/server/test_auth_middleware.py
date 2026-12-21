"""Tests for API key authentication middleware."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

pytest.importorskip("fastapi", reason="openjarvis[server] not installed")

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from openjarvis.server.auth_middleware import (
    AuthMiddleware,
    OriginGuardMiddleware,
)


def _make_app(api_key: str) -> FastAPI:
    app = FastAPI()
    app.add_middleware(AuthMiddleware, api_key=api_key)

    @app.get("/v1/models")
    async def models():
        return {"models": []}

    @app.get("/v1/whoami")
    async def whoami(request: Request):
        return {
            "requester_id": str(
                getattr(getattr(request, "state", None), "requester_id", "") or ""
            )
        }

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.post("/webhooks/twilio")
    async def twilio_webhook():
        return {"status": "received"}

    @app.get("/metrics")
    async def metrics():
        return {"requests": 0}

    return app


@pytest.fixture
def client():
    return TestClient(_make_app("oj_sk_test123"))


def test_public_keyless_server_is_rejected(monkeypatch):
    monkeypatch.delenv("OPENJARVIS_API_KEY", raising=False)
    middleware = object.__new__(AuthMiddleware)
    middleware._api_key = ""
    middleware._auth_revoked = False
    middleware._revoked_api_keys = set()
    middleware._reload_api_key_enabled = False

    request = MagicMock()
    request.url.path = "/v1/models"
    request.client = MagicMock(host="203.0.113.10")
    assert middleware._is_direct_loopback_request(request) is False


def test_revoked_config_key_is_rejected_without_restart(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENJARVIS_API_KEY", raising=False)
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        '[server.auth]\napi_key = "oj_sk_old"\n',
        encoding="utf-8",
    )
    app = FastAPI()
    app.add_middleware(
        AuthMiddleware,
        api_key="oj_sk_old",
        config_path=str(config_path),
        reload_api_key=True,
    )

    @app.get("/v1/models")
    async def models():
        return {"models": []}

    client = TestClient(app)
    assert (
        client.get(
            "/v1/models",
            headers={"Authorization": "Bearer oj_sk_old"},
        ).status_code
        == 200
    )

    config_path.write_text(
        '[server.auth]\napi_key = ""\n',
        encoding="utf-8",
    )
    response = client.get(
        "/v1/models",
        headers={"Authorization": "Bearer oj_sk_old"},
    )
    assert response.status_code == 401


def test_oauth_callback_is_not_bearer_gated():
    assert (
        AuthMiddleware._requires_auth("/v1/connectors/gdrive/oauth/callback") is False
    )


def test_origin_guard_blocks_disallowed_mutation_and_allows_configured_origin():
    app = FastAPI()
    app.state.cors_origins = ["https://allowed.example"]
    app.state.allowed_hosts = ["testserver", "127.0.0.1", "localhost"]
    app.add_middleware(OriginGuardMiddleware)

    @app.post("/mutate")
    async def mutate():
        return {"status": "executed"}

    client = TestClient(app)
    blocked = client.post(
        "/mutate",
        content="simple-cross-origin-body",
        headers={
            "Origin": "https://evil.example",
            "Content-Type": "text/plain",
        },
    )
    allowed = client.post(
        "/mutate",
        headers={"Origin": "https://allowed.example"},
    )
    assert blocked.status_code == 403
    assert allowed.status_code == 200


def test_origin_guard_blocks_disallowed_get_rebinding():
    app = FastAPI()
    app.state.cors_origins = ["http://127.0.0.1:8000"]
    app.state.allowed_hosts = ["testserver", "127.0.0.1", "localhost"]
    app.add_middleware(OriginGuardMiddleware)

    @app.get("/read")
    async def read():
        return {"status": "ok"}

    client = TestClient(app)
    rebinding = client.get(
        "/read",
        headers={
            "Origin": "http://evil.example",
            "Host": "evil.example",
        },
    )
    rebinding_host_only = client.get(
        "/read",
        headers={"Host": "evil.example"},
    )
    allowed = client.get(
        "/read",
        headers={
            "Origin": "http://127.0.0.1:8000",
            "Host": "testserver",
        },
    )
    assert rebinding.status_code == 403
    assert rebinding_host_only.status_code == 403
    assert allowed.status_code == 200


class TestAuthMiddleware:
    def test_create_app_resolves_config_api_key(self):
        from openjarvis.core.config import JarvisConfig
        from openjarvis.server.app import create_app

        config = JarvisConfig()
        config.server.auth.api_key = "oj_sk_config_test"
        config.analytics.enabled = False
        config.traces.enabled = False
        engine = MagicMock()
        engine.health.return_value = True
        engine.list_models.return_value = ["test-model"]

        app = create_app(engine, "test-model", config=config)
        client = TestClient(app)

        assert app.state.api_key == "oj_sk_config_test"
        assert client.get("/v1/models").status_code == 401
        assert (
            client.get(
                "/v1/models",
                headers={"Authorization": "Bearer oj_sk_config_test"},
            ).status_code
            == 200
        )

    def test_rotated_key_rejects_previous_key(self):
        old_client = TestClient(_make_app("oj_sk_old"))
        old_response = old_client.get(
            "/v1/models",
            headers={"Authorization": "Bearer oj_sk_old"},
        )
        assert old_response.status_code == 200

        new_client = TestClient(_make_app("oj_sk_new"))
        assert (
            new_client.get(
                "/v1/models",
                headers={"Authorization": "Bearer oj_sk_old"},
            ).status_code
            == 401
        )
        assert (
            new_client.get(
                "/v1/models",
                headers={"Authorization": "Bearer oj_sk_new"},
            ).status_code
            == 200
        )

    def test_create_app_resolves_environment_api_key_before_middleware(
        self,
        monkeypatch,
    ):
        from openjarvis.core.config import JarvisConfig
        from openjarvis.server.app import create_app

        monkeypatch.setenv("OPENJARVIS_API_KEY", "env-secret")
        config = JarvisConfig()
        config.analytics.enabled = False
        config.traces.enabled = False
        engine = MagicMock()
        engine.health.return_value = True
        engine.list_models.return_value = ["test-model"]

        app = create_app(engine, "test-model", config=config)
        client = TestClient(app)

        assert app.state.api_key == "env-secret"
        assert client.get("/v1/models").status_code == 401
        assert (
            client.get(
                "/v1/models",
                headers={"Authorization": "Bearer env-secret"},
            ).status_code
            == 200
        )

    def test_rejects_missing_auth_header(self, client):
        resp = client.get("/v1/models")
        assert resp.status_code == 401
        assert "missing" in resp.json()["detail"].lower()

    def test_rejects_wrong_key(self, client):
        resp = client.get(
            "/v1/models",
            headers={"Authorization": "Bearer wrong"},
        )
        assert resp.status_code == 401
        assert "invalid" in resp.json()["detail"].lower()

    def test_accepts_valid_key(self, client):
        resp = client.get(
            "/v1/models",
            headers={"Authorization": "Bearer oj_sk_test123"},
        )
        assert resp.status_code == 200

    def test_valid_key_sets_trusted_requester_identity(self, client):
        resp = client.get(
            "/v1/whoami",
            headers={"Authorization": "Bearer oj_sk_test123"},
        )
        assert resp.status_code == 200
        requester_id = resp.json()["requester_id"]
        assert requester_id.startswith("rest:key:")
        assert "oj_sk_test123" not in requester_id

    def test_loopback_valid_key_sets_direct_local_requester_identity(self):
        client = TestClient(
            _make_app("oj_sk_test123"),
            client=("127.0.0.1", 50000),
            base_url="http://127.0.0.1:8000",
        )
        resp = client.get(
            "/v1/whoami",
            headers={"Authorization": "Bearer oj_sk_test123"},
        )
        assert resp.status_code == 200
        assert resp.json()["requester_id"] == "rest:local"

    def test_loopback_peer_with_forwarded_header_remains_shared(self):
        client = TestClient(
            _make_app("oj_sk_test123"),
            client=("127.0.0.1", 50000),
            base_url="http://127.0.0.1:8000",
        )
        resp = client.get(
            "/v1/whoami",
            headers={
                "Authorization": "Bearer oj_sk_test123",
                "X-Forwarded-For": "203.0.113.10",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["requester_id"].startswith("rest:key:")

    def test_configured_public_host_is_allowed(self):
        app = _make_app("oj_sk_test123")
        app.state.allowed_hosts = {"jarvis.example.com"}
        client = TestClient(
            app,
            client=("127.0.0.1", 50000),
            base_url="https://jarvis.example.com",
        )
        resp = client.get(
            "/v1/whoami",
            headers={"Authorization": "Bearer oj_sk_test123"},
        )
        assert resp.status_code == 200

    @pytest.mark.parametrize(
        "header_name",
        [
            "CF-Connecting-IP",
            "True-Client-IP",
            "X-Client-IP",
            "X-Cluster-Client-IP",
            "X-Original-Forwarded-For",
            "Via",
        ],
    )
    def test_additional_proxy_headers_remain_shared(self, header_name):
        client = TestClient(
            _make_app("oj_sk_test123"),
            client=("127.0.0.1", 50000),
            base_url="http://127.0.0.1:8000",
        )
        resp = client.get(
            "/v1/whoami",
            headers={
                "Authorization": "Bearer oj_sk_test123",
                header_name: "203.0.113.10",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["requester_id"].startswith("rest:key:")

    def test_no_key_sets_local_requester_identity(self):
        client = TestClient(_make_app(""))
        resp = client.get("/v1/whoami")
        assert resp.status_code == 200
        assert resp.json()["requester_id"] == "rest:local"

    def test_health_exempt(self, client):
        resp = client.get("/health")
        assert resp.status_code == 200

    def test_webhooks_exempt(self, client):
        resp = client.post("/webhooks/twilio")
        assert resp.status_code == 200

    def test_metrics_requires_auth(self, client):
        resp = client.get("/metrics")
        assert resp.status_code == 401

    def test_metrics_accepts_valid_key(self, client):
        resp = client.get("/metrics", headers={"Authorization": "Bearer oj_sk_test123"})
        assert resp.status_code == 200

    def test_no_key_configured_allows_all(self):
        client = TestClient(_make_app(""))
        resp = client.get("/v1/models")
        assert resp.status_code == 200
        assert client.get("/metrics").status_code == 200

    def test_cors_preflight_exempt(self, client):
        """Regression for #758: browser preflights never carry Authorization,
        so AuthMiddleware must not reject OPTIONS with 401 -- otherwise the
        request never reaches CORSMiddleware and preflight fails outright."""
        resp = client.options(
            "/v1/models",
            headers={
                "Origin": "https://example.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert resp.status_code != 401

    @pytest.mark.parametrize(
        "headers",
        [
            {},
            {"Origin": "https://example.com"},
            {"Access-Control-Request-Method": "GET"},
        ],
    )
    def test_non_preflight_options_still_requires_auth(self, client, headers):
        resp = client.options("/v1/models", headers=headers)
        assert resp.status_code == 401


class TestApiDocsAreGated:
    """The OpenAPI schema and its viewers must not be readable unauthenticated.

    On an exposed deployment they hand an attacker a complete map of every
    route and payload shape, which is useful reconnaissance even though the
    endpoints themselves are protected.
    """

    @pytest.mark.parametrize("path", ["/openapi.json", "/docs", "/redoc"])
    def test_docs_require_auth(self, path):
        app = _make_app("oj_sk_test123")
        with TestClient(app) as c:
            assert c.get(path).status_code == 401

    @pytest.mark.parametrize("path", ["/openapi.json", "/docs"])
    def test_docs_reachable_with_key(self, path):
        app = _make_app("oj_sk_test123")
        with TestClient(app) as c:
            r = c.get(path, headers={"Authorization": "Bearer oj_sk_test123"})
            assert r.status_code == 200

    @pytest.mark.parametrize("path", ["/openapi.json", "/docs"])
    def test_docs_open_when_no_key_configured(self, path):
        """Keyless local use is unchanged — the middleware no-ops without a key."""
        app = _make_app("")
        with TestClient(app) as c:
            assert c.get(path).status_code == 200

    def test_health_stays_open(self):
        app = _make_app("oj_sk_test123")
        with TestClient(app) as c:
            assert c.get("/health").status_code == 200
