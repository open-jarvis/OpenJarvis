"""Tests for /v1/channels endpoints.

Requires the ``[server]`` optional extra (fastapi, uvicorn, pydantic).
Skipped automatically when those packages are not installed.
"""

from __future__ import annotations

from unittest.mock import ANY, MagicMock

import pytest

pytest.importorskip("fastapi", reason="openjarvis[server] not installed")

from openjarvis.channels._stubs import ChannelStatus  # noqa: E402


@pytest.fixture
def mock_engine():
    """Minimal mock engine for app creation."""
    engine = MagicMock()
    engine.engine_id = "mock"
    engine.health.return_value = True
    engine.list_models.return_value = ["test-model"]
    engine.generate.return_value = {
        "content": "Hello!",
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        "model": "test-model",
        "finish_reason": "stop",
    }
    return engine


@pytest.fixture
def mock_bridge():
    """Mock channel bridge."""
    bridge = MagicMock()
    bridge.status.return_value = ChannelStatus.CONNECTED
    bridge.list_channels.return_value = ["slack", "discord", "telegram"]
    bridge.send.return_value = True
    return bridge


@pytest.fixture
def app_with_bridge(mock_engine, mock_bridge):
    """FastAPI app with channel bridge configured."""
    from openjarvis.server.app import create_app

    return create_app(
        mock_engine,
        "test-model",
        channel_bridge=mock_bridge,
    )


@pytest.fixture
def app_without_bridge(mock_engine):
    """FastAPI app without channel bridge."""
    from openjarvis.server.app import create_app

    return create_app(mock_engine, "test-model")


@pytest.fixture
def client_with_bridge(app_with_bridge):
    """Test client with channel bridge."""
    from starlette.testclient import TestClient

    return TestClient(app_with_bridge)


@pytest.fixture
def client_without_bridge(app_without_bridge):
    """Test client without channel bridge."""
    from starlette.testclient import TestClient

    return TestClient(app_without_bridge)


class TestListChannels:
    def test_list_channels_with_bridge(self, client_with_bridge, mock_bridge):
        resp = client_with_bridge.get("/v1/channels")
        assert resp.status_code == 200
        data = resp.json()
        assert data["channels"] == ["slack", "discord", "telegram"]
        assert data["status"] == "connected"

    def test_list_channels_no_bridge(self, client_without_bridge):
        resp = client_without_bridge.get("/v1/channels")
        assert resp.status_code == 200
        data = resp.json()
        assert data["channels"] == []
        assert "not configured" in data.get("message", "").lower()


class TestTelegramActivity:
    def test_lists_telegram_history_for_trusted_local_request(
        self,
        client_with_bridge,
        mock_bridge,
        tmp_path,
    ):
        from openjarvis.server.session_store import SessionStore

        store = SessionStore(db_path=str(tmp_path / "telegram-sessions.db"))
        try:
            store.get_or_create(
                "telegram:user:111",
                "telegram",
                requester_id="telegram:user:111",
                owner_id="telegram:user:111",
            )
            store.append_message(
                "telegram:user:111",
                "telegram",
                "user",
                "incoming",
                requester_id="telegram:user:111",
                owner_id="telegram:user:111",
            )
            store.append_message(
                "telegram:user:111",
                "telegram",
                "assistant",
                "outgoing",
                requester_id="telegram:user:111",
                owner_id="telegram:user:111",
            )
            mock_bridge.session_store = store
            mock_bridge._session_store = store

            resp = client_with_bridge.get(
                "/v1/channels/telegram/activity?limit=20"
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["channel"] == "telegram"
            assert len(data["sessions"]) == 1
            assert [
                item["role"] for item in data["sessions"][0]["conversation_history"]
            ] == ["user", "assistant"]
        finally:
            store.close()


class TestChannelSend:
    def test_send_success(self, client_with_bridge, mock_bridge):
        resp = client_with_bridge.post(
            "/v1/channels/send",
            json={
                "channel": "slack",
                "recipient": "channel-123",
                "content": "Hello from Jarvis",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "sent"
        assert data["channel"] == "slack"
        mock_bridge.send_to.assert_called_once_with(
            "slack",
            "channel-123",
            "Hello from Jarvis",
            conversation_id="",
            requester_id="rest:local",
            chat_id="channel-123",
            correlation_id=ANY,
            owner_id="rest:local",
        )

    def test_telegram_send_requires_native_recipient(
        self,
        client_with_bridge,
        mock_bridge,
    ):
        resp = client_with_bridge.post(
            "/v1/channels/send",
            json={"channel": "telegram", "content": "Hello"},
        )
        assert resp.status_code == 400
        mock_bridge.send.assert_not_called()
        mock_bridge.send_to.assert_not_called()

    def test_telegram_send_uses_recipient(
        self,
        client_with_bridge,
        mock_bridge,
    ):
        mock_bridge.send_to.return_value = True
        resp = client_with_bridge.post(
            "/v1/channels/send",
            json={
                "channel": "telegram",
                "recipient": "-222",
                "content": "Hello",
                "conversation_id": "55",
            },
        )
        assert resp.status_code == 200
        mock_bridge.send_to.assert_called_once_with(
            "telegram",
            "-222",
            "Hello",
            conversation_id="55",
            requester_id="rest:local",
            chat_id="-222",
            correlation_id=ANY,
            owner_id="rest:local",
        )

    def test_telegram_send_rejects_out_of_recipient(
        self,
        client_with_bridge,
        mock_bridge,
    ):
        mock_bridge.send_to.return_value = False
        resp = client_with_bridge.post(
            "/v1/channels/send",
            json={
                "channel": "telegram",
                "recipient": "-333",
                "content": "Blocked",
            },
        )
        assert resp.status_code == 502
        mock_bridge.send_to.assert_called_once_with(
            "telegram",
            "-333",
            "Blocked",
            conversation_id="",
            requester_id="rest:local",
            chat_id="-333",
            correlation_id=ANY,
            owner_id="rest:local",
        )

    def test_telegram_route_honors_explicit_chat_allowlist(
        self,
        client_with_bridge,
        mock_bridge,
    ):
        mock_bridge._allowed_chat_ids = {"telegram": "-222"}
        mock_bridge._allowed_user_ids = {"telegram": ""}
        mock_bridge._allowed_senders = {"telegram": ""}
        mock_bridge.send_to.return_value = True

        allowed = client_with_bridge.post(
            "/v1/channels/send",
            json={
                "channel": "telegram",
                "recipient": "-222",
                "content": "Allowed",
            },
        )
        blocked = client_with_bridge.post(
            "/v1/channels/send",
            json={
                "channel": "telegram",
                "recipient": "-333",
                "content": "Blocked",
            },
        )

        assert allowed.status_code == 200
        assert blocked.status_code == 502

    def test_send_no_bridge(self, client_without_bridge):
        resp = client_without_bridge.post(
            "/v1/channels/send",
            json={"channel": "slack", "content": "Hello"},
        )
        assert resp.status_code == 503

    def test_send_missing_channel(self, client_with_bridge):
        resp = client_with_bridge.post(
            "/v1/channels/send",
            json={"content": "Hello"},
        )
        assert resp.status_code == 400

    def test_send_missing_content(self, client_with_bridge):
        resp = client_with_bridge.post(
            "/v1/channels/send",
            json={"channel": "slack"},
        )
        assert resp.status_code == 400

    def test_send_failure(self, client_with_bridge, mock_bridge):
        mock_bridge.send_to.return_value = False
        resp = client_with_bridge.post(
            "/v1/channels/send",
            json={
                "channel": "slack",
                "recipient": "channel-123",
                "content": "Hello",
            },
        )
        assert resp.status_code == 502


class TestChannelStatus:
    def test_status_with_bridge(self, client_with_bridge):
        resp = client_with_bridge.get("/v1/channels/status")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "connected"

    def test_status_no_bridge(self, client_without_bridge):
        resp = client_without_bridge.get("/v1/channels/status")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "not_configured"

    def test_status_includes_delivery_diagnostics(
        self, client_with_bridge, mock_bridge
    ):
        snapshot = {
            "ledger": {"counts": {"delivered": 3}, "unresolved": 0},
            "channels": {"telegram": {"conflict_count": 0}},
        }
        mock_bridge.delivery_diagnostics.return_value = snapshot
        data = client_with_bridge.get("/v1/channels/status").json()
        assert data["status"] == "connected"
        assert data["delivery"] == snapshot

    def test_status_survives_failing_diagnostics(self, client_with_bridge, mock_bridge):
        mock_bridge.delivery_diagnostics.side_effect = RuntimeError("db locked")
        resp = client_with_bridge.get("/v1/channels/status")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "connected"
        assert "delivery" not in data
