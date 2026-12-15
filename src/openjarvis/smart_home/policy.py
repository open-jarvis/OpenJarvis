"""Safety policy for Home Assistant MCP tools."""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import re
import threading
import time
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

_DEFAULT_ALLOWED_HA_ENTITY_IDS = frozenset(
    {
        "switch.mtbkh_channel_1_switch",
        "switch.mtbkh_channel_2_switch",
        "switch.mtbkh_channel_3_switch",
        "switch.smart_plug_socket",
        "switch.slvn_channel_1_switch",
        "switch.slvn_channel_2_switch",
        "light.khnyvn_garage_light",
        "climate.midea_0",
        "climate.midea_1",
        "climate.midea_2",
        "climate.midea_3",
        "alarm_control_panel.khnyvn_home_base",
        "lock.front_door",
        "alarm_control_panel.home",
    }
)

_ALLOWED_HA_DOMAINS = frozenset(
    {
        "light",
        "switch",
        "climate",
        "cover",
        "fan",
        "media_player",
        "lock",
        "alarm_control_panel",
        "camera",
        "button",
        "scene",
        "script",
        "automation",
    }
)

_ALLOWED_HA_SERVICES = frozenset(
    {
        "turn_on",
        "turn_off",
        "toggle",
        "set_temperature",
        "set_hvac_mode",
        "set_fan_mode",
        "open_cover",
        "close_cover",
        "stop_cover",
        "volume_set",
        "media_play",
        "media_pause",
        "media_stop",
        "lock",
        "unlock",
        "alarm_arm_home",
        "alarm_arm_away",
        "alarm_arm_night",
        "alarm_disarm",
        "snap_picture",
        "press",
        "turn_on",
        "turn_off",
    }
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


def _derive_ha_service(
    tool_name: str,
    inner_name: str,
    inner_args: dict[str, Any],
) -> str:
    service = str(inner_args.get("service", "")).strip().lower()
    if service:
        return {
            "disarm": "alarm_disarm",
            "arm_home": "alarm_arm_home",
            "arm_away": "alarm_arm_away",
        }.get(service, service)
    compact = re.sub(
        r"[^a-z0-9]",
        "",
        f"{inner_name or tool_name}".lower(),
    )
    if "unlock" in compact:
        return "unlock"
    if "lock" in compact:
        return "lock"
    if "disarm" in compact:
        return "alarm_disarm"
    if "armhome" in compact or "armhome" in compact:
        return "alarm_arm_home"
    if "armaway" in compact:
        return "alarm_arm_away"
    if "turnon" in compact or "switchon" in compact or "hasson" in compact:
        return "turn_on"
    if "turnoff" in compact or "switchoff" in compact or "hassoff" in compact:
        return "turn_off"
    if "toggle" in compact:
        return "toggle"
    return ""


def _validate_ha_write_arguments(
    tool_name: str,
    arguments: dict[str, Any],
    allowed_entity_ids: frozenset[str],
) -> str:
    inner_name, inner_args = _unwrap_nested_arguments(arguments)
    entity_id = str(inner_args.get("entity_id", "")).strip()
    if not entity_id:
        compact = re.sub(
            r"[^a-z0-9]",
            "",
            f"{inner_name or tool_name}".lower(),
        )
        if any(
            marker in compact
            for marker in (
                "automation",
                "backup",
                "restore",
                "delete",
                "remove",
                "config",
            )
        ):
            return ""
        return "missing exact entity_id"
    if entity_id not in allowed_entity_ids:
        return f"entity_id is not in the centralized allowlist: {entity_id}"

    domain = str(inner_args.get("domain", "")).strip().lower()
    entity_domain = entity_id.split(".", 1)[0].strip().lower()
    if domain and domain != entity_domain:
        return "domain does not match entity_id"
    if entity_domain not in _ALLOWED_HA_DOMAINS:
        return f"domain is not allowed: {entity_domain}"

    service = _derive_ha_service(tool_name, inner_name, inner_args)
    if not service:
        return "missing or unrecognized service"
    if service not in _ALLOWED_HA_SERVICES:
        return f"service is not allowed: {service}"
    return ""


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
        allowed_entity_ids: Iterable[str] | None = None,
    ) -> None:
        self.tool_names = set(homeassistant_tool_names)
        self.store = approval_store or get_store()
        self._requester_context = threading.local()
        self.allowed_entity_ids = frozenset(
            str(entity_id).strip()
            for entity_id in (
                allowed_entity_ids
                if allowed_entity_ids is not None
                else _DEFAULT_ALLOWED_HA_ENTITY_IDS
            )
            if str(entity_id).strip()
        )

    def set_requester(self, requester_id: str) -> None:
        self._requester_context.requester_id = str(
            requester_id or ""
        ).strip()

    def __call__(
        self,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> bool | ToolResult:
        if tool_name not in self.tool_names:
            return True
        try:
            from openjarvis.tools.request_context import get_requester_id

            requester_id = get_requester_id()
        except Exception:
            requester_id = ""
        if not requester_id:
            requester_id = str(
                getattr(
                    self._requester_context,
                    "requester_id",
                    "",
                )
                or ""
            ).strip()
        if not requester_id:
            return ToolResult(
                tool_name=tool_name,
                success=False,
                content="Missing requester identity.",
            )

        inner_name, inner_args = _unwrap_nested_arguments(arguments)
        risk = classify_homeassistant_tool(tool_name)
        if risk != "read":
            validation_error = _validate_ha_write_arguments(
                tool_name,
                arguments,
                self.allowed_entity_ids,
            )
            if validation_error:
                return ToolResult(
                    tool_name=tool_name,
                    success=False,
                    content=f"פעולת בית חכם נדחתה: {validation_error}",
                )
        if inner_name:
            domain = str(inner_args.get("domain", "")).strip().lower()
            service = str(inner_args.get("service", "")).strip().lower()
            sensitive_services = {
                "unlock",
                "disarm",
                "lock",
                "alarm",
                "delete",
                "remove",
                "restore",
                "backup",
            }
            sensitive_domains = {
                "lock",
                "alarm_control_panel",
                "automation",
                "script",
            }
            if (
                domain in sensitive_domains
                or service in sensitive_services
                or any(marker in service for marker in sensitive_services)
            ):
                risk = "sensitive"
            elif service or domain:
                risk = "normal"
        if risk in {"read", "normal"}:
            return True

        fingerprint = _action_fingerprint(tool_name, arguments)
        permission_key = f"homeassistant:{fingerprint}"

        existing = None
        for action in self.store.list_pending(requester_id=requester_id):
            if (
                action.permission_key == permission_key
                and action.requester_id == requester_id
            ):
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
                requester_id=requester_id,
            )

        return ToolResult(
            tool_name=tool_name,
            success=False,
            content=(
                f"פעולה רגישה ממתינה לאישור [{action.id}]. "
                "הפעולה לא בוצעה."
            ),
        )


def _execute_tool_with_timeout(
    tool: Any,
    *,
    timeout_seconds: float = 30.0,
    **kwargs: Any,
) -> ToolResult:
    executor = concurrent.futures.ThreadPoolExecutor(
        max_workers=1,
        thread_name_prefix="ha-approval-exec",
    )
    try:
        future = executor.submit(tool.execute, **kwargs)
        try:
            return future.result(timeout=timeout_seconds)
        except concurrent.futures.TimeoutError:
            future.cancel()
            return ToolResult(
                tool_name=tool.spec.name,
                content="Home Assistant operation timed out",
                success=False,
            )
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def _payload_entity_id(payload: Any) -> str:
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (json.JSONDecodeError, TypeError):
            return ""
    if not isinstance(payload, dict):
        return ""
    for key in ("entity_id", "verified_entity_id"):
        value = payload.get(key)
        if value:
            return str(value).strip()
    data = payload.get("data")
    if isinstance(data, dict):
        for key in ("entity_id", "verified_entity_id"):
            value = data.get(key)
            if value:
                return str(value).strip()
    return ""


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

    validation_error = _validate_ha_write_arguments(
        tool_name,
        tool_arguments,
        _DEFAULT_ALLOWED_HA_ENTITY_IDS,
    )
    if validation_error:
        return False, f"פעולת בית חכם נדחתה: {validation_error}"

    for tool in homeassistant_tools:
        if tool.spec.name == tool_name:
            try:
                write_timeout = float(
                    getattr(tool.spec, "timeout_seconds", 30.0)
                    or 30.0
                )
                result = _execute_tool_with_timeout(
                    tool,
                    timeout_seconds=write_timeout,
                    **tool_arguments,
                )
                if not result.success:
                    return False, str(result.content)

                inner_name, inner_args = _unwrap_nested_arguments(tool_arguments)
                service = _derive_ha_service(
                    tool_name,
                    inner_name,
                    inner_args,
                )
                entity_id = str(inner_args.get("entity_id", "")).strip()
                state_expectations = {
                    "turn_on": "on",
                    "turn_off": "off",
                    "lock": "locked",
                    "unlock": "unlocked",
                    "alarm_disarm": "disarmed",
                    "alarm_arm_home": "armed_home",
                    "alarm_arm_away": "armed_away",
                }
                expected = state_expectations.get(service)
                if (
                    expected
                    and entity_id
                ):
                    read_proxy = None
                    for candidate in homeassistant_tools:
                        if candidate.spec.name == "ha_call_read_tool":
                            read_proxy = candidate
                            break
                    if read_proxy is None:
                        return (
                            False,
                            "לא ניתן לאמת את מצב המכשיר לאחר הפעולה",
                        )
                    read_timeout = float(
                        getattr(read_proxy.spec, "timeout_seconds", 30.0)
                        or 30.0
                    )
                    verified = False
                    deadline = time.monotonic() + 3.0
                    while time.monotonic() <= deadline:
                        read_result = _execute_tool_with_timeout(
                            read_proxy,
                            timeout_seconds=min(read_timeout, 3.0),
                            name="ha_get_state",
                            arguments={"entity_id": entity_id},
                        )
                        if not read_result.success:
                            break
                        read_payload: Any = read_result.content
                        if isinstance(read_payload, str):
                            try:
                                read_payload = json.loads(read_payload)
                            except (json.JSONDecodeError, TypeError):
                                read_payload = {}
                        returned_entity_id = _payload_entity_id(read_payload)
                        if returned_entity_id and returned_entity_id != entity_id:
                            return (
                                False,
                                "לא אומת שהמצב שייך לישות המבוקשת",
                            )
                        state = ""
                        if isinstance(read_payload, dict):
                            data = read_payload.get("data")
                            nested_state = (
                                data.get("state")
                                if isinstance(data, dict)
                                else ""
                            )
                            state = str(
                                read_payload.get("state")
                                or read_payload.get("verified_state")
                                or nested_state
                                or ""
                            ).strip().lower()
                        if state == expected:
                            verified = True
                            break
                        time.sleep(0.1)
                    if not verified:
                        return (
                            False,
                            "לא אומת מצב המכשיר לאחר הפעולה",
                        )

                return True, str(result.content)
            except Exception as exc:
                return False, str(exc)

    return False, f"Home Assistant tool '{tool_name}' is unavailable"
