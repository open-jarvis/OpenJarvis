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
    STATUS_EXPIRED,
    STATUS_PENDING,
    TIER_HIGH,
    TIER_TRIVIAL,
    ApprovalStore,
)
from openjarvis.tools.proactive_tools import (
    RecordDecisionTool,
    parse_approval_response,
)

TEST_REQUESTER_ID = "test-requester"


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
        if self._name == "ha_call_read_tool":
            return ToolResult(
                tool_name=self._name,
                success=self._success,
                content=(
                    '{"data":{"entity_id":"lock.front_door","state":"unlocked"}}'
                    if self._success
                    else "failed"
                ),
            )
        if self._name == "hassUnlockDoor":
            return ToolResult(
                tool_name=self._name,
                success=self._success,
                content='{"entity_id":"lock.front_door","state":"unlocked"}',
            )
        nested = params.get("arguments", {})
        if isinstance(nested, dict):
            nested = nested.get("arguments", nested)
        entity_id = nested.get("entity_id", "") if isinstance(nested, dict) else ""
        state = (
            "on"
            if str(nested.get("service", "")).strip().lower() == "turn_on"
            else "off"
            if str(nested.get("service", "")).strip().lower() == "turn_off"
            else ""
        )
        if entity_id:
            content = json.dumps(
                {"entity_id": entity_id, "state": state}
                if state
                else {"entity_id": entity_id}
            )
            return ToolResult(
                tool_name=self._name,
                success=self._success,
                content=content,
            )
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
    policy.set_requester(TEST_REQUESTER_ID)
    result = policy(
        "hassCreateAutomation",
        {"area_id": "kitchen", "name": "night"},
    )

    assert isinstance(result, ToolResult)
    assert result.success is False
    assert "ממתינה לאישור" in result.content
    pending = store.list_pending(requester_id=TEST_REQUESTER_ID)
    assert len(pending) == 1
    assert pending[0].tier == TIER_HIGH
    assert pending[0].payload["tool_name"] == "hassCreateAutomation"
    store.close()


def test_read_and_normal_actions_are_allowed(tmp_path: Path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    policy = SmartHomeToolPolicy(
        {"hassGetState", "hassTurnOn"},
        approval_store=store,
        allowed_entity_ids={"light.kitchen"},
    )
    policy.set_requester(TEST_REQUESTER_ID)
    assert policy("hassGetState", {"entity_id": "light.kitchen"}) is True
    assert policy("hassTurnOn", {"entity_id": "light.kitchen"}) is True
    assert store.list_pending(requester_id=TEST_REQUESTER_ID) == []
    store.close()


@pytest.mark.parametrize(
    "requester_id",
    ["rest:key:shared", "household:shared", "synthetic:worker"],
)
def test_shared_principals_cannot_read_or_write_ha(
    tmp_path: Path,
    requester_id: str,
) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    policy = SmartHomeToolPolicy(
        {"hassGetState", "hassTurnOn"},
        approval_store=store,
        allowed_entity_ids={"light.kitchen"},
    )
    policy.set_requester(requester_id)
    read_result = policy("hassGetState", {"entity_id": "light.kitchen"})
    write_result = policy("hassTurnOn", {"entity_id": "light.kitchen"})
    assert isinstance(read_result, ToolResult)
    assert read_result.success is False
    assert isinstance(write_result, ToolResult)
    assert write_result.success is False
    assert store.list_pending(requester_id=TEST_REQUESTER_ID) == []
    store.close()


def test_execute_reversible_action_requires_verified_state(
    tmp_path: Path,
) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="homeassistant_ha_call_write_tool",
        description="Turn on living room light",
        payload={
            "tool_name": "ha_call_write_tool",
            "tool_arguments": {
                "name": "ha_call_service",
                "arguments": {
                    "domain": "light",
                    "service": "turn_on",
                    "entity_id": "light.khnyvn_garage_light",
                },
            },
        },
        permission_key="homeassistant:ha_call_write_tool",
        tier=TIER_TRIVIAL,
    )
    store.update_status(
        action.id,
        STATUS_APPROVED,
        requester_id=action.requester_id,
    )

    success, message = execute_homeassistant_action(
        action,
        [
            _FakeHaTool("ha_call_write_tool", success=True),
            _FakeHaTool("ha_call_read_tool", success=True),
        ],
    )
    assert success is False
    assert "לא אומת" in message
    store.close()


@pytest.mark.parametrize(
    ("write_content", "failure_fragment"),
    [
        ('{"state":"on"}', "ישות"),
        ('{"entity_id":"light.khnyvn_garage_light"}', "מצב"),
        (
            '{"entity_id":"light.khnyvn_garage_light",'
            '"data":{"entity_id":"light.other","state":"on"}}',
            "ישות",
        ),
        (
            '{"entity_id":"light.khnyvn_garage_light","state":"off"}',
            "מצב",
        ),
    ],
)
def test_execute_reversible_action_rejects_missing_or_wrong_exact_state(
    tmp_path: Path,
    write_content: str,
    failure_fragment: str,
) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="homeassistant_ha_call_write_tool",
        description="Turn on living room light",
        payload={
            "tool_name": "ha_call_write_tool",
            "tool_arguments": {
                "name": "ha_call_service",
                "arguments": {
                    "domain": "light",
                    "service": "turn_on",
                    "entity_id": "light.khnyvn_garage_light",
                },
            },
        },
        permission_key="homeassistant:ha_call_write_tool",
        tier=TIER_TRIVIAL,
    )
    store.update_status(
        action.id,
        STATUS_APPROVED,
        requester_id=action.requester_id,
    )

    class _ExactPayloadWriteTool(BaseTool):
        @property
        def spec(self) -> ToolSpec:
            return ToolSpec(
                name="ha_call_write_tool",
                description="Exact payload write",
                parameters={"type": "object", "properties": {}},
            )

        def execute(self, **params):
            return ToolResult(
                tool_name="ha_call_write_tool",
                content=write_content,
                success=True,
            )

    success, message = execute_homeassistant_action(
        action,
        [
            _ExactPayloadWriteTool(),
            _FakeHaTool("ha_call_read_tool", success=True),
        ],
    )
    assert success is False
    assert failure_fragment in message
    store.close()


def test_execute_reversible_action_rejects_mismatched_write_entity(
    tmp_path: Path,
) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="homeassistant_ha_call_write_tool",
        description="Turn on living room light",
        payload={
            "tool_name": "ha_call_write_tool",
            "tool_arguments": {
                "name": "ha_call_service",
                "arguments": {
                    "domain": "light",
                    "service": "turn_on",
                    "entity_id": "light.khnyvn_garage_light",
                },
            },
        },
        permission_key="homeassistant:ha_call_write_tool",
        tier=TIER_TRIVIAL,
    )
    store.update_status(
        action.id,
        STATUS_APPROVED,
        requester_id=action.requester_id,
    )

    class _MismatchedWriteTool(BaseTool):
        @property
        def spec(self) -> ToolSpec:
            return ToolSpec(
                name="ha_call_write_tool",
                description="Mismatched write",
                parameters={"type": "object", "properties": {}},
            )

        def execute(self, **params):
            return ToolResult(
                tool_name="ha_call_write_tool",
                content='{"entity_id":"light.other","state":"on"}',
                success=True,
            )

    success, message = execute_homeassistant_action(
        action,
        [
            _MismatchedWriteTool(),
            _FakeHaTool("ha_call_read_tool", success=True),
        ],
    )
    assert success is False
    assert "ישות" in message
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
        requester_id="972501234567",
    )
    store.update_status(
        action.id,
        STATUS_APPROVED,
        requester_id=action.requester_id,
    )

    success, message = execute_homeassistant_action(
        action,
        [
            _FakeHaTool("hassUnlockDoor"),
            _FakeHaTool("ha_call_read_tool"),
        ],
    )
    assert success is True
    assert '"entity_id":"lock.front_door"' in message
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
        requester_id="972501234567",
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


def test_approval_parser_requires_matching_requester(tmp_path: Path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="homeassistant_ha_call_write_tool",
        description="Turn on living room light",
        payload={"tool_name": "ha_call_write_tool", "tool_arguments": {}},
        permission_key="homeassistant:ha_call_write_tool",
        tier=TIER_HIGH,
        requester_id="111",
    )

    wrong = parse_approval_response(
        f"{action.id} כן",
        store,
        requester_id="222",
    )
    assert wrong == []
    assert store.get_action(action.id).status == STATUS_PENDING

    right = parse_approval_response(
        f"{action.id} כן",
        store,
        requester_id="111",
    )
    assert right == [{"id": action.id, "approved": True, "remembered": False}]
    store.close()


def test_approval_parser_rejects_replay(tmp_path: Path) -> None:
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
        requester_id=TEST_REQUESTER_ID,
    )
    first = parse_approval_response(
        f"{action.id} כן",
        store,
        requester_id=TEST_REQUESTER_ID,
    )
    replay = parse_approval_response(
        f"{action.id} כן",
        store,
        requester_id=TEST_REQUESTER_ID,
    )
    assert first == [{"id": action.id, "approved": True, "remembered": False}]
    assert replay == []
    assert store.get_action(action.id).status == STATUS_APPROVED
    store.close()


def test_record_decision_rejects_expired_action(tmp_path: Path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="homeassistant_hassDeleteAutomation",
        description="Delete automation",
        payload={},
        permission_key="homeassistant:hassDeleteAutomation",
        tier=TIER_HIGH,
        ttl_hours=0,
        requester_id=TEST_REQUESTER_ID,
    )
    tool = RecordDecisionTool(store=store)
    tool.set_requester(TEST_REQUESTER_ID)
    result = tool.execute(
        action_id=action.id,
        approved=True,
        remember=True,
        human_approval=True,
    )
    assert result.success is False
    assert store.get_action(action.id).status == STATUS_EXPIRED
    store.close()


def test_record_decision_does_not_remember_high_tier(tmp_path: Path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="homeassistant_hassDeleteAutomation",
        description="Delete automation",
        payload={},
        permission_key="homeassistant:hassDeleteAutomation",
        tier=TIER_HIGH,
        requester_id=TEST_REQUESTER_ID,
    )
    tool = RecordDecisionTool(store=store)
    tool.set_requester(TEST_REQUESTER_ID)
    result = tool.execute(
        action_id=action.id,
        approved=True,
        remember=True,
        human_approval=True,
    )
    assert result.success is True
    assert store.get_permission(action.permission_key) is None
    store.close()


def test_bulk_parser_does_not_remember_high_tier(tmp_path: Path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="homeassistant_hassDeleteAutomation",
        description="Delete automation",
        payload={},
        permission_key="homeassistant:hassDeleteAutomation",
        tier=TIER_HIGH,
        requester_id=TEST_REQUESTER_ID,
    )
    processed = parse_approval_response(
        "always כן all",
        store,
        requester_id=TEST_REQUESTER_ID,
    )
    # A bulk "yes all" never approves a high-tier (sensitive) action.
    assert processed == []
    assert store.get_action(action.id).status == STATUS_PENDING
    assert store.get_permission(action.permission_key) is None
    store.close()


def test_approval_parser_rejects_expired_action(tmp_path: Path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="homeassistant_hassDeleteAutomation",
        description="Delete automation",
        payload={},
        permission_key="homeassistant:hassDeleteAutomation",
        tier=TIER_HIGH,
        ttl_hours=0,
        requester_id=TEST_REQUESTER_ID,
    )
    processed = parse_approval_response(
        f"{action.id} כן",
        store,
        requester_id=TEST_REQUESTER_ID,
    )
    assert processed == []
    assert store.get_action(action.id).status == STATUS_EXPIRED
    store.close()


def test_sensitive_nested_ha_target_is_in_description(tmp_path: Path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    policy = SmartHomeToolPolicy(
        {"ha_call_write_tool"},
        approval_store=store,
    )
    policy.set_requester(TEST_REQUESTER_ID)
    result = policy(
        "ha_call_write_tool",
        {
            "name": "ha_call_service",
            "arguments": {
                "domain": "lock",
                "service": "unlock",
                "entity_id": "lock.front_door",
            },
        },
    )
    assert isinstance(result, ToolResult)
    assert result.success is False
    pending = store.list_pending(requester_id=TEST_REQUESTER_ID)
    assert len(pending) == 1
    assert "ha_call_service" in pending[0].description
    assert "domain=lock" in pending[0].description
    assert "service=unlock" in pending[0].description
    assert "entity_id=lock.front_door" in pending[0].description
    store.close()


def test_nested_ha_fingerprints_do_not_collide(tmp_path: Path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    policy = SmartHomeToolPolicy(
        {"ha_call_write_tool"},
        approval_store=store,
    )
    policy.set_requester(TEST_REQUESTER_ID)
    lock_action = policy(
        "ha_call_write_tool",
        {
            "name": "ha_call_service",
            "arguments": {
                "domain": "lock",
                "service": "unlock",
                "entity_id": "lock.front_door",
            },
        },
    )
    alarm_action = policy(
        "ha_call_write_tool",
        {
            "name": "ha_call_service",
            "arguments": {
                "domain": "alarm_control_panel",
                "service": "disarm",
                "entity_id": "alarm_control_panel.home",
            },
        },
    )
    assert isinstance(lock_action, ToolResult)
    assert isinstance(alarm_action, ToolResult)
    pending = store.list_pending(requester_id=TEST_REQUESTER_ID)
    assert len(pending) == 2
    assert len({item.permission_key for item in pending}) == 2
    store.close()


def test_approval_parser_supports_hebrew_and_denial(tmp_path: Path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    action = store.queue_action(
        action_type="homeassistant_hassDeleteAutomation",
        description="Delete automation",
        payload={},
        permission_key="homeassistant:hassDeleteAutomation",
        tier=TIER_HIGH,
        requester_id=TEST_REQUESTER_ID,
    )
    processed = parse_approval_response(
        f"{action.id} לא",
        store,
        requester_id=TEST_REQUESTER_ID,
    )
    assert processed == [{"id": action.id, "approved": False, "remembered": False}]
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


def test_homeassistant_webhook_nested_data_passes_allowlist() -> None:
    app = FastAPI()
    bridge = MagicMock()
    bridge.send_to.return_value = True
    bridge.list_channels.return_value = ["telegram"]
    router = create_webhook_router(
        bridge=bridge,
        homeassistant_webhook_secret="ha-secret",
        homeassistant_telegram_recipient="526897676",
        homeassistant_telegram_channel="telegram",
        homeassistant_allowed_events="smoke_detected",
    )
    app.include_router(router)
    client = TestClient(app)

    payload = {
        "data": {
            "event_type": "smoke_detected",
            "entity_id": "binary_sensor.smoke",
            "title": "Smoke detected",
            "confirmed": True,
            "area": "Kitchen",
        }
    }
    response = client.post(
        "/webhooks/homeassistant",
        content=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "X-OpenJarvis-HomeAssistant-Secret": "ha-secret",
        },
    )
    assert response.status_code == 200
    bridge.send_to.assert_called_once()


def test_homeassistant_webhook_nested_event_passes_allowlist() -> None:
    app = FastAPI()
    bridge = MagicMock()
    bridge.send_to.return_value = True
    bridge.list_channels.return_value = ["telegram"]
    router = create_webhook_router(
        bridge=bridge,
        homeassistant_webhook_secret="ha-secret",
        homeassistant_telegram_recipient="526897676",
        homeassistant_telegram_channel="telegram",
        homeassistant_allowed_events="smoke_detected",
    )
    app.include_router(router)
    client = TestClient(app)

    payload = {
        "event": {
            "event_type": "smoke_detected",
            "entity_id": "binary_sensor.smoke",
            "title": "Smoke detected",
            "confirmed": True,
            "area": "Kitchen",
        }
    }
    response = client.post(
        "/webhooks/homeassistant",
        content=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "X-OpenJarvis-HomeAssistant-Secret": "ha-secret",
        },
    )
    assert response.status_code == 200
    bridge.send_to.assert_called_once()


def test_homeassistant_webhook_delivers_signed_event_to_telegram() -> None:
    app = FastAPI()
    bridge = MagicMock()
    bridge.send_to.return_value = True
    bridge.list_channels.return_value = ["telegram"]
    router = create_webhook_router(
        bridge=bridge,
        homeassistant_webhook_secret="ha-secret",
        homeassistant_telegram_recipient="526897676",
        homeassistant_telegram_channel="telegram",
    )
    app.include_router(router)
    client = TestClient(app)

    payload = {
        "event_type": "smoke_detected",
        "title": "Smoke detected",
        "confirmed": True,
        "area": "Kitchen",
    }

    accepted = client.post(
        "/webhooks/homeassistant",
        content=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "X-OpenJarvis-HomeAssistant-Secret": "ha-secret",
        },
    )
    assert accepted.status_code == 200
    bridge.send_to.assert_called_once()
    channel_type, recipient, message = bridge.send_to.call_args.args
    assert channel_type == "telegram"
    assert recipient == "526897676"
    assert "Smoke detected" in message


def test_whatsapp_cloud_webhook_sends_processed_reply() -> None:
    from openjarvis.server.session_store import SessionStore

    app = FastAPI()
    bridge = MagicMock()
    bridge.handle_incoming.return_value = "האור נדלק."
    bridge._session_store = SessionStore(db_path=":memory:")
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
                                    "id": "wamid.smart-home-test",
                                }
                            ]
                        }
                    }
                ]
            }
        ]
    }
    body = json.dumps(payload).encode()
    signature = (
        "sha256="
        + hmac.new(
            b"app-secret",
            body,
            hashlib.sha256,
        ).hexdigest()
    )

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
