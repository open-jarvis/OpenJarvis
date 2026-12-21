"""Smart-home policy, authorization, event, and channel tests."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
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
    _execute_tool_with_timeout,
    _validate_ha_read_arguments,
    classify_homeassistant_tool,
    execute_homeassistant_action,
    looks_like_homeassistant_follow_up,
    resolve_homeassistant_follow_up_context,
)
from openjarvis.tools._stubs import BaseTool, ToolSpec
from openjarvis.tools.approval_store import (
    DECISION_ALWAYS_APPROVE,
    DECISION_ALWAYS_DENY,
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


@pytest.fixture(scope="module", autouse=True)
def _restart_homeassistant_tool_runner():
    from openjarvis.smart_home.policy import _HA_TOOL_RUNNER

    _HA_TOOL_RUNNER.restart()
    yield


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


def test_ha_timeout_signals_cooperative_cancellation() -> None:
    captured: dict[str, object] = {}

    class CooperativeSlowTool(BaseTool):
        @property
        def spec(self) -> ToolSpec:
            return ToolSpec(
                name="cooperative_ha",
                description="Cooperative HA timeout test",
                parameters={"type": "object", "properties": {}},
                timeout_seconds=0.01,
            )

        def execute(self, **params):
            from openjarvis.tools.request_context import get_tool_cancel_event

            cancel_event = get_tool_cancel_event()
            captured["event"] = cancel_event
            if cancel_event is not None:
                cancel_event.wait(1.0)
            return ToolResult(
                tool_name="cooperative_ha",
                success=True,
                content="late success",
            )

    result = _execute_tool_with_timeout(
        CooperativeSlowTool(),
        timeout_seconds=0.02,
    )

    assert result.success is False
    assert result.metadata["error_kind"] == "timeout"
    cancel_event = captured.get("event")
    assert isinstance(cancel_event, threading.Event)
    assert cancel_event.is_set()


def test_ha_timeout_is_capped_by_outer_execution_deadline() -> None:
    from openjarvis.tools.request_context import execution_deadline

    class SlowTool(BaseTool):
        @property
        def spec(self) -> ToolSpec:
            return ToolSpec(
                name="slow_outer_deadline",
                description="Outer deadline test",
                parameters={"type": "object", "properties": {}},
                timeout_seconds=30.0,
            )

        def execute(self, **params):
            threading.Event().wait(0.05)
            return ToolResult(
                tool_name="slow_outer_deadline",
                success=True,
                content="late success",
            )

    with execution_deadline(0.01):
        result = _execute_tool_with_timeout(
            SlowTool(),
            timeout_seconds=30.0,
        )

    assert result.success is False
    assert result.metadata["error_kind"] == "timeout"


def test_repeated_ha_timeouts_use_bounded_workers() -> None:
    from openjarvis.smart_home.policy import _MAX_HA_TOOL_WORKERS

    class BrieflyStuckTool(BaseTool):
        @property
        def spec(self) -> ToolSpec:
            return ToolSpec(
                name="stuck_ha",
                description="Repeated HA timeout test",
                parameters={"type": "object", "properties": {}},
                timeout_seconds=0.01,
            )

        def execute(self, **params):
            threading.Event().wait(0.05)
            return ToolResult(
                tool_name="stuck_ha",
                success=True,
                content="late success",
            )

    def live_ha_workers() -> set[threading.Thread]:
        return {
            thread
            for thread in threading.enumerate()
            if thread.name.startswith("openjarvis-ha-tool-")
        }

    workers_before = live_ha_workers()
    results = [
        _execute_tool_with_timeout(
            BrieflyStuckTool(),
            timeout_seconds=0.01,
        )
        for _ in range(24)
    ]
    # Let brief test workers drain before later HA tests submit work.
    time.sleep(0.15)
    workers_after = live_ha_workers()

    assert len(workers_after) <= _MAX_HA_TOOL_WORKERS
    assert len(workers_after - workers_before) <= _MAX_HA_TOOL_WORKERS
    assert all(not result.success for result in results)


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
    assert classify_homeassistant_tool("ha_get_state") == "read"
    assert classify_homeassistant_tool("hassTurnOn") == "normal"
    assert classify_homeassistant_tool("hassCreateAutomation") == "sensitive"
    assert classify_homeassistant_tool("hassUnlockDoor") == "sensitive"
    assert classify_homeassistant_tool("hassGetStateUnlockDoor") == "sensitive"
    assert classify_homeassistant_tool("ha_call_read_tool") == "read"
    assert classify_homeassistant_tool("ha_call_write_tool") == "normal"


def test_mixed_read_write_payload_is_rejected() -> None:
    assert _validate_ha_read_arguments(
        "hassGetStateUnlockDoor",
        {"service": "unlock", "entity_id": "lock.front_door"},
    )
    assert _validate_ha_read_arguments(
        "ha_call_read_tool",
        {
            "name": "hassUnlockDoor",
            "arguments": {"entity_id": "lock.front_door"},
        },
    )
    assert _validate_ha_read_arguments(
        "ha_call_read_tool",
        {
            "arguments": {
                "service": "unlock",
                "entity_id": "lock.front_door",
            }
        },
    )


def test_deeply_nested_read_payload_is_rejected() -> None:
    nested: dict = {"service": "unlock"}
    for _ in range(8):
        nested = {"payload": nested}
    assert _validate_ha_read_arguments(
        "ha_call_read_tool",
        nested,
    )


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


def test_live_requester_context_overrides_legacy_ha_setter(tmp_path: Path) -> None:
    from openjarvis.tools.request_context import request_context

    store = ApprovalStore(str(tmp_path / "approvals.db"))
    policy = SmartHomeToolPolicy(
        {"hassGetState"},
        approval_store=store,
    )
    policy.set_requester("user:A")

    with request_context(requester_id="user:B"):
        result = policy("hassGetState", {"entity_id": "light.kitchen"})

    assert isinstance(result, ToolResult)
    assert result.success is False
    assert "context" in result.content.lower()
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
    ("decision", "approved", "expected"),
    [
        (DECISION_ALWAYS_APPROVE, True, True),
        (DECISION_ALWAYS_DENY, False, False),
    ],
)
def test_t2_permission_memory_is_honored(
    tmp_path: Path,
    decision: str,
    approved: bool,
    expected: bool,
) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    policy = SmartHomeToolPolicy(
        {"hassTurnOn"},
        approval_store=store,
    )
    policy.set_requester(TEST_REQUESTER_ID)
    first = policy("hassTurnOn", {"entity_id": "media_player.tv"})
    assert isinstance(first, ToolResult)
    pending = store.list_pending(requester_id=TEST_REQUESTER_ID)
    assert len(pending) == 1

    store.set_permission(
        pending[0].permission_key,
        decision,
        approved=approved,
        requester_id=TEST_REQUESTER_ID,
    )
    second = policy("hassTurnOn", {"entity_id": "media_player.tv"})

    if expected:
        assert second is True
    else:
        assert isinstance(second, ToolResult)
        assert second.success is False
    store.close()


def test_t3_permission_memory_never_auto_approves(tmp_path: Path) -> None:
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    policy = SmartHomeToolPolicy(
        {"hassUnlockDoor"},
        approval_store=store,
    )
    policy.set_requester(TEST_REQUESTER_ID)
    first = policy("hassUnlockDoor", {"entity_id": "lock.front_door"})
    assert isinstance(first, ToolResult)
    pending = store.list_pending(requester_id=TEST_REQUESTER_ID)
    assert len(pending) == 1
    assert pending[0].tier == TIER_HIGH

    store.set_permission(
        pending[0].permission_key,
        DECISION_ALWAYS_APPROVE,
        approved=True,
        requester_id=TEST_REQUESTER_ID,
    )
    second = policy("hassUnlockDoor", {"entity_id": "lock.front_door"})
    assert isinstance(second, ToolResult)
    assert second.success is False
    assert "ממתינה לאישור" in second.content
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
        chat_id="whatsapp",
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
        chat_id="whatsapp",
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

    bridge.handle_incoming(
        "972501234567",
        "/pending",
        "whatsapp",
        chat_id="whatsapp",
    )

    bridge.handle_incoming(
        "972501234567",
        "/pending",
        "whatsapp",
        chat_id="whatsapp",
    )
    reply = bridge.handle_incoming(
        "972501234567",
        f"{action.id} כן",
        "whatsapp",
        chat_id="whatsapp",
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
        chat_id="chat-a",
    )
    assert store.present_action(
        action.id,
        requester_id="111",
        chat_id="chat-a",
    )

    wrong = parse_approval_response(
        f"{action.id} כן",
        store,
        requester_id="222",
        presented_action_ids={action.id},
        chat_id="chat-a",
    )
    assert wrong == []
    assert store.get_action(action.id).status == STATUS_PENDING

    right = parse_approval_response(
        f"{action.id} כן",
        store,
        requester_id="111",
        presented_action_ids={action.id},
        chat_id="chat-a",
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
        chat_id="chat-a",
    )
    assert store.present_action(
        action.id,
        requester_id=TEST_REQUESTER_ID,
        chat_id="chat-a",
    )
    first = parse_approval_response(
        f"{action.id} כן",
        store,
        requester_id=TEST_REQUESTER_ID,
        presented_action_ids={action.id},
        chat_id="chat-a",
    )
    replay = parse_approval_response(
        f"{action.id} כן",
        store,
        requester_id=TEST_REQUESTER_ID,
        presented_action_ids={action.id},
        chat_id="chat-a",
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
        chat_id="chat-a",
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
        chat_id="chat-a",
    )
    assert store.present_action(
        action.id,
        requester_id=TEST_REQUESTER_ID,
        chat_id="chat-a",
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
        presented_action_ids={action.id},
        chat_id="chat-a",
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
        chat_id="chat-a",
    )
    assert store.present_action(
        action.id,
        requester_id=TEST_REQUESTER_ID,
        chat_id="chat-a",
    )
    processed = parse_approval_response(
        f"{action.id} לא",
        store,
        requester_id=TEST_REQUESTER_ID,
        presented_action_ids={action.id},
        chat_id="chat-a",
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


def test_home_assistant_follow_up_resolves_unique_entity() -> None:
    prior = [
        {
            "role": "assistant",
            "content": "המזגן בסלון (climate.living_room) פועל כרגע.",
        }
    ]

    assert looks_like_homeassistant_follow_up("ומה הוא עושה?", prior) is True
    resolved = resolve_homeassistant_follow_up_context(
        "ומה הוא עושה?",
        prior,
    )
    assert resolved["room"] == "סלון"
    assert resolved["unique_entity_id"] == "climate.living_room"
    assert resolved["ambiguous"] is False


def test_home_assistant_follow_up_resolves_english_pronoun() -> None:
    prior = [
        {
            "role": "assistant",
            "content": "The living-room light (light.living_room) is on.",
        }
    ]

    assert looks_like_homeassistant_follow_up("is it off?", prior) is True
    resolved = resolve_homeassistant_follow_up_context(
        "is it off?",
        prior,
    )
    assert resolved["room"] == "סלון"
    assert resolved["unique_entity_id"] == "light.living_room"
    assert resolved["ambiguous"] is False


def test_home_assistant_follow_up_flags_ambiguous_pronoun() -> None:
    prior = [
        {
            "role": "assistant",
            "content": ("climate.living_room and light.kitchen are active."),
        }
    ]

    assert looks_like_homeassistant_follow_up("what about it?", prior) is True
    resolved = resolve_homeassistant_follow_up_context("what about it?", prior)
    assert resolved["ambiguous"] is True
    assert resolved["unique_entity_id"] == ""


def test_explicit_new_room_overrides_prior_entity() -> None:
    prior = [
        {
            "role": "assistant",
            "content": "המזגן בסלון (climate.living_room) פועל.",
        }
    ]

    resolved = resolve_homeassistant_follow_up_context(
        "what about the kitchen light?",
        prior,
    )
    assert resolved["room"] == "מטבח"
    assert resolved["unique_entity_id"] == ""
