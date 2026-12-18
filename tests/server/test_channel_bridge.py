"""Tests for the ChannelBridge orchestrator."""

from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest

pytest.importorskip("fastapi", reason="openjarvis[server] not installed")

from openjarvis.channels._stubs import (
    BaseChannel,
    ChannelHandler,
    ChannelMessage,
    ChannelStatus,
)
from openjarvis.core.events import EventBus, EventType
from openjarvis.server.channel_bridge import ChannelBridge
from openjarvis.server.session_store import SessionStore
from openjarvis.tools.approval_store import TIER_HIGH, ApprovalStore


class FakeChannel(BaseChannel):
    """Minimal channel for testing."""

    channel_id = "fake"

    def __init__(self) -> None:
        self._status = ChannelStatus.DISCONNECTED
        self._handlers: List[ChannelHandler] = []
        self.sent: List[Dict[str, Any]] = []

    def connect(self) -> None:
        self._status = ChannelStatus.CONNECTED

    def disconnect(self) -> None:
        self._status = ChannelStatus.DISCONNECTED

    def send(
        self,
        channel: str,
        content: str,
        *,
        conversation_id: str = "",
        metadata: Dict[str, Any] | None = None,
    ) -> bool:
        self.sent.append({"channel": channel, "content": content})
        return True

    def status(self) -> ChannelStatus:
        return self._status

    def list_channels(self) -> List[str]:
        return ["fake"]

    def on_message(self, handler: ChannelHandler) -> None:
        self._handlers.append(handler)


@pytest.fixture
def store():
    with tempfile.TemporaryDirectory() as tmpdir:
        s = SessionStore(db_path=str(Path(tmpdir) / "sessions.db"))
        yield s
        s.close()


@pytest.fixture
def bus():
    return EventBus(record_history=True)


@pytest.fixture
def mock_system():
    system = MagicMock()
    system.ask.return_value = {"content": "Hello from Jarvis!"}
    return system


@pytest.fixture
def bridge(store, bus, mock_system):
    fake = FakeChannel()
    fake.connect()
    b = ChannelBridge(
        channels={"fake": fake},
        session_store=store,
        bus=bus,
        system=mock_system,
        allowed_senders={"telegram": "user1"},
        require_authorized_senders={"telegram": True},
    )
    return b


class TestBackwardCompatible:
    """ChannelBridge must work as a drop-in for the old bridge."""

    def test_list_channels(self, bridge):
        assert "fake" in bridge.list_channels()

    def test_status_connected(self, bridge):
        assert bridge.status() == ChannelStatus.CONNECTED

    def test_status_disconnected_when_none_connected(self, store, bus, mock_system):
        fake = FakeChannel()  # not connected
        b = ChannelBridge(
            channels={"fake": fake},
            session_store=store,
            bus=bus,
            system=mock_system,
        )
        assert b.status() == ChannelStatus.DISCONNECTED

    def test_send_routes_to_adapter(self, bridge):
        result = bridge.send("fake", "hello")
        assert result is True
        fake = bridge._channels["fake"]
        assert fake.sent[-1]["content"] == "hello"

    def test_send_native_telegram_recipient_routes_to_telegram(
        self,
        store,
        bus,
    ):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
            allowed_chat_ids={"telegram": "-222"},
        )
        assert bridge.send("-222", "hello") is True
        assert fake.sent[-1]["channel"] == "-222"

    def test_send_native_telegram_recipient_fails_without_allowlist(
        self,
        store,
        bus,
    ):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
        )
        assert bridge.send("-222", "blocked") is False


class TestCommandParsing:
    def test_help_command(self, bridge):
        reply = bridge.handle_incoming("user1", "/help", "fake")
        assert "/status" in reply
        assert "/security" in reply
        assert "/pending" in reply

    def test_start_command(self, bridge):
        reply = bridge.handle_incoming("user1", "/start", "fake")
        assert "/status" in reply
        assert "/security" in reply

    def test_pending_command(self, bridge):
        reply = bridge.handle_incoming("user1", "/pending", "fake")
        assert "אין פעולות רגישות" in reply

    def test_pending_command_uses_injected_approval_store(
        self,
        tmp_path,
        bus,
        mock_system,
    ):
        session_store = SessionStore(str(tmp_path / "sessions.db"))
        approval_store = ApprovalStore(str(tmp_path / "approvals.db"))
        action = approval_store.queue_action(
            action_type="homeassistant_hassUnlockDoor",
            description="Unlock front door",
            payload={"entity_id": "lock.front_door"},
            permission_key="homeassistant:hassUnlockDoor",
            tier=TIER_HIGH,
            requester_id="user1",
        )
        bridge = ChannelBridge(
            channels={"fake": MagicMock()},
            session_store=session_store,
            bus=bus,
            system=mock_system,
            approval_store=approval_store,
            allowed_senders={"telegram": "user1"},
            require_authorized_senders={"telegram": True},
        )
        reply = bridge.handle_incoming("user1", "/pending", "telegram")
        assert action.id in reply
        assert "Unlock front door" in reply
        approval_store.close()
        session_store.close()

    def test_notify_command(self, bridge, store):
        reply = bridge.handle_incoming("user1", "/notify slack", "fake")
        assert "slack" in reply.lower()
        session = store.get_or_create("user1", "fake")
        assert session["preferred_notification_channel"] == "slack"

    def test_agents_command(self, bridge):
        bridge._agent_manager = MagicMock()
        bridge._agent_manager.list_agents.return_value = []
        reply = bridge.handle_incoming("user1", "/agents", "fake")
        assert "no" in reply.lower() or "agent" in reply.lower()

    def test_unknown_command_falls_through_to_chat(self, bridge, mock_system):
        reply = bridge.handle_incoming("user1", "/unknown_cmd", "fake")
        assert "לא מוכרת" in reply
        mock_system.ask.assert_not_called()

    def test_more_command_returns_pending(self, bridge, store):
        store.get_or_create("user1", "fake")
        store.set_pending_response("user1", "fake", "the rest of the long response")
        reply = bridge.handle_incoming("user1", "/more", "fake")
        assert "the rest of the long response" in reply


class TestChatRouting:
    def test_routes_to_system_ask(self, bridge, mock_system):
        reply = bridge.handle_incoming("user1", "what is 2+2?", "fake")
        mock_system.ask.assert_called_once()
        call_kwargs = mock_system.ask.call_args
        assert "2+2" in str(call_kwargs)
        assert reply == "Hello from Jarvis!"

    def test_passes_history_as_prior_messages_without_wrapping_query(
        self,
        bridge,
        mock_system,
    ):
        bridge.handle_incoming("user1", "שלום", "fake")
        bridge.handle_incoming("user1", "מה השעה?", "fake")

        assert mock_system.ask.call_count == 2
        second_call = mock_system.ask.call_args_list[1]
        assert second_call.args[0] == "מה השעה?"
        assert "Previous conversation" not in str(second_call.args[0])
        prior_messages = second_call.kwargs["prior_messages"]
        assert len(prior_messages) == 2
        assert prior_messages[0].role.value == "user"
        assert prior_messages[0].content == "שלום"
        assert prior_messages[1].role.value == "assistant"

    def test_caps_prior_messages_for_bounded_prompt_context(
        self,
        bridge,
        store,
        mock_system,
    ):
        store.get_or_create("user1", "fake")
        for index in range(10):
            role = "user" if index % 2 == 0 else "assistant"
            store.append_message(
                "user1",
                "fake",
                role,
                f"message-{index}",
            )

        bridge.handle_incoming("user1", "מה דולק?", "fake")

        prior_messages = mock_system.ask.call_args.kwargs["prior_messages"]
        assert len(prior_messages) == 6
        assert [message.content for message in prior_messages] == [
            "message-4",
            "message-5",
            "message-6",
            "message-7",
            "message-8",
            "message-9",
        ]

    def test_stores_conversation_history(self, bridge, store, mock_system):
        bridge.handle_incoming("user1", "hello", "fake")
        session = store.get_or_create("user1", "fake")
        # user + assistant
        assert len(session["conversation_history"]) == 2
        assert session["conversation_history"][0]["role"] == "user"
        assert session["conversation_history"][1]["role"] == "assistant"

    def test_error_returns_friendly_message(self, bridge, mock_system):
        mock_system.ask.side_effect = RuntimeError("engine down")
        reply = bridge.handle_incoming("user1", "hello", "fake")
        assert reply == "לא הצלחתי להפיק תשובה כרגע. אפשר לנסות שוב?"

    def test_ollama_timeout_returns_hebrew_fallback(self, bridge, mock_system):
        mock_system.ask.side_effect = TimeoutError("ollama timeout")
        reply = bridge.handle_incoming("user1", "שלום", "fake")
        assert reply == "לא הצלחתי להפיק תשובה כרגע. אפשר לנסות שוב?"

    @pytest.mark.parametrize("content", ["", "   ", "\n\t"])
    def test_empty_or_whitespace_response_uses_hebrew_fallback(
        self,
        bridge,
        mock_system,
        content,
    ):
        mock_system.ask.return_value = {"content": content}
        reply = bridge.handle_incoming("user1", "מה מצב הבית?", "telegram")
        assert reply == "לא הצלחתי להפיק תשובה כרגע. אפשר לנסות שוב?"
        session = bridge._session_store.get_or_create("user1", "telegram")
        assert all(
            str(item.get("content", "")).strip()
            for item in session["conversation_history"]
        )

    def test_smart_home_status_commands_route_to_agent(
        self,
        bridge,
        mock_system,
    ):
        reply = bridge.handle_incoming("user1", "/status", "telegram")
        mock_system.ask.assert_called_once()
        assert "מצב הבית" in str(mock_system.ask.call_args.args[0])
        assert reply == "Hello from Jarvis!"

    def test_status_command_stores_original_command_not_synthetic_prompt(
        self,
        bridge,
        mock_system,
    ):
        bridge.handle_incoming("user1", "/status", "telegram")
        session = bridge._session_store.get_or_create("user1", "telegram")
        assert session["conversation_history"][0]["content"] == "/status"

    def test_known_door_light_alias_executes_without_clarification(
        self,
        bridge,
        mock_system,
    ):
        mock_system.ask.return_value = {
            "content": "הדלקתי",
            "tool_results": [
                {
                    "tool_name": "ha_call_write_tool",
                    "success": True,
                    "content": (
                        '{"entity_id":"switch.mtbkh_channel_1_switch","state":"on"}'
                    ),
                }
            ],
        }
        reply = bridge.handle_incoming(
            "user1",
            "הדלק את האור מעל הדלת",
            "telegram",
        )
        mock_system.ask.assert_called_once()
        prompt = str(mock_system.ask.call_args.args[0])
        assert "ha_call_service" in prompt
        assert "domain=switch" in prompt
        assert "service=turn_on" in prompt
        assert "switch.mtbkh_channel_1_switch" in prompt
        assert reply == "הדלקתי"

    def test_alias_verification_requires_write_result(
        self,
        bridge,
    ):
        alias_query = "service=turn_on entity_id=switch.test return_response=true"
        assert (
            bridge._alias_action_verified(
                alias_query,
                [
                    {
                        "tool_name": "ha_call_read_tool",
                        "success": True,
                        "content": '{"state":"on"}',
                    }
                ],
            )
            is False
        )
        assert (
            bridge._alias_action_verified(
                alias_query,
                [
                    {
                        "tool_name": "ha_call_write_tool",
                        "success": True,
                        "content": '{"entity_id":"switch.test","verified_state":"on"}',
                    }
                ],
            )
            is True
        )
        assert (
            bridge._general_ha_tool_results_verified(
                [
                    {
                        "tool_name": "ha_call_write_tool",
                        "success": True,
                        "arguments": {
                            "service": "turn_off",
                            "entity_id": "light.test",
                        },
                        "content": '{"state":"on"}',
                    }
                ]
            )
            is False
        )

    def test_alias_does_not_claim_success_without_verified_state(
        self,
        bridge,
        mock_system,
    ):
        mock_system.ask.return_value = {
            "content": "הדלקתי",
            "tool_results": [
                {
                    "success": True,
                    "content": '{"ok":true}',
                }
            ],
        }
        reply = bridge.handle_incoming(
            "user1",
            "הדלק את האור מעל הדלת",
            "telegram",
        )
        assert "לא אומתה" in reply

    def test_negated_door_light_alias_is_not_executed(
        self,
        bridge,
        mock_system,
    ):
        assert bridge._resolve_smart_home_alias_query("אל תדליק את האור מעל הדלת") == ""

    def test_missing_telegram_sender_is_rejected(
        self,
        store,
        bus,
        mock_system,
    ):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
            system=mock_system,
            allowed_senders={"telegram": "111"},
            require_authorized_senders={"telegram": True},
        )

        bridge._on_channel_message(
            ChannelMessage(
                channel="telegram",
                sender="",
                content="hello",
                message_id="55",
                conversation_id="-222",
            )
        )

        mock_system.ask.assert_not_called()

    def test_duplicate_telegram_update_is_dispatched_once(
        self,
        store,
        bus,
        mock_system,
    ):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
            system=mock_system,
            allowed_senders={"telegram": "111"},
            require_authorized_senders={"telegram": True},
        )
        update = ChannelMessage(
            channel="telegram",
            sender="111",
            content="hello",
            message_id="55",
            conversation_id="-222",
            metadata={"update_id": "update-55"},
        )

        bridge._on_channel_message(update)
        bridge._on_channel_message(update)

        assert mock_system.ask.call_count == 1

    def test_private_chat_fail_closed_without_allowlist(
        self,
        store,
        bus,
    ):
        bridge = ChannelBridge(
            channels={"telegram": FakeChannel()},
            session_store=store,
            bus=bus,
        )
        assert not bridge._sender_allowed(
            "111",
            "telegram",
            chat_id="111",
            chat_type="private",
        )

    def test_private_chat_authorization_modes(
        self,
        store,
        bus,
    ):
        chat_bridge = ChannelBridge(
            channels={"telegram": FakeChannel()},
            session_store=store,
            bus=bus,
            allowed_chat_ids={"telegram": "111"},
        )
        assert chat_bridge._sender_allowed(
            "111",
            "telegram",
            chat_id="111",
            chat_type="private",
        )
        assert not chat_bridge._sender_allowed(
            "111",
            "telegram",
            chat_id="222",
            chat_type="private",
        )

        user_bridge = ChannelBridge(
            channels={"telegram": FakeChannel()},
            session_store=store,
            bus=bus,
            allowed_user_ids={"telegram": "111"},
        )
        assert user_bridge._sender_allowed(
            "111",
            "telegram",
            chat_id="-222",
            chat_type="private",
        )
        assert not user_bridge._sender_allowed(
            "222",
            "telegram",
            chat_id="-222",
            chat_type="private",
        )

        both_bridge = ChannelBridge(
            channels={"telegram": FakeChannel()},
            session_store=store,
            bus=bus,
            allowed_chat_ids={"telegram": "-222"},
            allowed_user_ids={"telegram": "111"},
        )
        assert both_bridge._sender_allowed(
            "111",
            "telegram",
            chat_id="-222",
            chat_type="private",
        )
        assert not both_bridge._sender_allowed(
            "222",
            "telegram",
            chat_id="-222",
            chat_type="private",
        )
        assert not both_bridge._sender_allowed(
            "111",
            "telegram",
            chat_id="-333",
            chat_type="private",
        )

    def test_private_chat_inbound_authorization_before_agent_execution(
        self,
        store,
        bus,
        mock_system,
    ):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
            system=mock_system,
            allowed_chat_ids={"telegram": "-222"},
            allowed_user_ids={"telegram": "111"},
        )

        bridge._on_channel_message(
            ChannelMessage(
                channel="telegram",
                sender="111",
                content="authorized",
                message_id="55",
                conversation_id="-222",
                metadata={"chat_type": "private", "update_id": "private-55"},
            )
        )
        bridge._on_channel_message(
            ChannelMessage(
                channel="telegram",
                sender="222",
                content="blocked sender",
                message_id="56",
                conversation_id="-222",
                metadata={"chat_type": "private", "update_id": "private-56"},
            )
        )
        bridge._on_channel_message(
            ChannelMessage(
                channel="telegram",
                sender="111",
                content="blocked chat",
                message_id="57",
                conversation_id="-333",
                metadata={"chat_type": "private", "update_id": "private-57"},
            )
        )

        mock_system.ask.assert_called_once()

    def test_group_chat_requires_explicit_sender_allowlist(
        self,
        store,
        bus,
    ):
        bridge = ChannelBridge(
            channels={"telegram": FakeChannel()},
            session_store=store,
            bus=bus,
            allowed_chat_ids={"telegram": "-222"},
            allowed_user_ids={"telegram": ""},
        )
        assert not bridge._sender_allowed(
            "111",
            "telegram",
            chat_id="-222",
            chat_type="group",
        )

        bridge._allowed_user_ids["telegram"] = "111"
        assert bridge._sender_allowed(
            "111",
            "telegram",
            chat_id="-222",
            chat_type="group",
        )
        assert not bridge._sender_allowed(
            "222",
            "telegram",
            chat_id="-222",
            chat_type="group",
        )

    def test_authorized_group_reply_uses_group_chat_destination(
        self,
        store,
        bus,
        mock_system,
    ):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
            system=mock_system,
            allowed_user_ids={"telegram": "111"},
        )

        bridge._on_channel_message(
            ChannelMessage(
                channel="telegram",
                sender="111",
                content="hello",
                message_id="55",
                conversation_id="-222",
                metadata={"chat_type": "group", "update_id": "group-55"},
            )
        )

        mock_system.ask.assert_called_once()
        assert fake.sent[-1]["channel"] == "-222"

    def test_telegram_allowlist_rejects_unlisted_sender(
        self,
        store,
        bus,
        mock_system,
    ):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"fake": fake},
            session_store=store,
            bus=bus,
            system=mock_system,
            allowed_senders={"telegram": "111"},
            require_authorized_senders={"telegram": True},
        )

        assert bridge.handle_incoming("222", "hello", "telegram") == ""
        mock_system.ask.assert_not_called()
        assert (
            bridge.handle_incoming("111", "hello", "telegram") == "Hello from Jarvis!"
        )

    def test_telegram_sender_and_chat_are_separated(
        self,
        store,
        bus,
        mock_system,
    ):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
            system=mock_system,
            allowed_senders={"telegram": "111"},
            require_authorized_senders={"telegram": True},
        )

        bridge._on_channel_message(
            ChannelMessage(
                channel="telegram",
                sender="111",
                content="hello",
                message_id="55",
                conversation_id="-222",
            )
        )

        mock_system.ask.assert_called_once()
        assert fake.sent[-1]["channel"] == "-222"
        session = store.get_or_create(
            "telegram:user:111:chat:-222",
            "telegram",
        )
        assert session["conversation_history"]

    def test_send_to_rejects_mismatched_owner_and_chat(
        self,
        store,
        bus,
    ):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
        )
        sender = "telegram:user:alice:chat:-222"
        store.get_or_create(
            sender,
            "telegram",
            requester_id="telegram:user:alice",
            owner_id="alice",
        )
        store.set_notification_preference(
            sender,
            "telegram",
            "telegram",
            recipient="-222",
            requester_id="telegram:user:alice",
            owner_id="alice",
        )

        assert (
            bridge.send_to(
                "telegram",
                "-222",
                "mismatch",
                requester_id="telegram:user:alice",
                chat_id="-222",
                owner_id="bob",
            )
            is False
        )
        assert (
            bridge.send_to(
                "telegram",
                "-222",
                "wrong chat",
                requester_id="telegram:user:alice",
                chat_id="-333",
                owner_id="alice",
            )
            is False
        )
        assert fake.sent == []

    def test_send_to_rejects_unlisted_telegram_recipient(
        self,
        store,
        bus,
    ):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
            allowed_chat_ids={"telegram": "-222"},
        )

        assert bridge.send_to("telegram", "-222", "allowed") is True
        assert bridge.send_to("telegram", "-333", "blocked") is False
        assert len(fake.sent) == 1
        assert fake.sent[0]["channel"] == "-222"

    def test_send_to_fails_closed_without_telegram_allowlist(
        self,
        store,
        bus,
    ):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
        )

        assert bridge.send_to("telegram", "-222", "blocked") is False
        assert fake.sent == []

    def test_send_to_accepts_explicit_user_recipient(
        self,
        store,
        bus,
    ):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
            allowed_user_ids={"telegram": "111"},
        )

        assert bridge.send_to("telegram", "111", "allowed") is True
        assert bridge.send_to("telegram", "222", "blocked") is False
        assert len(fake.sent) == 1

    def test_send_to_preserves_explicit_telegram_session(
        self,
        store,
        bus,
    ):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
        )
        store.get_or_create(
            "telegram:user:111:chat:-222",
            "telegram",
        )
        store.set_notification_preference(
            "telegram:user:111:chat:-222",
            "telegram",
            "telegram",
            recipient="-222",
        )

        assert bridge.send_to("telegram", "-222", "session reply") is True
        assert bridge.send_to("telegram", "-333", "blocked") is False

    def test_send_to_ownerless_non_telegram_requires_persisted_target(
        self,
        store,
        bus,
    ):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"fake": fake},
            session_store=store,
            bus=bus,
        )
        store.get_or_create("legacy-target", "fake")
        store.set_notification_preference(
            "legacy-target",
            "fake",
            "fake",
            recipient="legacy-target",
        )

        assert bridge.send_to("fake", "legacy-target", "allowed") is True
        assert bridge.send_to("fake", "not-persisted", "blocked") is False
        assert len(fake.sent) == 1
        assert fake.sent[0]["channel"] == "legacy-target"


class TestResponseFormatting:
    def test_truncates_long_sms_response(self, bridge, mock_system):
        mock_system.ask.return_value = {"content": "x" * 2000}
        reply = bridge.handle_incoming(
            "user1",
            "tell me a story",
            "fake",
            max_length=1600,
        )
        assert len(reply) <= 1600
        assert "/more" in reply

    def test_short_response_not_truncated(self, bridge, mock_system):
        mock_system.ask.return_value = {"content": "short answer"}
        reply = bridge.handle_incoming("user1", "hi", "fake")
        assert reply == "short answer"
        assert "/more" not in reply


class TestNotificationDelivery:
    def test_pending_notification_is_revalidated_for_owner_chat_recipient(
        self,
        store,
        bus,
    ):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
        )
        sender = "telegram:user:alice:chat:-222"
        store.get_or_create(
            sender,
            "telegram",
            requester_id="telegram:user:alice",
            owner_id="alice",
        )
        store.set_notification_preference(
            sender,
            "telegram",
            "telegram",
            recipient="-222",
            requester_id="telegram:user:alice",
            owner_id="alice",
        )

        assert bridge._notification_recipient_is_persisted(
            "telegram",
            "-222",
            requester_id="telegram:user:alice",
            owner_id="alice",
            chat_id="-222",
        )
        assert not bridge._notification_recipient_is_persisted(
            "telegram",
            "-222",
            requester_id="telegram:user:alice",
            owner_id="bob",
            chat_id="-222",
        )
        assert not bridge._notification_recipient_is_persisted(
            "telegram",
            "-222",
            requester_id="telegram:user:alice",
            owner_id="alice",
            chat_id="-333",
        )

    def test_composite_telegram_notification_recipient_is_normalized(
        self,
        store,
        bus,
    ):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
        )
        sender = "telegram:owner:alice:sender:telegram:user:111:chat:-222"
        store.get_or_create(
            sender,
            "telegram",
            requester_id="telegram:user:111",
            owner_id="alice",
        )
        store.set_notification_preference(
            sender,
            "telegram",
            "telegram",
            recipient="-222",
            requester_id="telegram:user:111",
            owner_id="alice",
        )

        assert bridge._notification_recipient_is_persisted(
            "telegram",
            "telegram:owner:alice:sender:telegram:user:111:chat:-222",
            requester_id="telegram:user:111",
            owner_id="alice",
            chat_id="telegram:user:111:chat:-222",
        )

    def test_notification_matches_requester_and_chat(
        self,
        store,
        bus,
    ):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
        )
        alice = "telegram:user:alice:chat:-222"
        bob = "telegram:user:bob:chat:-333"
        store.get_or_create(alice, "telegram")
        store.set_notification_preference(
            alice,
            "telegram",
            "telegram",
            recipient="-222",
            requester_id="telegram:user:alice",
        )
        store.get_or_create(bob, "telegram")
        store.set_notification_preference(
            bob,
            "telegram",
            "telegram",
            recipient="-333",
            requester_id="telegram:user:bob",
        )
        event = SimpleNamespace(
            event_type=EventType.SCHEDULER_TASK_END,
            data={
                "name": "Alice only",
                "success": True,
                "requester_id": "telegram:user:alice",
                "chat_id": "-222",
            },
        )

        bridge._on_notification_event(event)

        assert len(fake.sent) == 1
        assert fake.sent[0]["channel"] == "-222"

    def test_duplicate_event_is_delivered_once(self, store, bus):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
        )
        sender = "telegram:user:111:chat:-222"
        store.get_or_create(sender, "telegram")
        store.set_notification_preference(
            sender,
            "telegram",
            "telegram",
            recipient="-222",
            requester_id="telegram:user:111",
        )
        event = SimpleNamespace(
            event_type=EventType.SCHEDULER_TASK_END,
            data={
                "name": "digest",
                "success": True,
                "requester_id": "telegram:user:111",
                "chat_id": "-222",
            },
        )

        bridge._on_notification_event(event)
        bridge._on_notification_event(event)

        assert len(fake.sent) == 1
        assert "digest" in fake.sent[0]["content"]

    def test_failed_delivery_is_recorded_not_claimed_sent(self, store, bus):
        fake = FakeChannel()
        fake.send = MagicMock(return_value=False)
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
            allowed_chat_ids={"telegram": "-222"},
        )
        assert store.queue_notification(
            "notification-failure",
            "telegram",
            "-222",
            "retry me",
        )

        assert (
            bridge._send_notification(
                "telegram",
                "-222",
                "retry me",
                dedup_key="notification-failure",
            )
            is False
        )
        status = store.get_notification_status("notification-failure")
        assert status["status"] == "failed"
        assert status["attempts"] == 1

    def test_hebrew_notification_formatting_is_preserved(self, store, bus):
        fake = FakeChannel()
        bridge = ChannelBridge(
            channels={"telegram": fake},
            session_store=store,
            bus=bus,
        )
        sender = "telegram:user:111:chat:-222"
        store.get_or_create(sender, "telegram")
        store.set_notification_preference(
            sender,
            "telegram",
            "telegram",
            recipient="-222",
            requester_id="telegram:user:111",
        )
        event = SimpleNamespace(
            event_type=EventType.AGENT_TICK_ERROR,
            data={
                "agent_name": "Jarvis",
                "error": "שגיאה נסיונית",
                "requester_id": "telegram:user:111",
                "chat_id": "-222",
            },
        )

        bridge._on_notification_event(event)

        assert "שגיאה נסיונית" in fake.sent[0]["content"]
