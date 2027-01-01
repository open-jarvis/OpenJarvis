"""MCP tool adapter — wraps external MCP server tools as native BaseTool instances."""

from __future__ import annotations

import base64
from dataclasses import replace
from typing import Any, List

from openjarvis.core.types import ToolResult
from openjarvis.mcp.client import MCPClient
from openjarvis.tools._stubs import BaseTool, ToolSpec


_MAX_IMAGE_BYTES = 12 * 1024 * 1024
_ALLOWED_IMAGE_MIME_TYPES = {"image/png", "image/jpeg", "image/webp"}
_CONFIRMATION_REQUIRED_TOOLS = {
    "computer_screenshot",
    "computer_screenshot_region",
    "computer_list_windows",
    "computer_click",
    "computer_move_mouse",
    "computer_drag",
    "computer_type_text",
    "computer_press_key",
    "computer_hotkey",
    "computer_scroll",
    "computer_open_application",
    "computer_focus_window",
}


class MCPToolAdapter(BaseTool):
    """Wraps a single MCP-hosted tool as a native BaseTool.

    This adapter enables tools discovered from external MCP servers to
    be used seamlessly within OpenJarvis agents via the ``ToolExecutor``.

    Parameters
    ----------
    client:
        The ``MCPClient`` connected to the external MCP server.
    tool_spec:
        The ``ToolSpec`` describing this tool (from ``MCPClient.list_tools()``).
    """

    tool_id = "mcp_adapter"
    is_local = False

    def __init__(self, client: MCPClient, tool_spec: ToolSpec) -> None:
        self._client = client
        # Desktop screenshots disclose screen contents and input tools can change
        # the user's session. Require a fresh interactive approval for each call.
        self._spec = replace(
            tool_spec,
            requires_confirmation=(
                tool_spec.requires_confirmation
                or tool_spec.name in _CONFIRMATION_REQUIRED_TOOLS
            ),
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    def execute(self, **params: Any) -> ToolResult:
        """Execute the remote MCP tool and return a ToolResult."""
        try:
            result = self._client.call_tool(self._spec.name, params)
            content_parts = result.get("content", [])
            text_parts: list[str] = []
            images: list[str] = []
            image_mime_types: list[str] = []
            for part in content_parts:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text" and isinstance(part.get("text"), str):
                    text_parts.append(part["text"])
                    continue
                if part.get("type") != "image":
                    continue

                data = part.get("data")
                mime_type = str(
                    part.get("mimeType") or part.get("mime_type") or ""
                ).lower()
                if mime_type not in _ALLOWED_IMAGE_MIME_TYPES:
                    text_parts.append(
                        "[Skipped MCP image with unsupported MIME type: "
                        f"{mime_type or 'unknown'}]"
                    )
                    continue
                if not isinstance(data, str) or len(data) > (
                    (_MAX_IMAGE_BYTES * 4 // 3) + 8
                ):
                    text_parts.append(
                        "[Skipped MCP image: invalid or oversized image data]"
                    )
                    continue
                try:
                    decoded = base64.b64decode(data, validate=True)
                except (ValueError, TypeError):
                    text_parts.append("[Skipped MCP image: invalid base64 data]")
                    continue
                if not decoded or len(decoded) > _MAX_IMAGE_BYTES:
                    text_parts.append(
                        "[Skipped MCP image: image exceeds the 12 MiB limit]"
                    )
                    continue
                images.append(data)
                image_mime_types.append(mime_type)

            metadata = {}
            if images:
                metadata = {
                    "images": images,
                    "image_mime_types": image_mime_types,
                }
                text_parts.append(
                    f"[Attached {len(images)} screenshot image(s) for visual analysis.]"
                )
            return ToolResult(
                tool_name=self._spec.name,
                content="\n".join(text_parts),
                success=not result.get("isError", False),
                metadata=metadata,
            )
        except Exception as exc:
            return ToolResult(
                tool_name=self._spec.name,
                content=f"MCP tool error: {exc}",
                success=False,
            )


class MCPToolProvider:
    """Discovers tools from an MCP server and returns BaseTool adapters.

    Parameters
    ----------
    client:
        The ``MCPClient`` connected to the MCP server.
    """

    def __init__(self, client: MCPClient) -> None:
        self._client = client

    def discover(self) -> List[BaseTool]:
        """Discover available tools and return them as BaseTool adapters."""
        specs = self._client.list_tools()
        return [MCPToolAdapter(self._client, s) for s in specs]


__all__ = ["MCPToolAdapter", "MCPToolProvider"]
