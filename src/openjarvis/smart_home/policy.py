"""Safety policy for Home Assistant MCP tools."""

from __future__ import annotations

import json
import re
from typing import Any, Iterable, Optional, Tuple

from openjarvis.core.types import ToolResult
from openjarvis.tools.approval_store import (
    TIER_HIGH,
    ApprovalStore,
)
from openjarvis.tools.proactive_tools import get_store


def mark_homeassistant_tools(
    tools: Iterable[Any],
    server_name: str,
) -> list[Any]:
    """Mark discovered MCP tools with their external server provenance."""
    marked = list(tools)
    if str(server_name).strip().lower() not in {
        "homeassistant",
        "ha",
        "ha-mcp",
    }:
        return marked

    for tool in marked:
        metadata = tool.spec.metadata
        metadata["mcp_server"] = str(server_name)
        metadata["homeassistant"] = True
    return marked


def is_homeassistant_tool(tool: Any) -> bool:
    """Return whether a tool is tagged as a Home Assistant MCP tool."""
    metadata = getattr(tool.spec, "metadata", {}) or {}
    return bool(metadata.get("homeassistant"))


_READ_PATTERNS = (
    "get",
    "list",
    "search",
    "find",
    "read",
    "fetch",
    "livecontext",
    "state",
    "history",
    "overview",
    "status",
)

_SENSITIVE_PATTERNS = (
    "lock",
    "unlock",
    "alarm",
    "security",
    "disarm",
    "arm",
    "backup",
    "restore",
    "delete",
    "remove",
    "automation",
    "authorization",
    "permission",
    "config",
)

_NORMAL_MUTATING_PATTERNS = (
    "turnon",
    "turnoff",
    "toggle",
    "set",
    "open",
    "close",
    "play",
    "pause",
    "stop",
    "start",
    "volume",
    "brightness",
    "color",
    "temperature",
    "hvac",
    "mode",
    "fan",
    "cover",
    "climate",
    "media",
    "switch",
    "light",
)


def classify_homeassistant_tool(tool_name: str) -> str:
    """Classify an HA tool as read-only, normal mutating, or sensitive."""
    compact = re.sub(r"[^a-z0-9]", "", str(tool_name).lower())
    if any(pattern in compact for pattern in _READ_PATTERNS):
        return "read"
    if any(pattern in compact for pattern in _SENSITIVE_PATTERNS):
        return "sensitive"
    if any(pattern in compact for pattern in _NORMAL_MUTATING_PATTERNS):
        return "normal"
    return "sensitive"


def _action_fingerprint(tool_name: str, arguments: dict[str, Any]) -> str:
    parts = [tool_name]
    for key in ("entity_id", "area_id", "device_id", "service", "action"):
        value = arguments.get(key)
        if value not in (None, ""):
            parts.append(f"{key}:{value}")
    if len(parts) == 1:
        compact = json.dumps(arguments, sort_keys=True, ensure_ascii=False)
        compact = re.sub(r"[^a-zA-Z0-9:_-]", "", compact)[:80]
        if compact:
            parts.append(compact)
    return ":".join(parts)


def _safe_description(tool_name: str, arguments: dict[str, Any]) -> str:
    targets = []
    for key in ("entity_id", "area_id", "room", "location", "device_id"):
        value = arguments.get(key)
        if value not in (None, ""):
            targets.append(f"{key}={value}")
    suffix = f" ({', '.join(targets)})" if targets else ""
    return f"פעולת בית חכם רגישה: {tool_name}{suffix}"


class SmartHomeToolPolicy:
    """Queue sensitive HA MCP calls and allow read/normal calls."""

    def __init__(
        self,
        homeassistant_tool_names: Iterable[str],
        *,
        approval_store: Optional[ApprovalStore] = None,
    ) -> None:
        self.tool_names = set(homeassistant_tool_names)
        self.store = approval_store or get_store()

    def __call__(
        self,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> bool | ToolResult:
        if tool_name not in self.tool_names:
            return True

        risk = classify_homeassistant_tool(tool_name)
        if risk in {"read", "normal"}:
            return True

        fingerprint = _action_fingerprint(tool_name, arguments)
        permission_key = f"homeassistant:{fingerprint}"

        existing = None
        for action in self.store.list_pending():
            if action.permission_key == permission_key:
                existing = action
                break

        if existing is not None:
            action = existing
        else:
            action = self.store.queue_action(
                action_type=f"homeassistant_{tool_name}",
                description=_safe_description(tool_name, arguments),
                payload={
                    "tool_name": tool_name,
                    "tool_arguments": arguments,
                },
                permission_key=permission_key,
                tier=TIER_HIGH,
            )

        return ToolResult(
            tool_name=tool_name,
            success=False,
            content=(
                f"פעולה רגישה ממתינה לאישור [{action.id}]. "
                "הפעולה לא בוצעה."
            ),
        )


def execute_homeassistant_action(
    action: Any,
    homeassistant_tools: Iterable[Any],
) -> Tuple[bool, str]:
    """Execute an approved pending action through its HA MCP adapter."""
    payload = getattr(action, "payload", {}) or {}
    tool_name = payload.get("tool_name", "")
    tool_arguments = payload.get("tool_arguments", {})
    if not isinstance(tool_arguments, dict):
        return False, "Invalid Home Assistant action arguments"

    for tool in homeassistant_tools:
        if tool.spec.name == tool_name:
            try:
                result = tool.execute(**tool_arguments)
                return bool(result.success), str(result.content)
            except Exception as exc:
                return False, str(exc)

    return False, f"Home Assistant tool '{tool_name}' is unavailable"
