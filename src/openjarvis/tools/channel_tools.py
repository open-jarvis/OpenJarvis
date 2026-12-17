"""Channel MCP tools — expose channel operations as BaseTool instances.

These tools wrap the ``BaseChannel`` ABC so that channel operations
(send, list, status) are discoverable and callable via MCP.
"""

from __future__ import annotations

from typing import Any

from openjarvis.channels._stubs import BaseChannel
from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec


@ToolRegistry.register("channel_send")
class ChannelSendTool(BaseTool):
    """MCP-exposed tool: send a message via a channel backend."""

    tool_id = "channel_send"
    is_local = False

    def __init__(self, channel: BaseChannel | None = None) -> None:
        self._channel = channel

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="channel_send",
            description="Send a message to a channel (Telegram, Discord, Slack, etc.).",
            parameters={
                "type": "object",
                "properties": {
                    "channel": {
                        "type": "string",
                        "description": "Channel type: telegram, slack, discord, etc.",
                    },
                    "recipient": {
                        "type": "string",
                        "description": "Native recipient/chat/channel ID.",
                    },
                    "content": {
                        "type": "string",
                        "description": "The message content to send.",
                    },
                    "conversation_id": {
                        "type": "string",
                        "description": "Optional conversation/thread ID for replies.",
                    },
                },
                "required": ["channel", "recipient", "content"],
            },
            category="channel",
        )

    def execute(self, **params: Any) -> ToolResult:
        if self._channel is None:
            return ToolResult(
                tool_name="channel_send",
                content="No channel backend configured.",
                success=False,
            )
        target = params.get("channel", "")
        recipient = params.get("recipient", "")
        content = params.get("content", "")
        if not target or not content:
            return ToolResult(
                tool_name="channel_send",
                content="Both 'channel' and 'content' are required.",
                success=False,
            )
        try:
            from openjarvis.tools.request_context import (
                get_chat_id,
                get_correlation_id,
                get_owner_id,
                get_requester_id,
                is_request_context_active,
                is_shared_personal_principal,
                is_synthetic_principal,
            )

            requester_id = get_requester_id()
            chat_id = get_chat_id()
            correlation_id = get_correlation_id()
            owner_id = get_owner_id()
            context_active = is_request_context_active()
        except Exception:
            requester_id = ""
            chat_id = ""
            correlation_id = ""
            owner_id = ""
            context_active = False
        if not requester_id and not context_active:
            requester_id = "rest:local"
            owner_id = "rest:local"
            chat_id = recipient or target
            correlation_id = "local-channel-send"
        if not recipient and target not in {
            "telegram",
            "slack",
            "discord",
            "imessage",
            "whatsapp",
            "sendblue",
            "chat",
        }:
            recipient = target
        if not recipient:
            return ToolResult(
                tool_name="channel_send",
                content="A recipient/chat ID is required for channel sends.",
                success=False,
            )
        if not requester_id:
            return ToolResult(
                tool_name="channel_send",
                content="Authenticated requester identity is required.",
                success=False,
            )
        try:
            owner_is_shared = bool(owner_id) and is_shared_personal_principal(owner_id)
        except Exception:
            owner_is_shared = bool(owner_id) and (
                owner_id.startswith("rest:key:")
                or owner_id.lower().startswith(
                    ("synthetic:", "process:", "daemon:", "worker:")
                )
            )
        if (
            is_shared_personal_principal(requester_id)
            or owner_is_shared
            or is_synthetic_principal(requester_id)
        ):
            if requester_id.startswith("rest:key:"):
                shared_detail = "Shared API-key principals"
            elif is_synthetic_principal(requester_id):
                shared_detail = "Synthetic principals"
            else:
                shared_detail = "Shared or synthetic principals"
            return ToolResult(
                tool_name="channel_send",
                content=(f"{shared_detail} cannot send personal channel messages."),
                success=False,
            )
        if requester_id != "rest:local" and not owner_id:
            return ToolResult(
                tool_name="channel_send",
                content="Owner identity is required for personal channel sends.",
                success=False,
            )
        owner_id = owner_id or requester_id
        if (
            requester_id != "rest:local"
            and owner_id != requester_id
            and not (
                owner_id == "household:shared"
                or owner_id.lower().startswith(
                    ("shared:", "household:", "rest:shared:", "namespace:shared:")
                )
            )
        ):
            return ToolResult(
                tool_name="channel_send",
                content="Channel send owner/requester identity mismatch.",
                success=False,
            )
        if requester_id != "rest:local" and not chat_id:
            return ToolResult(
                tool_name="channel_send",
                content="Chat identity is required for personal channel sends.",
                success=False,
            )
        if requester_id != "rest:local" and not correlation_id:
            return ToolResult(
                tool_name="channel_send",
                content="Correlation identity is required for personal channel sends.",
                success=False,
            )
        if not chat_id:
            chat_id = recipient
        if requester_id == "rest:local" and chat_id in {"", "rest:rest:local"}:
            chat_id = recipient
        if (
            requester_id != "rest:local"
            and str(recipient).strip() != str(chat_id).strip()
        ):
            return ToolResult(
                tool_name="channel_send",
                content="Recipient and chat identity must agree.",
                success=False,
            )
        if target == "telegram":
            # Direct channel objects must not bypass ChannelBridge ownership
            # checks.  Require both an owner-aware recipient verifier and the
            # send_to facade that carries requester/chat/correlation context.
            checker = getattr(
                self._channel,
                "is_telegram_recipient_allowed",
                None,
            )
            send_to = getattr(self._channel, "send_to", None)
            if not callable(checker) or not callable(send_to):
                return ToolResult(
                    tool_name="channel_send",
                    content=("Telegram sends require an owner-aware channel bridge."),
                    success=False,
                )
            if not checker(
                recipient,
                requester_id=requester_id,
                chat_id=chat_id or recipient,
                owner_id=owner_id,
            ):
                return ToolResult(
                    tool_name="channel_send",
                    content="Telegram recipient is not authorized for requester.",
                    success=False,
                )
        else:
            # Generic channel sends must not bypass an owner-aware bridge.
            # Direct in-process channels are accepted only for keyless local
            # use; shared/synthetic identities remain fail-closed.
            send_to = getattr(self._channel, "send_to", None)
            if not callable(send_to) and requester_id != "rest:local":
                return ToolResult(
                    tool_name="channel_send",
                    content=(
                        "Channel sends require an owner-aware channel bridge "
                        "for non-local requesters."
                    ),
                    success=False,
                )
        try:
            send_to = getattr(self._channel, "send_to", None)
            if recipient and callable(send_to):
                ok = send_to(
                    target,
                    recipient,
                    content,
                    conversation_id=params.get("conversation_id", ""),
                    requester_id=requester_id,
                    chat_id=chat_id or recipient,
                    correlation_id=correlation_id,
                    owner_id=owner_id,
                )
            else:
                send_metadata = {
                    "requester_id": requester_id,
                    "chat_id": chat_id or recipient,
                    "correlation_id": correlation_id,
                    "owner_id": owner_id,
                }
                if recipient:
                    ok = self._channel.send(
                        recipient,
                        content,
                        conversation_id=params.get("conversation_id", ""),
                        metadata=send_metadata,
                    )
                else:
                    ok = self._channel.send(
                        target,
                        content,
                        conversation_id=params.get("conversation_id", ""),
                        metadata=send_metadata,
                    )
            if ok:
                return ToolResult(
                    tool_name="channel_send",
                    content=f"Message sent to {target}",
                    success=True,
                )
            return ToolResult(
                tool_name="channel_send",
                content=f"Failed to send message to {target}",
                success=False,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="channel_send",
                content=f"Send error: {exc}",
                success=False,
            )


@ToolRegistry.register("channel_list")
class ChannelListTool(BaseTool):
    """MCP-exposed tool: list available channels."""

    tool_id = "channel_list"

    def __init__(self, channel: BaseChannel | None = None) -> None:
        self._channel = channel

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="channel_list",
            description="List available messaging channels.",
            parameters={
                "type": "object",
                "properties": {},
            },
            category="channel",
        )

    def execute(self, **params: Any) -> ToolResult:
        if self._channel is None:
            return ToolResult(
                tool_name="channel_list",
                content="No channel backend configured.",
                success=False,
            )
        try:
            channels = self._channel.list_channels()
            if not channels:
                return ToolResult(
                    tool_name="channel_list",
                    content="No channels available.",
                    success=True,
                )
            return ToolResult(
                tool_name="channel_list",
                content="\n".join(channels),
                success=True,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="channel_list",
                content=f"List error: {exc}",
                success=False,
            )


@ToolRegistry.register("channel_status")
class ChannelStatusTool(BaseTool):
    """MCP-exposed tool: check channel connection status."""

    tool_id = "channel_status"

    def __init__(self, channel: BaseChannel | None = None) -> None:
        self._channel = channel

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="channel_status",
            description="Check the connection status of the messaging channel.",
            parameters={
                "type": "object",
                "properties": {},
            },
            category="channel",
        )

    def execute(self, **params: Any) -> ToolResult:
        if self._channel is None:
            return ToolResult(
                tool_name="channel_status",
                content="No channel backend configured.",
                success=False,
            )
        try:
            st = self._channel.status()
            return ToolResult(
                tool_name="channel_status",
                content=f"Channel status: {st.value}",
                success=True,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="channel_status",
                content=f"Status error: {exc}",
                success=False,
            )


__all__ = [
    "ChannelListTool",
    "ChannelSendTool",
    "ChannelStatusTool",
]
