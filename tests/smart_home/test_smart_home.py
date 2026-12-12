"""Smart-home policy, authorization, event, and channel tests."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

pytest.importorskip("fastapi", reason="openjarvis[server] not installed")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.channels.whatsapp_baileys import WhatsAppBaileysChannel
from openjarvis.core.events import EventBus
from openjarvis.core.types import ToolResult
from openjarvis.server.channel_bridge import ChannelBridge
from openjarvis.server.session_store import SessionStore
from openjarvis.server.webhook_routes import create_webhook_router
from openjarvis.smart_home.auth import (
    is_sender_allowed,
    normalize_whatsapp_sender,
)
from openjarvis.smart_home.events import (
    format_homeassistant_event,
    normalize_homeassistant_event,
)
from openjarvis.smart_home.policy import (
    SmartHomeToolPolicy,
    classify_homeassistant_tool,
    execute_homeassistant_action,
)
from openjarvis.tools._stubs import BaseTool, ToolSpec
from openjarvis.tools.approval_store import (
    STATUS_APPROVED,
    STATUS_EXECUTED,
    TIER_HIGH,
    ApprovalStore,
)
from openjarvis.tools.proactive_tools import parse_approval_response


class _FakeHaTool(BaseTool):
    def __init__(self, name: str, success: bool = True) -> None:
        self._name = name
        self._success = success

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self._name,
            description="Fake HA tool",
            parameters={"type": "object", "properties": {}},
            metadata={"homeassistant": True},
        )

    def execute(self, **params):
        return ToolResult(
            tool_name=self._name,
            success=self._success,
            content="ok" if self._success else "failed",
        )


class _FakeChannel:
    channel_id = "whatsapp"

    def __init__(self) -> None:
        self._handlers = []
        self.sent = []

    def connect(self) -> None:
        pass

    def disconnect(self) -> None:
        pass

    def send(self, channel, content, **kwargs) -> bool:
        self.sent.append((channel, content))
        return True

    def status(self):
        return "connected"

    def list_channels(self):
        return ["whatsapp"]

    def on_message(self, handler):
        self._handlers.append(handler)


def test_whatsapp_sender_normalization_and_allowlist() -> None:
    assert normalize_whatsapp_sender("+972-50-1234567") == "972501234567"
    assert normalize_whatsapp_sender("972501234567@s.whatsapp.net") == "972501234567"
    assert is_sender_allowed(
        "972501234567@s.whatsapp.net",
        "972501234567",
        require_authorization=True,
    )
    assert not is_sender_allowed(
        "972509999999",
        "972501234567",
        require_authorization=True,
    )
    assert not is_sender_allowed("", "", require_authorization=True)


def test_whatsapp_baileys_channel_rejects_unlisted_sender() -> None:
    channel = WhatsAppBaileysChannel(
        allowed_senders="972501234567",
        require_authorized_senders=True,
    )
    handler = MagicMock()
    channel.on_message(handler)

    channel._handle_bridge_event(
        {
            "type": "message",
            "sender": "972509999999@s.whatsapp.net",
            "jid": "972509999999@s.whatsapp.net",
            "text": "hello",
            "message_id": "unauthorized",
        }
    )
    handler.assert_not_called()

    channel._handle_bridge_event(
        {
            "type": "message",
            "sender": "972501234567@s.whatsapp.net",
            "jid": "972501234567@s.whatsapp.net",
            "text": "hello",
            "message_id": "authorized",
        }
    )
    handler.assert_called_once()


def test_homeassistant_tool_risk_classification() -> None:
    assert classify_homeassistant_tool("hassGetState") == "read"
    assert classify_homeassistant_tool("hassTurnOn") == "normal"
    assert classify_homeassistant_tool("hassCreateAutomation") == "sensitive"
    assert classify_homeassistant_tool("hassUnlockDoor") == "sensitive"


def test_sensitive_action_is_queued_and_not_allowed(tmp_path: Path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    policy = SmartHomeToolPolicy(
        {"hassCreateAutomation"},
        approval_store=store,
    )
    result = policy(
        "hassCreateAutomation",
        {"area_id": "kitchen", "name": "night"},
    )

    assert isinstance(result, ToolResult)
    assert result.success is False
    assert "ממתינה לאישור" in result.content
    pending = store.list_pending()
    assert len(pending) == 1
    assert pending[0].tier == TIER_HIGH
    assert pending[0].payload["tool_name"] == "hassCreateAutomation"
    store.close()


def test_read_and_normal_actions_are_allowed(tmp_path: Path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    policy = SmartHomeToolPolicy(
        {"hassGetState", "hassTurnOn"},
        approval_store=store,
    )
    assert policy("hassGetState", {"entity_id": "light.kitchen"}) is True
    assert policy("hassTurnOn", {"entity_id": "light.kitchen"}) is True
    assert store.list_pending() == []
    store.close()


def test_execute_approved_homeassistant_action(tmp_path: Path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="homeassistant_hassUnlockDoor",
        description="Unlock front door",
        payload={
            "tool_name": "hassUnlockDoor",
            "tool_arguments": {"entity_id": "lock.front_door"},
        },
        permission_key="homeassistant:hassUnlockDoor",
        tier=TIER_HIGH,
    )
    store.update_status(action.id, STATUS_APPROVED)

    success, message = execute_homeassistant_action(
        action,
        [_FakeHaTool("hassUnlockDoor")],
    )
    assert success is True
    assert message == "ok"
    store.close()


def test_hebrew_approval_reply_executes_and_marks_status(tmp_path: Path) -> None:
    session_store = SessionStore(str(tmp_path / "sessions.db"))
    approval_store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = approval_store.queue_action(
        action_type="homeassistant_hassUnlockDoor",
        description="Unlock front door",
        payload={
            "tool_name": "hassUnlockDoor",
            "tool_arguments": {"entity_id": "lock.front_door"},
        },
        permission_key="homeassistant:hassUnlockDoor",
        tier=TIER_HIGH,
    )

    executed = []
    bridge = ChannelBridge(
        channels={"whatsapp": _FakeChannel()},
        session_store=session_store,
        bus=EventBus(record_history=True),
        system=None,
        allowed_senders={"whatsapp": "972501234567"},
        require_authorized_senders={"whatsapp": True},
        approval_store=approval_store,
        approval_executor=lambda pending: (
            executed.append(pending.id) or (True, "unlocked")
        ),
    )

    reply = bridge.handle_incoming(
        "972501234567",
        f"{action.id} כן",
        "whatsapp",
    )
    assert "בוצעה" in reply
    assert executed == [action.id]
    assert approval_store.get_action(action.id).status == STATUS_EXECUTED
    session_store.close()
    approval_store.close()


def test_approval_parser_supports_hebrew_and_denial(tmp_path: Path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="homeassistant_hassDeleteAutomation",
        description="Delete automation",
        payload={},
        permission_key="homeassistant:hassDeleteAutomation",
        tier=TIER_HIGH,
    )
    processed = parse_approval_response(f"{action.id} לא", store)
    assert processed == [
        {"id": action.id, "approved": False, "remembered": False}
    ]
    assert store.get_action(action.id).status == "denied"
    store.close()


def test_channel_bridge_rejects_unlisted_sender(tmp_path: Path) -> None:
    session_store = SessionStore(str(tmp_path / "sessions.db"))
    system = MagicMock()
    system.ask.return_value = {"content": "ok"}
    bridge = ChannelBridge(
        channels={"whatsapp": _FakeChannel()},
        session_store=session_store,
        bus=EventBus(record_history=True),
        system=system,
        allowed_senders={"whatsapp": "972501234567"},
        require_authorized_senders={"whatsapp": True},
    )

    reply = bridge.handle_incoming(
        "972509999999",
        "תדליק את האור",
        "whatsapp",
    )
    assert reply == ""
    system.ask.assert_not_called()
    session_store.close()


def test_homeassistant_event_normalization_and_format() -> None:
    payload = {
        "event_type": "leak_detected",
        "title": "Leak detected",
        "confirmed": True,
        "area": "Kitchen",
        "timestamp": "2026-12-12T22:30:00+02:00",
        "meaning": "Water may be leaking",
        "recommendation": "Check the kitchen",
    }
    event = normalize_homeassistant_event(payload)
    assert event["status"] == "confirmed"
    assert event["location"] == "Kitchen"

    text = format_homeassistant_event(payload)
    assert "מאומת" in text
    assert "Kitchen" in text
    assert "Check the kitchen" in text


def test_homeassistant_webhook_delivers_signed_event() -> None:
    app = FastAPI()
    bridge = MagicMock()
    bridge.send_to.return_value = True
    router = create_webhook_router(
        bridge=bridge,
        homeassistant_webhook_secret="ha-secret",
        homeassistant_whatsapp_recipient="972501234567",
        homeassistant_whatsapp_channel="whatsapp",
    )
    app.include_router(router)
    client = TestClient(app)

    payload = {
        "event_type": "smoke_detected",
        "title": "Smoke detected",
        "confirmed": True,
        "area": "Kitchen",
    }
    body = json.dumps(payload).encode()

    denied = client.post(
        "/webhooks/homeassistant",
        content=body,
        headers={"Content-Type": "application/json"},
    )
    assert denied.status_code == 403

    accepted = client.post(
        "/webhooks/homeassistant",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-OpenJarvis-HomeAssistant-Secret": "ha-secret",
        },
    )
    assert accepted.status_code == 200
    bridge.send_to.assert_called_once()
    channel_type, recipient, message = bridge.send_to.call_args[0]
    assert channel_type == "whatsapp"
    assert recipient == "972501234567"
    assert "Smoke detected" in message


def test_whatsapp_cloud_webhook_sends_processed_reply() -> None:
    app = FastAPI()
    bridge = MagicMock()
    bridge.handle_incoming.return_value = "האור נדלק."
    router = create_webhook_router(
        bridge=bridge,
        whatsapp_verify_token="verify",
        whatsapp_app_secret="app-secret",
        whatsapp_allowed_senders="972501234567",
    )
    app.include_router(router)
    client = TestClient(app)

    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "from": "972501234567",
                                    "text": {"body": "תדליק את האור"},
                                    "type": "text",
                                }
                            ]
                        }
                    }
                ]
            }
        ]
    }
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(
        b"app-secret",
        body,
        hashlib.sha256,
    ).hexdigest()

    response = client.post(
        "/webhooks/whatsapp",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": signature,
        },
    )
    assert response.status_code == 200

    for _ in range(20):
        if bridge.send_to.called:
            break
        time.sleep(0.01)

    bridge.send_to.assert_called_once()
    assert bridge.send_to.call_args[0] == (
        "whatsapp",
        "972501234567",
        "האור נדלק.",
    )
