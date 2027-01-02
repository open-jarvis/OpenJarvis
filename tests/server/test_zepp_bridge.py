"""Tests for the Zepp bridge router (watch/phone as remote control)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

pytest.importorskip("fastapi", reason="openjarvis[server] not installed")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server.zepp_bridge import create_zepp_bridge_router


def _make_app(*, with_agent: bool = True) -> FastAPI:
    app = FastAPI()
    app.include_router(create_zepp_bridge_router())
    if with_agent:
        agent = MagicMock()
        agent.run.return_value = SimpleNamespace(content="pong")
        app.state.agent = agent
    return app


@pytest.fixture
def client() -> TestClient:
    return TestClient(_make_app())


class TestStatus:
    def test_status_reports_enabled_and_agent(self, client):
        resp = client.get("/v1/zepp/status")
        assert resp.status_code == 200
        body = resp.json()
        assert body["enabled"] is True
        assert body["device_count"] == 0
        assert body["has_agent"] is True
        assert body["env_token_configured"] is False


class TestPing:
    def test_ping(self, client):
        assert client.get("/zepp/ping").json() == {"ok": True}


class TestPairing:
    def test_pair_returns_token(self, client):
        resp = client.post("/v1/zepp/pair", json={"device_name": "Amazfit GTR"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["device_id"]
        assert body["token"]
        assert body["created_at"]

        # Device shows up in the list with its name.
        devices = client.get("/v1/zepp/devices").json()["devices"]
        assert [d["device_id"] for d in devices] == [body["device_id"]]
        assert devices[0]["name"] == "Amazfit GTR"

    def test_revoke(self, client):
        device_id = client.post(
            "/v1/zepp/pair", json={"device_name": "Watch"}
        ).json()["device_id"]

        resp = client.delete(f"/v1/zepp/devices/{device_id}")
        assert resp.status_code == 200
        assert client.get("/v1/zepp/devices").json()["devices"] == []

    def test_revoke_unknown(self, client):
        assert client.delete("/v1/zepp/devices/nope").status_code == 404


class TestCommand:
    def _paired_token(self, client: TestClient) -> str:
        return client.post(
            "/v1/zepp/pair", json={"device_name": "Watch"}
        ).json()["token"]

    def test_command_with_paired_token(self, client):
        token = self._paired_token(client)
        resp = client.post(
            "/zepp/command",
            json={"text": "ping"},
            headers={"X-Zepp-Token": token},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["reply"] == "pong"
        assert body["device_id"]

    def test_command_missing_token(self, client):
        resp = client.post("/zepp/command", json={"text": "ping"})
        assert resp.status_code == 401

    def test_command_bad_token(self, client):
        resp = client.post(
            "/zepp/command",
            json={"text": "ping"},
            headers={"X-Zepp-Token": "wrong"},
        )
        assert resp.status_code == 401

    def test_command_empty_text(self, client):
        token = self._paired_token(client)
        resp = client.post(
            "/zepp/command",
            json={"text": "   "},
            headers={"X-Zepp-Token": token},
        )
        assert resp.status_code == 400

    def test_command_env_token_fallback(self, client, monkeypatch):
        monkeypatch.setenv("OPENJARVIS_ZEPP_BRIDGE_TOKEN", "shared-secret")
        resp = client.post(
            "/zepp/command",
            json={"text": "ping"},
            headers={"X-Zepp-Token": "shared-secret"},
        )
        assert resp.status_code == 200
        assert resp.json()["device_id"] == "env-token"

    def test_command_no_agent(self):
        client = TestClient(_make_app(with_agent=False))
        token = client.post(
            "/v1/zepp/pair", json={"device_name": "Watch"}
        ).json()["token"]
        resp = client.post(
            "/zepp/command",
            json={"text": "ping"},
            headers={"X-Zepp-Token": token},
        )
        assert resp.status_code == 503


class TestDisabled:
    def test_pair_returns_404_when_disabled(self, monkeypatch):
        monkeypatch.setenv("OPENJARVIS_ZEPP_BRIDGE", "0")
        client = TestClient(_make_app())
        assert client.post("/v1/zepp/pair", json={}).status_code == 404

    def test_status_reports_disabled(self, monkeypatch):
        monkeypatch.setenv("OPENJARVIS_ZEPP_BRIDGE", "off")
        client = TestClient(_make_app())
        assert client.get("/v1/zepp/status").json()["enabled"] is False
