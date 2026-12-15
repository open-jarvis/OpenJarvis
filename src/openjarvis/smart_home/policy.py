"""Safety policy for Home Assistant MCP tools."""

from __future__ import annotations

import json
import re
import hashlib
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


_SENSITIVE_VALUE_KEYS = (
    "token",
    "secret",
    "password",
    "authorization",
    "api_key",
    "apikey",
    "credential",
    "private_key",
    "passphrase",
    "pin",
    "auth",
    "code",
    "otp",
    "cookie",
    "session",
    "jwt",
    "bearer",
    "accesstoken",
    "refreshtoken",
)


def _sanitize_sensitive_value(value: Any) -> Any:
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key).lower()
            normalized_key = re.sub(r"[^a-z0-9]", "", key_text)
            if any(
                marker in key_text or marker in normalized_key
                for marker in _SENSITIVE_VALUE_KEYS
            ):
                sanitized[str(key)] = "[redacted]"
            else:
                sanitized[str(key)] = _sanitize_sensitive_value(item)
        return sanitized
    if isinstance(value, list):
        return [_sanitize_sensitive_value(item) for item in value]
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
            except Exception:
                return value
            return _sanitize_sensitive_value(parsed)
        redacted = re.sub(
            r"(?i)\b(authorization|bearer|api[-_]?key|access[-_]?token|"
            r"refresh[-_]?token|password|secret|cookie|session|pin|jwt)\b"
            r"(\s*[:=]\s*)[^,\s;&]+",
            r"\1\2[redacted]",
            value,
        )
        redacted = re.sub(
            r"(?i)([?&](?:token|api[-_]?key|access[-_]?token|secret)=)[^&#\s]+",
            r"\1[redacted]",
            redacted,
        )
        redacted = re.sub(
            r"(?i)\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b",
            "[redacted]",
            redacted,
        )
        return redacted
    return value


def _unwrap_nested_arguments(arguments: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    inner_name = ""
    inner_args = arguments
    if not isinstance(arguments, dict):
        return inner_name, {}
    nested = arguments.get("arguments")
    if nested is None:
        nested = arguments.get("tool_arguments")
    if isinstance(nested, str):
        stripped = nested.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
            except Exception:
                parsed = None
            if isinstance(parsed, dict):
                nested = parsed
    if isinstance(nested, dict):
        inner_args = nested
        inner_name = str(
            arguments.get("name")
            or arguments.get("tool_name")
            or ""
        ).strip()
    return inner_name, inner_args


def _action_fingerprint(tool_name: str, arguments: dict[str, Any]) -> str:
    inner_name, inner_args = _unwrap_nested_arguments(arguments)
    parts = [inner_name or tool_name]
    for key in (
        "entity_id",
        "area_id",
        "device_id",
        "domain",
        "room",
        "location",
        "service",
        "action",
    ):
        value = inner_args.get(key)
        if value not in (None, ""):
            parts.append(f"{key}:{value}")
    compact = json.dumps(
        _sanitize_sensitive_value(inner_args),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    if compact:
        parts.append(
            "payload_sha256:"
            + hashlib.sha256(compact.encode("utf-8")).hexdigest()[:16]
        )
    return ":".join(parts)


def _safe_description(tool_name: str, arguments: dict[str, Any]) -> str:
    inner_name, inner_args = _unwrap_nested_arguments(arguments)

    display_name = inner_name or tool_name
    targets = []
    for key in (
        "entity_id",
        "area_id",
        "room",
        "location",
        "device_id",
        "domain",
        "service",
        "action",
    ):
        value = inner_args.get(key)
        if value not in (None, ""):
            sanitized_value = _sanitize_sensitive_value(value)
            if isinstance(sanitized_value, (dict, list)):
                sanitized_value = json.dumps(
                    sanitized_value,
                    sort_keys=True,
                    ensure_ascii=False,
                )
            if sanitized_value not in (None, "", "[redacted]"):
                targets.append(f"{key}={sanitized_value}")
    payload_text = ""
    if inner_args:
        payload_text = json.dumps(
            _sanitize_sensitive_value(inner_args),
            sort_keys=True,
            ensure_ascii=False,
        )
        payload_text = re.sub(r"[^a-zA-Z0-9:_\\-{},.[\\] ]", "", payload_text)
        payload_text = payload_text[:200]
    suffix_parts = targets
    if payload_text:
        suffix_parts.append(f"payload={payload_text}")
    suffix = f" ({', '.join(suffix_parts)})" if suffix_parts else ""
    return f"פעולת בית חכם רגישה: {display_name}{suffix}"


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
