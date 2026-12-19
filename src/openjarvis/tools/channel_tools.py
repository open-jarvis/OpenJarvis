"""Channel MCP tools — expose channel operations as BaseTool instances.

These tools wrap the ``BaseChannel`` ABC so that channel operations
(send, list, status) are discoverable and callable via MCP.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, List, Optional

from openjarvis.channels._stubs import BaseChannel, OutboundDocument
from openjarvis.channels.delivery_context import current_delivery_context
from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.security.file_policy import is_sensitive_file
from openjarvis.security.scanner import SecretScanner
from openjarvis.tools._paths import resolve_allowed_dirs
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
                        "description": "Target chat/channel ID to send to.",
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
                "required": ["channel", "content"],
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
        content = params.get("content", "")
        if not target or not content:
            return ToolResult(
                tool_name="channel_send",
                content="Both 'channel' and 'content' are required.",
                success=False,
            )
        try:
            ok = self._channel.send(
                target,
                content,
                conversation_id=params.get("conversation_id", ""),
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


@ToolRegistry.register("channel_send_document")
class ChannelSendDocumentTool(BaseTool):
    """Send an allowed local document to the current channel conversation."""

    tool_id = "channel_send_document"
    is_local = False

    def __init__(
        self,
        channel: BaseChannel | None = None,
        allowed_dirs: Optional[List[str]] = None,
    ) -> None:
        self._channel = channel
        self._allowed_dirs = [
            Path(path).expanduser().resolve()
            for path in resolve_allowed_dirs(allowed_dirs)
        ]

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description=(
                "Send a local document to the current authorized channel "
                "conversation. The file must be inside an allowed directory."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Path to the local document.",
                    },
                    "caption": {
                        "type": "string",
                        "description": "Optional caption (maximum 1024 characters).",
                    },
                },
                "required": ["path"],
            },
            category="channel",
        )

    def _failure(self, message: str) -> ToolResult:
        return ToolResult(tool_name=self.tool_id, content=message, success=False)

    def execute(self, **params: Any) -> ToolResult:
        context = current_delivery_context()
        if self._channel is None:
            return self._failure("No channel backend configured.")
        if context is None:
            return self._failure(
                "Document delivery requires a current channel conversation."
            )
        if context.channel_id != self._channel.channel_id:
            return self._failure("The current channel does not match the backend.")
        if not self._allowed_dirs:
            return self._failure("Document delivery requires configured allowed_dirs.")

        raw_path = params.get("path")
        caption = params.get("caption", "")
        if not isinstance(raw_path, str) or not raw_path.strip():
            return self._failure("A document path is required.")
        if not isinstance(caption, str) or len(caption) > 1024:
            return self._failure("Caption must be at most 1024 characters.")

        try:
            candidate = Path(raw_path).expanduser()
            if not candidate.is_absolute():
                candidate = self._allowed_dirs[0] / candidate
            if is_sensitive_file(candidate):
                return self._failure("The requested document is not allowed.")
            resolved = candidate.resolve(strict=True)
            if is_sensitive_file(resolved):
                return self._failure("The requested document is not allowed.")
            if not any(
                resolved == root or resolved.is_relative_to(root)
                for root in self._allowed_dirs
            ):
                return self._failure("The requested document is not allowed.")
            if not resolved.is_file() or not os.access(resolved, os.R_OK):
                return self._failure("The requested document is not a readable file.")
            max_size = getattr(self._channel, "max_document_size_bytes", 0)
            with candidate.open("rb") as handle:
                opened = os.fstat(handle.fileno())
                final_path = candidate.resolve(strict=True)
                final_stat = final_path.stat()
                if (opened.st_dev, opened.st_ino) != (
                    final_stat.st_dev,
                    final_stat.st_ino,
                ):
                    return self._failure(
                        "The requested document changed during validation."
                    )
                if is_sensitive_file(final_path) or not any(
                    final_path == root or final_path.is_relative_to(root)
                    for root in self._allowed_dirs
                ):
                    return self._failure("The requested document is not allowed.")
                size = opened.st_size
                if size <= 0:
                    return self._failure("The requested document is empty.")
                if max_size and size > max_size:
                    return self._failure(
                        "The requested document exceeds the size limit."
                    )
                content = handle.read(max_size + 1 if max_size else size + 1)
                if len(content) != size or (max_size and len(content) > max_size):
                    return self._failure(
                        "The requested document changed during validation."
                    )
                scan = SecretScanner().scan(content.decode("utf-8", errors="ignore"))
                if not scan.clean:
                    return self._failure(
                        "The requested document contains protected secret data."
                    )
            document = OutboundDocument(
                content=content,
                filename=final_path.name,
                caption=caption,
                size_bytes=size,
            )
            ok = self._channel.send_document(
                context.destination,
                document,
                conversation_id=context.reply_to,
            )
        except Exception:
            return self._failure("The requested document could not be validated.")

        if not ok:
            return self._failure("Document delivery failed.")
        return ToolResult(
            tool_name=self.tool_id,
            content="Document delivered to the current conversation.",
            success=True,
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
    "ChannelSendDocumentTool",
    "ChannelSendTool",
    "ChannelStatusTool",
]
