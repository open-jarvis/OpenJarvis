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


_HA_READ_MARKERS = (
    "מה",
    "איזה",
    "מצב",
    "סטטוס",
    "דולק",
    "דולקים",
    "פועל",
    "פועלים",
    "עובד",
    "עובדים",
    "פעיל",
    "פעילים",
    "נשאר",
    "מזגן",
    "אור",
    "תאורה",
    "מכשיר",
    "מכשירים",
    "חיישן",
    "תרמוסטט",
    "סלון",
    "מטבח",
    "חדר",
    "מוסך",
    "מזנון",
    "what",
    "which",
    "state",
    "status",
    "on",
    "off",
    "active",
    "running",
    "working",
    "light",
    "climate",
    "switch",
    "sensor",
    "device",
    "devices",
    "living room",
    "bedroom",
    "kitchen",
    "garage",
)

_HA_ACTION_MARKERS = (
    "הדלק",
    "תדליק",
    "כבה",
    "תכבה",
    "הפעל",
    "תפעיל",
    "עצור",
    "שנה",
    "קבע",
    "turn on",
    "turn off",
    "switch on",
    "switch off",
    "set ",
    "change ",
    "unlock",
    "lock ",
)

_HA_ACTIVE_STATES = frozenset(
    {
        "on",
        "heat",
        "cool",
        "heat_cool",
        "auto",
        "dry",
        "fan_only",
        "open",
        "opening",
        "playing",
        "paused",
        "locked",
        "unlocked",
        "armed_home",
        "armed_away",
        "armed_night",
        "armed_vacation",
        "arming",
        "disarming",
        "pending",
        "triggered",
    }
)


def looks_like_homeassistant_read(query: str) -> bool:
    """Return whether a query is seeking live Home Assistant state."""
    text = str(query or "").strip().lower()
    if not text:
        return False
    if any(marker in text for marker in _HA_ACTION_MARKERS):
        return False
    if re.search(
        r"\b(?:light|switch|climate|sensor|binary_sensor|automation|"
        r"cover|fan|media_player|alarm_control_panel|lock)\.[a-z0-9_-]+\b",
        text,
    ):
        return True

    general_active_request = re.search(
        r"(?:מה\s+(?:דולק|דואלק|דלוק|פועל|עובד|נשאר)"
        r"|/status\b"
        r"|(?:סיכום\s+)?מצב\s+הבית(?:\s+החכם)?"
        r"|status\s+(?:of\s+)?(?:the\s+)?(?:smart\s+)?home"
        r"|home\s+(?:status|overview)"
        r"|מה.*(?:דולק|דולקים|פועל|פועלים|עובד|עובדים|פעיל|פעילים)"
        r".*(?:כרגע|בבית|נשאר)"
        r"|איזה\s+(?:מכשירים|אורות|מזגנים|חיישנים)\s+"
        r"(?:פועלים|דולקים|עובדים)"
        r"|תבדוק\s+(?:אם\s+)?נשאר\s+משהו\s+(?:פועל|דלוק|עובד)"
        r"|יש\s+(?:משהו|עוד\s+משהו).*(?:פועל|עובד|דלוק)"
        r"|מה\s+קורה\s+עם\s+(?:ה)?(?:מזגן|אור|תאורה|מכשיר|חיישן)"
        r"|האם\s+(?:ה)?(?:מזגן|אור|תאורה|מכשיר|חיישן)"
        r"\s+(?:עדיין\s+)?(?:פועל|עובד|דלוק|דולק)"
        r"|which\s+(?:devices|equipment|entities|lights)"
        r"\s+(?:are\s+)?(?:currently\s+)?(?:on|active|running)"
        r"|what\s+(?:devices|equipment|entities|lights)"
        r"\s+(?:are\s+)?(?:currently\s+)?(?:on|active|running)"
        r"|what\s+is\s+happening\s+in\s+(?:the\s+)?"
        r"(?:living\s+room|bedroom|kitchen|garage)"
        r"|are\s+there\s+any\s+(?:active|on|running)\s+devices"
        r"|did\s+i\s+leave\s+(?:anything|something)\s+on"
        r"|is\s+(?:the\s+)?(?:air\s*conditioner|ac|climate)"
        r"\s+(?:still\s+)?(?:on|running|working|active)"
        r"|המזגן\s+(?:עדיין\s+)?(?:פועל|עובד|דלוק|דולק))",
        text,
    )
    if general_active_request:
        return True

    entity_state_request = re.search(
        r"(?:מה\s+(?:מצב|מצבה)\s+(?:של|ה)"
        r"|מצב\s+(?:של|ה)"
        r"|what\s+is\s+(?:the\s+)?(?:state|status)\s+(?:of|for)"
        r"|is\s+(?:the\s+)?[a-zא-ת0-9_-]+(?:\s+\w+)?"
        r"\s+(?:on|off|running|working|active))",
        text,
    )
    if entity_state_request:
        return True

    return False


def looks_like_homeassistant_follow_up(
    query: str,
    prior_messages: Any,
) -> bool:
    """Detect a short explicit HA follow-up only when prior context is HA-related."""
    text = str(query or "").strip().lower()
    if not text:
        return False
    follow_up = re.search(
        r"^(?:ומה\b|מה\s+לגבי\b|ואיך\b|איך\s+ב|"
        r"what\s+about\b|how\s+about\b|and\s+what\s+about\b|"
        r"and\s+in\b|what\s+is\s+happening\s+with\b)",
        text,
    )
    if follow_up is None:
        return False

    prior_text = ""
    prior_content: list[str] = []
    if isinstance(prior_messages, (list, tuple)):
        for message in prior_messages[-6:]:
            if isinstance(message, dict):
                prior_content.append(
                    str(message.get("content", "") or "").lower()
                )
            else:
                prior_content.append(
                    str(
                        getattr(message, "content", "")
                        or getattr(message, "text", "")
                        or ""
                    ).lower()
                )
        prior_text = " ".join(prior_content)
    if not prior_text:
        return False
    prior_is_ha = any(
        marker in prior_text
        for marker in (
            "מזגן",
            "אור",
            "תאורה",
            "מכשיר",
            "מכשירים",
            "חיישן",
            "סלון",
            "מטבח",
            "חדר",
            "מוסך",
            "climate",
            "light",
            "switch",
            "sensor",
            "device",
            "entity",
            "home assistant",
        )
    )
    if not prior_is_ha:
        return False

    subject_markers = (
        "סלון",
        "living room",
        "מטבח",
        "kitchen",
        "חדר שינה",
        "bedroom",
        "מוסך",
        "garage",
        "מזנון",
        "מזגן",
        "air conditioner",
        "climate",
        "אור",
        "light",
        "תאורה",
        "נורה",
        "מכשיר",
        "device",
        "חיישן",
        "sensor",
        "טלוויזיה",
        "tv",
        "מפסק",
        "switch",
    )
    has_explicit_subject = any(marker in text for marker in subject_markers)
    if has_explicit_subject:
        return True

    deictic_markers = (
        "שם",
        "אותו",
        "אותה",
        "זה",
        "זאת",
        "it",
        "that",
        "there",
    )
    if not any(marker in text for marker in deictic_markers):
        return False

    subject_count = sum(
        1
        for marker in (
            "מזגן",
            "air conditioner",
            "climate",
            "אור",
            "light",
            "תאורה",
            "מכשיר",
            "device",
            "חיישן",
            "sensor",
            "טלוויזיה",
            "tv",
        )
        if marker in prior_text
    )
    return subject_count == 1


def infer_homeassistant_room(query: str) -> str:
    """Infer a single explicit room name from a natural-language follow-up."""
    text = str(query or "").strip().lower()
    room_markers = (
        ("סלון", ("סלון", "living room")),
        ("מטבח", ("מטבח", "kitchen")),
        ("חדר שינה", ("חדר שינה", "bedroom")),
        ("מוסך", ("מוסך", "garage")),
        ("מזנון", ("מזנון",)),
    )
    for room_name, markers in room_markers:
        if any(marker in text for marker in markers):
            return room_name
    return ""


def infer_homeassistant_read_domains(query: str) -> tuple[str, ...]:
    """Infer relevant HA entity domains without assuming an entity inventory."""
    text = str(query or "").strip().lower()
    domains: list[str] = []

    status_summary = bool(
        re.search(
            r"(?:/status\b|סיכום\s+מצב\s+הבית|מצב\s+הבית(?:\s+החכם)?"
            r"|status\s+(?:of\s+)?(?:the\s+)?(?:smart\s+)?home"
            r"|home\s+(?:status|overview))",
            text,
        )
    )
    if status_summary:
        return (
            "light",
            "switch",
            "climate",
            "cover",
            "fan",
            "media_player",
        )

    if any(marker in text for marker in ("light", "אור", "תאורה", "נורה")):
        domains.append("light")
    if any(marker in text for marker in ("climate", "מזגן", "thermostat", "טמפ")):
        domains.append("climate")
    if any(marker in text for marker in ("switch", "מפסק")):
        domains.append("switch")
    if any(marker in text for marker in ("cover", "תריס", "וילון")):
        domains.append("cover")
    if any(marker in text for marker in ("fan", "מאורר")):
        domains.append("fan")
    if any(
        marker in text
        for marker in (
            "media player",
            "tv",
            "television",
            "טלוויזיה",
            "רסיבר",
        )
    ):
        domains.append("media_player")
    if any(marker in text for marker in ("sensor", "חיישן")):
        domains.extend(("sensor", "binary_sensor"))
    if any(marker in text for marker in ("camera", "מצלמה")):
        domains.append("camera")
    if any(marker in text for marker in ("automation", "אוטומציה")):
        domains.append("automation")

    if not domains:
        domains = ["light", "switch", "climate", "cover", "fan", "media_player"]
    return tuple(dict.fromkeys(domains))


def parse_homeassistant_search_entities(content: Any) -> list[dict]:
    """Parse the live HA search result into entity dictionaries."""
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except (json.JSONDecodeError, TypeError):
            return []
    if not isinstance(content, dict):
        return []
    data = content.get("entities")
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def is_active_homeassistant_state(state: Any) -> bool:
    """Whether an HA state represents an active/on/open/running condition."""
    normalized = str(state or "").strip().lower()
    return normalized in _HA_ACTIVE_STATES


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

_KNOWN_HA_STATES = frozenset(
    {
        "on",
        "off",
        "open",
        "closed",
        "locked",
        "unlocked",
        "disarmed",
        "armed_home",
        "armed_away",
        "armed_night",
        "idle",
        "home",
        "not_home",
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
            arguments.get("name") or arguments.get("tool_name") or ""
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
    top_entity_id = str(arguments.get("entity_id", "")).strip()
    nested_entity_id = str(inner_args.get("entity_id", "")).strip()
    if top_entity_id and nested_entity_id and top_entity_id != nested_entity_id:
        return "top-level/nested entity_id mismatch"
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

    top_state = str(arguments.get("state", "")).strip().lower()
    nested_state = str(inner_args.get("state", "")).strip().lower()
    if top_state and nested_state and top_state != nested_state:
        return "top-level/nested state mismatch"

    top_domain = str(arguments.get("domain", "")).strip().lower()
    nested_domain = str(inner_args.get("domain", "")).strip().lower()
    if top_domain and nested_domain and top_domain != nested_domain:
        return "top-level/nested domain mismatch"
    top_service = str(arguments.get("service", "")).strip().lower()
    nested_service = str(inner_args.get("service", "")).strip().lower()
    if top_service and nested_service and top_service != nested_service:
        return "top-level/nested service mismatch"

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
    state_expectations = {
        "turn_on": "on",
        "turn_off": "off",
        "lock": "locked",
        "unlock": "unlocked",
        "alarm_disarm": "disarmed",
        "alarm_arm_home": "armed_home",
        "alarm_arm_away": "armed_away",
        "alarm_arm_night": "armed_night",
    }
    expected_state = state_expectations.get(service)
    explicit_state = nested_state or top_state
    if expected_state and explicit_state and explicit_state != expected_state:
        return "state does not match the requested HA service"
    return ""


def _validate_ha_read_arguments(
    tool_name: str,
    arguments: dict[str, Any],
    allowed_entity_ids: frozenset[str],
) -> str:
    """Require exact entity_id for read calls and apply the custom allowlist."""
    inner_name, inner_args = _unwrap_nested_arguments(arguments)
    top_entity_id = str(arguments.get("entity_id", "")).strip()
    nested_entity_id = str(inner_args.get("entity_id", "")).strip()
    if top_entity_id and nested_entity_id and top_entity_id != nested_entity_id:
        return "top-level/nested entity_id mismatch"
    top_state = str(arguments.get("state", "")).strip().lower()
    nested_state = str(inner_args.get("state", "")).strip().lower()
    if top_state and nested_state and top_state != nested_state:
        return "top-level/nested state mismatch"
    top_domain = str(arguments.get("domain", "")).strip().lower()
    nested_domain = str(inner_args.get("domain", "")).strip().lower()
    if top_domain and nested_domain and top_domain != nested_domain:
        return "top-level/nested domain mismatch"
    top_service = str(arguments.get("service", "")).strip().lower()
    nested_service = str(inner_args.get("service", "")).strip().lower()
    if top_service and nested_service and top_service != nested_service:
        return "top-level/nested service mismatch"
    entity_id = nested_entity_id or top_entity_id
    if not entity_id:
        return "missing exact entity_id"
    if entity_id not in allowed_entity_ids:
        return f"entity_id is not in the centralized allowlist: {entity_id}"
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
            "payload_sha256:" + hashlib.sha256(compact.encode("utf-8")).hexdigest()[:16]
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
        self._requester_context.requester_id = str(requester_id or "").strip()

    def __call__(
        self,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> bool | ToolResult:
        if tool_name not in self.tool_names:
            return True
        explicit_requester = str(
            getattr(
                self._requester_context,
                "requester_id",
                "",
            )
            or ""
        ).strip()
        try:
            from openjarvis.tools.request_context import (
                get_requester_id,
                is_shared_personal_principal,
                is_synthetic_principal,
            )

            context_requester = get_requester_id()
        except Exception:
            context_requester = ""
        requester_id = explicit_requester or context_requester
        if not requester_id:
            return ToolResult(
                tool_name=tool_name,
                success=False,
                content="Missing requester identity.",
            )
        if is_shared_personal_principal(requester_id) or is_synthetic_principal(
            requester_id
        ):
            return ToolResult(
                tool_name=tool_name,
                success=False,
                content=(
                    "Shared and synthetic principals cannot execute "
                    "Home Assistant tools."
                ),
            )

        inner_name, inner_args = _unwrap_nested_arguments(arguments)
        risk = classify_homeassistant_tool(tool_name)
        if risk == "read":
            validation_error = _validate_ha_read_arguments(
                tool_name,
                arguments,
                self.allowed_entity_ids,
            )
        else:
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
                    "allowed_entity_ids": sorted(self.allowed_entity_ids),
                },
                permission_key=permission_key,
                tier=TIER_HIGH,
                requester_id=requester_id,
            )

        return ToolResult(
            tool_name=tool_name,
            success=False,
            content=(f"פעולה רגישה ממתינה לאישור [{action.id}]. הפעולה לא בוצעה."),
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
    candidates: list[str] = []

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            for key in ("entity_id", "verified_entity_id"):
                item = value.get(key)
                if item is not None:
                    normalized = str(item).strip()
                    if normalized:
                        candidates.append(normalized)
            for nested_key in (
                "data",
                "result",
                "entity",
                "state",
                "attributes",
            ):
                if nested_key in value:
                    visit(value.get(nested_key))
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(payload)
    if not candidates:
        return ""
    unique = {candidate for candidate in candidates}
    if len(unique) != 1:
        return ""
    return next(iter(unique))


def _payload_state(payload: Any) -> str:
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (json.JSONDecodeError, TypeError):
            return ""
    if not isinstance(payload, dict):
        return ""
    candidates: list[str] = []

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            for key in ("state", "verified_state"):
                item = value.get(key)
                if item is not None:
                    raw = str(item)
                    normalized = raw.strip()
                    if (
                        normalized
                        and normalized == raw
                        and normalized == normalized.lower()
                        and normalized in _KNOWN_HA_STATES
                    ):
                        candidates.append(normalized)
            for nested_key in (
                "data",
                "result",
                "entity",
                "attributes",
            ):
                if nested_key in value:
                    visit(value.get(nested_key))
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(payload)
    if not candidates:
        return ""
    unique = {candidate.strip() for candidate in candidates}
    if len(unique) != 1:
        return ""
    return next(iter(unique))


def execute_homeassistant_action(
    action: Any,
    homeassistant_tools: Iterable[Any],
    allowed_entity_ids: Iterable[str] | None = None,
) -> Tuple[bool, str]:
    """Execute an approved pending action through its HA MCP adapter."""
    payload = getattr(action, "payload", {}) or {}
    tool_name = payload.get("tool_name", "")
    tool_arguments = payload.get("tool_arguments", {})
    if not isinstance(tool_arguments, dict):
        return False, "Invalid Home Assistant action arguments"

    effective_allowlist: Iterable[str] = (
        allowed_entity_ids
        if allowed_entity_ids is not None
        else payload.get("allowed_entity_ids") or _DEFAULT_ALLOWED_HA_ENTITY_IDS
    )
    effective_allowlist = frozenset(
        str(entity_id).strip()
        for entity_id in effective_allowlist
        if str(entity_id).strip()
    )
    validation_error = _validate_ha_write_arguments(
        tool_name,
        tool_arguments,
        effective_allowlist,
    )
    if validation_error:
        return False, f"פעולת בית חכם נדחתה: {validation_error}"

    for tool in homeassistant_tools:
        if tool.spec.name == tool_name:
            try:
                write_timeout = float(
                    getattr(tool.spec, "timeout_seconds", 30.0) or 30.0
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
                write_payload: Any = result.content
                if isinstance(write_payload, str):
                    try:
                        write_payload = json.loads(write_payload)
                    except (json.JSONDecodeError, TypeError):
                        write_payload = None
                if not isinstance(write_payload, dict):
                    return (
                        False,
                        "לא התקבל payload מאומת מהפעולה",
                    )
                if isinstance(write_payload, dict):
                    returned_write_entity = _payload_entity_id(write_payload)
                    if not returned_write_entity:
                        return (
                            False,
                            "לא התקבל מזהה ישות מאומת מהפעולה",
                        )
                    if returned_write_entity != entity_id:
                        return (
                            False,
                            "לא אומת שהפעולה בוצעה על ישות המבוקשת",
                        )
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
                if expected and isinstance(write_payload, dict):
                    write_state = _payload_state(write_payload)
                    if not write_state:
                        return (
                            False,
                            "לא התקבל מצב מאומת מהפעולה",
                        )
                    if write_state != expected:
                        return (
                            False,
                            "לא אומת מצב המכשיר שהוחזר מהפעולה",
                        )
                if expected and entity_id:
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
                        getattr(read_proxy.spec, "timeout_seconds", 30.0) or 30.0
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
                        if not returned_entity_id or returned_entity_id != entity_id:
                            return (
                                False,
                                "לא אומת שהמצב שייך לישות המבוקשת",
                            )
                        state = _payload_state(read_payload)
                        if not state:
                            return (
                                False,
                                "לא התקבל מצב מאומת מהמערכת",
                            )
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


_HA_DOMAIN_LABELS = (
    ("light", "💡 תאורה", "Lights"),
    ("climate", "❄️ מיזוג וחימום", "Climate"),
    ("media_player", "📺 מדיה", "Media"),
    ("fan", "🌀 מאווררים", "Fans"),
    ("cover", "🪟 תריסים ופתחים", "Covers"),
    ("switch", "🔌 מתגים ושקעים", "Switches"),
)

_HA_STATE_LABELS_HE = {
    "on": "דולק",
    "heat": "חימום",
    "cool": "קירור",
    "heat_cool": "חימום/קירור",
    "auto": "אוטומטי",
    "dry": "ייבוש",
    "fan_only": "מאוורר",
    "open": "פתוח",
    "opening": "נפתח",
    "playing": "מנגן",
    "paused": "מושהה",
    "off": "כבוי",
    "standby": "המתנה",
    "idle": "ממתין",
}

_HA_GROUP_LIMIT = 8


def _ha_entity_domain(item: dict) -> str:
    domain = str(item.get("domain") or "").strip().lower()
    if domain:
        return domain
    return str(item.get("entity_id") or "").split(".", 1)[0].lower()


def _ha_entity_name(item: dict) -> str:
    return str(item.get("friendly_name") or item.get("entity_id") or "").strip()


def format_homeassistant_active_summary(
    active: list[dict],
    unavailable: list[dict],
    *,
    hebrew: bool,
    idle_media: list[dict] | None = None,
) -> str:
    """Render live active HA entities as a short, grouped, readable reply.

    ``idle_media`` lists media players (e.g. the TV) that are off, so they are
    reported with their state instead of silently disappearing.
    """
    idle_media = idle_media or []
    shown = [*active, *idle_media]
    if not shown:
        text = (
            "לא נמצאו מכשירים דולקים או פועלים כרגע."
            if hebrew
            else "No active or on devices were found."
        )
    else:
        known = {domain for domain, _, _ in _HA_DOMAIN_LABELS}
        groups: list[tuple[str, list[dict]]] = []
        for domain, he_label, en_label in _HA_DOMAIN_LABELS:
            items = [i for i in shown if _ha_entity_domain(i) == domain]
            if items:
                groups.append((he_label if hebrew else en_label, items))
        other = [i for i in shown if _ha_entity_domain(i) not in known]
        if other:
            groups.append(("➕ אחרים" if hebrew else "Other", other))

        if active:
            header = "כרגע פועל בבית:" if hebrew else "Currently active at home:"
        else:
            header = (
                "לא נמצאו מכשירים דולקים כרגע. מצב המדיה:"
                if hebrew
                else "No devices are on right now. Media status:"
            )
        lines = [header]
        for label, items in groups:
            names = []
            for item in items[:_HA_GROUP_LIMIT]:
                name = _ha_entity_name(item)
                state = str(item.get("state") or "").strip().lower()
                if hebrew and state not in {"", "on"}:
                    state = _HA_STATE_LABELS_HE.get(state, state)
                    name = f"{name} ({state})"
                elif not hebrew and state not in {"", "on"}:
                    name = f"{name} ({state})"
                if name:
                    names.append(name)
            extra = len(items) - _HA_GROUP_LIMIT
            if extra > 0:
                names.append(f"ועוד {extra}" if hebrew else f"and {extra} more")
            lines.append(f"\n{label} ({len(items)}): " + ", ".join(names))
        text = "\n".join(lines)

    names = [n for n in (_ha_entity_name(i) for i in unavailable) if n]
    if names:
        shown = ", ".join(names[:5])
        more = len(names) - 5
        if more > 0:
            shown += f" +{more}"
        text += (
            f"\n\n⚠️ לא ניתן לאמת כרגע: {shown}"
            if hebrew
            else f"\n\n⚠️ Could not verify: {shown}"
        )
    return text


_HA_IDLE_MEDIA_STATES = frozenset({"off", "standby", "idle"})


def idle_homeassistant_media(entities: list[dict]) -> list[dict]:
    """Media players (TV, receiver) that exist but are currently not playing."""
    return [
        item
        for item in entities
        if _ha_entity_domain(item) == "media_player"
        and str(item.get("state") or "").strip().lower() in _HA_IDLE_MEDIA_STATES
    ]


def filter_homeassistant_appliances(entities: list[dict]) -> list[dict]:
    """Drop device-configuration switches that are not placed in any area.

    Camera/hub option toggles are exposed as ``switch`` entities with no area,
    while real appliances (plugs, LED strips) are assigned to a room. Records
    without an ``area`` key are kept, since the area is simply unknown.
    """
    return [
        item
        for item in entities
        if not (
            _ha_entity_domain(item) == "switch"
            and "area" in item
            and not str(item.get("area") or "").strip()
        )
    ]


def homeassistant_entity_in_room(item: dict, room: str) -> bool:
    """Whether an entity's name or assigned area matches the requested room."""
    needle = str(room or "").strip().lower()
    if not needle:
        return True
    haystack = " ".join(
        str(item.get(key) or "")
        for key in ("friendly_name", "entity_id", "area")
    ).lower()
    return needle in haystack
