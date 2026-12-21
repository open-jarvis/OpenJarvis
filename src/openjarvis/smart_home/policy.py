"""Safety policy for Home Assistant MCP tools."""

from __future__ import annotations

import atexit
import concurrent.futures
import contextvars
import hashlib
import json
import re
import threading
import time
from typing import Any, Iterable, Optional, Tuple

from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import _BoundedToolRunner
from openjarvis.tools.approval_store import (
    EXECUTION_LEASE_SECONDS,
    TIER_HIGH,
    TIER_MEDIUM,
    TIER_TRIVIAL,
    ApprovalStore,
)
from openjarvis.tools.proactive_tools import get_store

_HA_SERVER_NAMES = frozenset(
    {"homeassistant", "home_assistant", "home-assistant", "ha", "ha-mcp", "hass"}
)

# Process-wide HA calls use a bounded daemon pool so repeated timed-out external
# operations cannot create a fresh, unbounded thread set.  This is separate
# from the general ToolExecutor pool so a stuck HA call cannot starve ordinary
# tools or vice versa.
_MAX_HA_TOOL_WORKERS = 4
_MAX_PENDING_HA_TOOL_CALLS = 8
_HA_TOOL_RUNNER = _BoundedToolRunner(
    max_workers=_MAX_HA_TOOL_WORKERS,
    max_pending=_MAX_PENDING_HA_TOOL_CALLS,
    thread_name_prefix="openjarvis-ha-tool",
)
atexit.register(_HA_TOOL_RUNNER.shutdown)


def _looks_like_homeassistant_tool(tool: Any) -> bool:
    name = str(getattr(getattr(tool, "spec", None), "name", "")).lower()
    return name.startswith(("ha_", "hass"))


def mark_homeassistant_tools(
    tools: Iterable[Any],
    server_name: str,
    server_url: str = "",
    server_type: str = "",
    server_config: Any = None,
) -> list[Any]:
    """Mark Home Assistant MCP tools so every executor applies the HA policy.

    A tool is marked when it comes from a Home Assistant server *or* carries the
    ``ha_``/``hass`` tool-name signature, so a renamed server entry cannot
    leave HA writes unguarded. This function never raises.
    """
    marked = list(tools)
    config = server_config if isinstance(server_config, dict) else {}
    server_name_normalized = str(server_name).strip().lower()
    server_type_normalized = (
        str(server_type or config.get("type") or config.get("server_type") or "")
        .strip()
        .lower()
    )
    server_url_normalized = str(server_url or config.get("url") or "").strip().lower()
    server_is_ha = (
        server_name_normalized in _HA_SERVER_NAMES
        or server_type_normalized in _HA_SERVER_NAMES
        or bool(config.get("homeassistant"))
        or bool(config.get("ha"))
        or "/api/mcp" in server_url_normalized
    )
    for tool in marked:
        try:
            if not (server_is_ha or _looks_like_homeassistant_tool(tool)):
                continue
            metadata = tool.spec.metadata
            metadata["mcp_server"] = str(server_name)
            metadata["homeassistant"] = True
        except Exception:
            continue
    return marked


def is_homeassistant_tool(tool: Any) -> bool:
    """Return whether a tool is a Home Assistant MCP tool.

    True for a tagged tool and also for one carrying the ``ha_``/``hass`` name
    signature, so a discovery path that forgot to tag it cannot leave Home
    Assistant writes unguarded.
    """
    metadata = getattr(getattr(tool, "spec", None), "metadata", None) or {}
    return bool(metadata.get("homeassistant")) or _looks_like_homeassistant_tool(tool)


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
        r"|/lights\b"
        r"|/climate\b"
        r"|/security\b"
        r"|/home\b"
        r"|מה\s+(?:ה)?טמפרטורה"
        r"|כמה\s+(?:מעלות|טמפרטורה)"
        r"|מצבי\s+הנורות"
        r"|מצבי\s+המזגנים"
        r"|what\s+(?:is\s+)?(?:the\s+)?(?:temperature|degrees)"
        r"|what(?:'s|\s+is)\s+(?:the\s+)?temperature"
        r"|(?:סיכום\s+)?מצב\s+הבית(?:\s+החכם)?"
        r"|status\s+(?:of\s+)?(?:the\s+)?(?:smart\s+)?home"
        r"|home\s+(?:status|overview)"
        r"|מצבי\s+הנורות\s+והמפסקים\s+הדומיננטיים"
        r"|מצבי\s+המזגנים\s+והטמפרטורות"
        r"|מצב\s+אזעקת\s+הבית"
        r"|מנעולים\s+אם\s+קיימים"
        r"|דלתות\s+וחיישני\s+תנועה"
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
        r"and\s+in\b|what\s+is\s+happening\s+with\b|"
        r"what\s+is\s+it\b|is\s+it\b|are\s+they\b|what\s+about\s+it\b|"
        r"this\b|that\b|the\s+previous\b|previous\b|"
        r"זה\b|זאת\b|הקודם\b|הקודמת\b|אותו\b|אותה\b)",
        text,
    )
    if follow_up is None:
        return False

    prior_text = ""
    prior_content: list[str] = []
    if isinstance(prior_messages, (list, tuple)):
        for message in prior_messages[-6:]:
            if isinstance(message, dict):
                prior_content.append(str(message.get("content", "") or "").lower())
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
        "אותם",
        "אותן",
        "זה",
        "זאת",
        "הוא",
        "היא",
        "הם",
        "הן",
        "שניהם",
        "it",
        "that",
        "this",
        "they",
        "there",
    )
    if not any(marker in text for marker in deictic_markers):
        return False

    subject_count = sum(
        1
        for markers in (
            ("מזגן", "air conditioner", "climate", "thermostat"),
            ("אור", "light", "תאורה"),
            ("מכשיר", "device"),
            ("חיישן", "sensor"),
            ("טלוויזיה", "tv"),
        )
        if any(marker in prior_text for marker in markers)
    )
    if subject_count == 1:
        return True
    if subject_count > 1 and any(marker in text for marker in deictic_markers):
        return True
    return False


def resolve_homeassistant_follow_up_context(
    query: str,
    prior_messages: Any,
) -> dict[str, Any]:
    """Resolve a short HA follow-up against the latest HA conversation context.

    Returns only unambiguous server-derived context. If two or more entity IDs
    appear in prior context, the resolver leaves entity resolution empty instead
    of guessing.
    """
    text = str(query or "").strip()
    prior_content: list[str] = []
    if isinstance(prior_messages, (list, tuple)):
        for message in prior_messages[-6:]:
            if isinstance(message, dict):
                prior_content.append(str(message.get("content", "") or "").lower())
            else:
                prior_content.append(
                    str(
                        getattr(message, "content", "")
                        or getattr(message, "text", "")
                        or ""
                    ).lower()
                )
    prior_text = " ".join(prior_content)

    entity_ids: list[str] = []
    if prior_text:
        entity_pattern = re.compile(
            r"\b(?:light|switch|climate|sensor|binary_sensor|automation|"
            r"cover|fan|media_player|alarm_control_panel|lock)\."
            r"[a-zA-Z0-9_-]+\b"
        )
        seen: set[str] = set()
        for match in entity_pattern.finditer(prior_text):
            entity_id = match.group(0).strip()
            if entity_id and entity_id not in seen:
                seen.add(entity_id)
                entity_ids.append(entity_id)

    room = infer_homeassistant_room(prior_text) if prior_text else ""
    domains = infer_homeassistant_read_domains(prior_text) if prior_text else tuple()

    prior_room = room
    current_room = infer_homeassistant_room(text)
    if current_room:
        room = current_room
        if prior_room and current_room != prior_room:
            entity_ids = []

    explicit_domains: set[str] = set()
    lowered = text.lower()
    if any(marker in lowered for marker in ("climate", "מזגן", "thermostat")):
        explicit_domains.add("climate")
    if any(marker in lowered for marker in ("light", "אור", "תאורה", "נורה")):
        explicit_domains.add("light")
    if any(marker in lowered for marker in ("switch", "מפסק")):
        explicit_domains.add("switch")
    if any(marker in lowered for marker in ("sensor", "חיישן")):
        explicit_domains.add("sensor")
    if any(marker in lowered for marker in ("tv", "טלוויזיה", "media player")):
        explicit_domains.add("media_player")
    if explicit_domains and domains:
        if explicit_domains.isdisjoint(set(domains)):
            entity_ids = []

    return {
        "entity_ids": entity_ids,
        "unique_entity_id": entity_ids[0] if len(entity_ids) == 1 else "",
        "room": room,
        "domains": domains,
        "ambiguous": len(entity_ids) > 1,
        "pronoun": bool(
            re.search(
                r"(?i)\b(?:it|that|this|the previous(?: one)?|previous)\b",
                text,
            )
            or re.search(
                r"(?:\bזה\b|\bזאת\b|\bאותו\b|\bאותה\b|\bהקודם\b|\bהקודמת\b)",
                text,
            )
        ),
    }


def is_temperature_query(query: str) -> bool:
    """Return whether the query asks for temperatures in climate entities."""
    text = str(query or "").strip().lower()
    return bool(
        re.search(
            r"(?:מה\s+(?:ה)?טמפרטורה"
            r"|כמה\s+(?:מעלות|טמפרטורה)"
            r"|טמפרטורה\s+(?:של|ב|במ|בב)"
            r"|what\s+(?:is\s+)?(?:the\s+)?(?:temperature|degrees)"
            r"|what(?:'s|\s+is)\s+(?:the\s+)?temperature"
            r"|how\s+(?:hot|cold|warm)\s+is)",
            text,
        )
    )


def infer_homeassistant_room(query: str) -> str:
    """Infer a single explicit room name from a natural-language follow-up."""
    text = str(query or "").strip().lower()
    room_markers = (
        (
            "סלון",
            ("סלון", "living room", "living-room", "livingroom", "living_room"),
        ),
        ("ממד", ("ממד",)),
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

    if is_temperature_query(text):
        return ("climate",)
    if re.search(r"(?:^|\s)/lights\b", text) or (
        "נורות" in text and ("מפסקים" in text or "תאורה" in text)
    ):
        return ("light", "switch")
    if re.search(r"(?:^|\s)/climate\b", text) or (
        "מזגנים" in text and ("טמפרטורות" in text or "מצבי" in text)
    ):
        return ("climate",)
    if re.search(r"(?:^|\s)/security\b", text) or (
        "אזעקת הבית" in text
        or "מנעולים" in text
        or "דלתות" in text
        or "חיישני תנועה" in text
    ):
        return (
            "alarm_control_panel",
            "lock",
            "binary_sensor",
            "sensor",
            "camera",
        )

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
        "armed_vacation",
        "idle",
        "home",
        "not_home",
        "opening",
        "closing",
        "locking",
        "unlocking",
        "jammed",
        "arming",
        "disarming",
        "pending",
        "triggered",
        "playing",
        "paused",
        "standby",
        "buffering",
        "heat",
        "cool",
        "heat_cool",
        "auto",
        "dry",
        "fan_only",
    }
)
# A device that is still moving: the readback keeps polling instead of calling
# the state a mismatch, and a write answer carrying one is not yet a verdict.
_TRANSITIONAL_HA_STATES = frozenset(
    {"opening", "closing", "locking", "unlocking", "arming", "disarming", "pending"}
)


def classify_homeassistant_tool(tool_name: str) -> str:
    """Classify an HA tool as read-only, normal mutating, or sensitive."""
    compact = re.sub(r"[^a-z0-9]", "", str(tool_name).lower())

    # Exact proxy names remain stable even if future read/write names share
    # a common prefix. Unknown names fail closed rather than becoming reads.
    if compact in {
        "hacallreadtool",
        "hagetstate",
        "hassgetstate",
        "hasearch",
        "hagetoverview",
        "hassgetoverview",
        "hasssearch",
        "homeassistantgetlivecontext",
        "hassgetlivecontext",
        "getlivecontext",
    }:
        return "read"
    if compact == "hacallwritetool":
        return "normal"
    if compact == "hacalldeletetool":
        return "sensitive"

    if any(pattern in compact for pattern in _SENSITIVE_PATTERNS):
        return "sensitive"
    if any(pattern in compact for pattern in _NORMAL_MUTATING_PATTERNS):
        return "normal"
    if any(pattern in compact for pattern in _READ_PATTERNS):
        return "read"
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
    current = arguments
    for _ in range(4):
        nested = current.get("arguments")
        if nested is None:
            nested = current.get("tool_arguments")
        if isinstance(nested, str):
            stripped = nested.strip()
            if stripped.startswith("{") or stripped.startswith("["):
                try:
                    parsed = json.loads(stripped)
                except Exception:
                    parsed = None
                if isinstance(parsed, dict):
                    nested = parsed
        if not isinstance(nested, dict):
            break
        name = str(current.get("name") or current.get("tool_name") or "").strip()
        if name:
            inner_name = name
        inner_args = nested
        current = nested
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


HA_TIER_T1 = "T1"  # reversible, configured device: immediate + verified
HA_TIER_T2 = "T2"  # reversible with side effects: human approval
HA_TIER_T3 = "T3"  # sensitive (locks, alarms, config): human approval

AC_MIN_TEMP_C = 18.0
AC_MAX_TEMP_C = 28.0
HA_T2_APPROVAL_TTL_MINUTES = 15
HA_T3_APPROVAL_TTL_MINUTES = 10

_ENTITY_ID_RE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
_GROUP_TARGET_KEYS = ("area_id", "device_id", "floor_id", "label_id")
_TARGET_LIKE_KEYS = ("target", "entity_ids", "entities", "entity")
# T1 (immediate, verified) is limited to these reversible services on
# allowlisted entities; every other service/domain needs human approval.
_T1_SERVICES: dict[str, frozenset[str]] = {
    "light": frozenset({"turn_on", "turn_off"}),
    "switch": frozenset({"turn_on", "turn_off"}),
    "climate": frozenset(
        {"turn_on", "turn_off", "set_temperature", "set_hvac_mode", "set_fan_mode"}
    ),
}
_T3_DOMAINS = frozenset({"lock", "alarm_control_panel", "automation", "script"})
_T3_SERVICE_MARKERS = (
    "unlock",
    "disarm",
    "lock",
    "alarm",
    "delete",
    "remove",
    "restore",
    "backup",
)
_HVAC_MODES = frozenset({"off", "heat", "cool", "heat_cool", "auto", "dry", "fan_only"})


def _service_data(inner_args: dict[str, Any]) -> dict[str, Any]:
    """Merge top-level service fields with the nested ``data`` object."""
    merged = {k: v for k, v in inner_args.items() if k != "data"}
    data = inner_args.get("data")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except (json.JSONDecodeError, TypeError):
            data = None
    if isinstance(data, dict):
        merged.update(data)
    return merged


def _as_celsius(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _validate_climate_arguments(service: str, inner_args: dict[str, Any]) -> str:
    """Enforce the approved 18–28°C range and known HVAC modes."""
    data = _service_data(inner_args)
    temperature_keys = (
        "temperature",
        "target_temp_low",
        "target_temp_high",
    )
    for key in temperature_keys:
        if key not in data:
            continue
        value = data.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return f"{key} is not a number"
        number = _as_celsius(value)
        if number is None:
            return f"{key} is not a number"
        if not AC_MIN_TEMP_C <= number <= AC_MAX_TEMP_C:
            return (
                f"טמפרטורה מחוץ לטווח המותר ({AC_MIN_TEMP_C:.0f}–{AC_MAX_TEMP_C:.0f}°C)"
            )
    low = data.get("target_temp_low")
    high = data.get("target_temp_high")
    if low not in (None, "") and high not in (None, ""):
        low_number = _as_celsius(low)
        high_number = _as_celsius(high)
        if (
            isinstance(low, bool)
            or isinstance(high, bool)
            or not isinstance(low, (int, float))
            or not isinstance(high, (int, float))
            or low_number is None
            or high_number is None
        ):
            return "target_temp_low/high must be numeric"
        if low_number > high_number:
            return "target_temp_low cannot exceed target_temp_high"
    if service == "set_temperature":
        keys = ("temperature", "target_temp_low", "target_temp_high")
        provided = [k for k in keys if data.get(k) not in (None, "")]
        if not provided:
            return "set_temperature requires a temperature value"
        for key in provided:
            number = _as_celsius(data.get(key))
            if number is None:
                return f"{key} is not a number"
            if not AC_MIN_TEMP_C <= number <= AC_MAX_TEMP_C:
                return (
                    f"טמפרטורה מחוץ לטווח המותר "
                    f"({AC_MIN_TEMP_C:.0f}–{AC_MAX_TEMP_C:.0f}°C)"
                )
    if service in {"set_temperature", "set_hvac_mode"}:
        mode = str(data.get("hvac_mode", "")).strip().lower()
        if service == "set_hvac_mode" and not mode:
            return "set_hvac_mode requires hvac_mode"
        if mode and mode not in _HVAC_MODES:
            return f"unsupported hvac_mode: {mode}"
    return ""


def _validate_ha_write_arguments(
    tool_name: str,
    arguments: dict[str, Any],
    allowed_entity_ids: frozenset[str] | None = None,
) -> str:
    """Structural validation of one Home Assistant write.

    ``allowed_entity_ids`` is accepted for backward compatibility; entity
    membership decides the approval tier (see ``classify_ha_write_tier``) and
    no longer rejects a call outright.
    """
    inner_name, inner_args = _unwrap_nested_arguments(arguments)
    raw_top = arguments.get("entity_id", "")
    raw_nested = inner_args.get("entity_id", "")
    for raw in (raw_top, raw_nested):
        if raw not in (None, "") and not isinstance(raw, str):
            return "entity_id must be a single exact entity"
    top_entity_id = str(raw_top or "").strip()
    nested_entity_id = str(raw_nested or "").strip()
    if top_entity_id and nested_entity_id and top_entity_id != nested_entity_id:
        return "top-level/nested entity_id mismatch"
    entity_id = nested_entity_id
    if entity_id and not _ENTITY_ID_RE.match(entity_id):
        return f"entity_id must name exactly one entity: {entity_id}"
    if entity_id:
        for scope in (arguments, inner_args, _service_data(inner_args)):
            if any(
                scope.get(key) not in (None, "", [], {})
                for key in _GROUP_TARGET_KEYS + _TARGET_LIKE_KEYS
            ):
                return "group targets (area/device/label) are not allowed"
        data = inner_args.get("data")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except (json.JSONDecodeError, TypeError):
                return "service data must be an object"
        if isinstance(data, dict):
            if str(data.get("entity_id", entity_id) or entity_id).strip() != entity_id:
                return "service data names a different entity"
            for key, value in data.items():
                if key in inner_args and key != "data" and inner_args[key] != value:
                    return f"conflicting values for {key}"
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
    if entity_domain == "climate":
        climate_error = _validate_climate_arguments(service, inner_args)
        if climate_error:
            return climate_error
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
    allowed_entity_ids: frozenset[str] | None = None,
) -> str:
    """Reads are allowed for any entity; only reject inconsistent arguments."""
    inner_name, inner_args = _unwrap_nested_arguments(arguments)
    candidate_name = inner_name or tool_name
    if classify_homeassistant_tool(candidate_name) != "read":
        return "read tool wraps a mutating or sensitive action"

    action_keys = {"action", "operation", "method", "service"}

    def _inspect_nested(value: Any, depth: int = 0) -> str:
        if depth > 6:
            return "read payload nesting exceeds validation depth"
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("{") or stripped.startswith("["):
                try:
                    parsed = json.loads(stripped)
                except (json.JSONDecodeError, TypeError):
                    parsed = None
                if parsed is not None:
                    return _inspect_nested(parsed, depth + 1)
            return ""
        if isinstance(value, list):
            for item in value:
                error = _inspect_nested(item, depth + 1)
                if error:
                    return error
            return ""
        if not isinstance(value, dict):
            return ""
        for key, item in value.items():
            key_text = str(key or "").strip().lower()
            if key_text in action_keys:
                action_text = str(item or "").strip()
                if action_text and classify_homeassistant_tool(action_text) != "read":
                    return f"read payload contains mutating or sensitive {key_text}"
            if key_text in {"name", "tool_name"}:
                tool_text = str(item or "").strip()
                if tool_text and classify_homeassistant_tool(tool_text) != "read":
                    return "read payload wraps a mutating or sensitive tool"
            error = _inspect_nested(item, depth + 1)
            if error:
                return error
        return ""

    nested_error = _inspect_nested(arguments)
    if nested_error:
        return nested_error
    for key in ("action", "operation", "method", "service"):
        value = str(arguments.get(key) or inner_args.get(key) or "").strip()
        if value and classify_homeassistant_tool(value) != "read":
            return f"read tool contains mutating or sensitive {key}"
    for key in ("entity_id", "state", "domain", "service"):
        top = str(arguments.get(key, "") or "").strip().lower()
        nested = str(inner_args.get(key, "") or "").strip().lower()
        if top and nested and top != nested:
            return f"top-level/nested {key} mismatch"
    return ""


def classify_ha_write_tier(
    entity_id: str,
    service: str,
    allowed_entity_ids: frozenset[str],
) -> str:
    """Approval tier for one exact-entity write.

    T1 (immediate, verified): reversible light/switch/climate in the configured
    allowlist. T3 (approval, short TTL): locks, alarms, automations/scripts and
    destructive services. Everything else is T2 (approval).
    """
    domain = entity_id.split(".", 1)[0].strip().lower()
    service = str(service or "").strip().lower()
    if domain in _T3_DOMAINS or any(m in service for m in _T3_SERVICE_MARKERS):
        return HA_TIER_T3
    if entity_id in allowed_entity_ids and service in _T1_SERVICES.get(
        domain, frozenset()
    ):
        return HA_TIER_T1
    return HA_TIER_T2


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


_DESCRIPTION_FIELDS = (
    # The service and its target come first so a long model-controlled field
    # can never push them out of the visible part of an approval prompt.
    "service",
    "domain",
    "entity_id",
    "area_id",
    "device_id",
    "room",
    "location",
    "action",
)
_DESCRIPTION_FIELD_LIMIT = 48
_DESCRIPTION_PAYLOAD_LIMIT = 160
# Keeps letters (any script), digits, spaces and a few separators; everything
# else -- Markdown/HTML markup, brackets, quotes, control characters -- is
# dropped, so model-controlled text cannot add links or emphasis to a prompt.
_DESCRIPTION_STRIP_RE = re.compile(r"[^\w\s.:/,=-]")


def _clean_description_text(value: Any, limit: int) -> str:
    text = _DESCRIPTION_STRIP_RE.sub("", str(value))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _safe_description(
    tool_name: str,
    arguments: dict[str, Any],
    tier: str = HA_TIER_T3,
) -> str:
    inner_name, inner_args = _unwrap_nested_arguments(arguments)

    display_name = _clean_description_text(
        inner_name or tool_name, _DESCRIPTION_FIELD_LIMIT
    )
    targets = []
    for key in _DESCRIPTION_FIELDS:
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
                cleaned = _clean_description_text(
                    sanitized_value, _DESCRIPTION_FIELD_LIMIT
                )
                if cleaned:
                    targets.append(f"{key}={cleaned}")
    payload_text = ""
    if inner_args:
        payload_text = _clean_description_text(
            json.dumps(
                _sanitize_sensitive_value(inner_args),
                sort_keys=True,
                ensure_ascii=False,
            ),
            _DESCRIPTION_PAYLOAD_LIMIT,
        )
    suffix_parts = targets
    if payload_text:
        suffix_parts.append(f"payload={payload_text}")
    suffix = f" ({', '.join(suffix_parts)})" if suffix_parts else ""
    label = (
        "פעולת בית חכם רגישה" if tier == HA_TIER_T3 else "פעולת בית חכם הדורשת אישור"
    )
    return f"{label}: {display_name}{suffix}"


# Process-wide policy consulted by every ToolExecutor for Home Assistant tools,
# so no agent/REST/MCP route can reach a write without the same decision.
_ACTIVE_POLICY: Optional["SmartHomeToolPolicy"] = None
_ACTIVE_POLICY_LOCK = threading.Lock()


def set_active_policy(policy: Optional["SmartHomeToolPolicy"]) -> None:
    global _ACTIVE_POLICY
    with _ACTIVE_POLICY_LOCK:
        _ACTIVE_POLICY = policy


def get_active_policy() -> "SmartHomeToolPolicy":
    global _ACTIVE_POLICY
    with _ACTIVE_POLICY_LOCK:
        if _ACTIVE_POLICY is None:
            _ACTIVE_POLICY = SmartHomeToolPolicy(())
        return _ACTIVE_POLICY


def guard_homeassistant_call(
    tool_name: str,
    arguments: dict[str, Any],
    requester_id: str,
) -> Optional[ToolResult]:
    """Return a denial/pending result, or ``None`` when the call may run."""
    try:
        decision = get_active_policy().evaluate(tool_name, arguments, requester_id)
    except Exception:
        return ToolResult(
            tool_name=tool_name,
            success=False,
            content="פעולת בית חכם נדחתה: בדיקת המדיניות נכשלה.",
        )
    if decision is True:
        return None
    if isinstance(decision, ToolResult):
        return decision
    return ToolResult(
        tool_name=tool_name,
        success=False,
        content="פעולת בית חכם נדחתה על־ידי המדיניות.",
    )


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
                is_request_context_active,
            )

            context_requester = get_requester_id()
            live_context_active = is_request_context_active()
        except Exception:
            context_requester = ""
            live_context_active = False
        if live_context_active and not context_requester:
            return ToolResult(
                tool_name=tool_name,
                success=False,
                content="Missing live requester identity.",
            )
        if (
            live_context_active
            and explicit_requester
            and context_requester
            and explicit_requester != context_requester
        ):
            return ToolResult(
                tool_name=tool_name,
                success=False,
                content="Requester identity conflicts with the live request context.",
            )
        return self.evaluate(
            tool_name,
            arguments,
            explicit_requester or context_requester,
        )

    def evaluate(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        requester_id: str,
    ) -> bool | ToolResult:
        """Decide one call: ``True`` to run, or a denial/pending ``ToolResult``."""
        from openjarvis.tools.request_context import (
            get_chat_id,
            is_shared_personal_principal,
            is_synthetic_principal,
        )

        requester_id = str(requester_id or "").strip()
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
        if not isinstance(arguments, dict):
            return ToolResult(
                tool_name=tool_name,
                success=False,
                content="פעולת בית חכם נדחתה: ארגומנטים לא תקינים.",
            )

        inner_name, inner_args = _unwrap_nested_arguments(arguments)
        outer_risk = classify_homeassistant_tool(tool_name)
        inner_risk = classify_homeassistant_tool(inner_name) if inner_name else ""
        # A proxy is only a read when the tool it wraps is itself a read.
        is_read = inner_risk == "read" if inner_name else outer_risk == "read"
        if is_read:
            validation_error = _validate_ha_read_arguments(tool_name, arguments)
            if validation_error:
                return ToolResult(
                    tool_name=tool_name,
                    success=False,
                    content=f"פעולת בית חכם נדחתה: {validation_error}",
                )
            return True

        validation_error = _validate_ha_write_arguments(tool_name, arguments)
        if validation_error:
            return ToolResult(
                tool_name=tool_name,
                success=False,
                content=f"פעולת בית חכם נדחתה: {validation_error}",
            )

        entity_id = str(inner_args.get("entity_id", "") or "").strip()
        if entity_id:
            service = _derive_ha_service(tool_name, inner_name, inner_args)
            tier = classify_ha_write_tier(entity_id, service, self.allowed_entity_ids)
            if tier == HA_TIER_T1 and not inner_name and outer_risk == "sensitive":
                tier = HA_TIER_T3
            # Only a plain service call may be tiered by its arguments; any other
            # wrapped write tool (config, bulk, set-entity, ...) or a delete
            # proxy is sensitive no matter what entity/service it carries.
            if inner_name and inner_name != "ha_call_service":
                tier = HA_TIER_T3
            if "delete" in re.sub(r"[^a-z]", "", f"{tool_name}{inner_name}".lower()):
                tier = HA_TIER_T3
        else:
            tier = HA_TIER_T3
        if tier == HA_TIER_T1:
            return True

        fingerprint = _action_fingerprint(tool_name, arguments)
        permission_key = f"homeassistant:{fingerprint}"
        if tier != HA_TIER_T3:
            try:
                from openjarvis.tools.approval_store import (
                    DECISION_ALWAYS_APPROVE,
                    DECISION_ALWAYS_DENY,
                )

                remembered = self.store.get_permission(
                    permission_key,
                    requester_id=requester_id,
                )
                if remembered is not None:
                    if remembered.decision == DECISION_ALWAYS_APPROVE:
                        return True
                    if remembered.decision == DECISION_ALWAYS_DENY:
                        return ToolResult(
                            tool_name=tool_name,
                            success=False,
                            content="פעולת בית חכם נדחתה לפי זיכרון ההרשאות.",
                        )
            except Exception:
                # Permission memory is an acceleration only. A store failure
                # must fall back to explicit approval, never to an allow.
                pass

        action = self.store.queue_or_get_pending(
            action_type=f"homeassistant_{tool_name}",
            description=_safe_description(tool_name, arguments, tier),
            payload={
                "tool_name": tool_name,
                "tool_arguments": arguments,
            },
            permission_key=permission_key,
            tier=TIER_HIGH if tier == HA_TIER_T3 else TIER_MEDIUM,
            requester_id=requester_id,
            chat_id=str(get_chat_id() or "").strip(),
            ttl_minutes=(
                HA_T3_APPROVAL_TTL_MINUTES
                if tier == HA_TIER_T3
                else HA_T2_APPROVAL_TTL_MINUTES
            ),
        )

        kind = "רגישה" if tier == HA_TIER_T3 else "הדורשת אישור"
        return ToolResult(
            tool_name=tool_name,
            success=False,
            content=(f"פעולה {kind} ממתינה לאישור [{action.id}]. הפעולה לא בוצעה."),
            metadata={
                "approval_pending": True,
                "action_id": action.id,
                "approval_tier": tier,
                "description": action.description,
                "expires_at": action.expires_at,
            },
        )


def _execute_tool_with_timeout(
    tool: Any,
    *,
    timeout_seconds: float = 30.0,
    **kwargs: Any,
) -> ToolResult:
    """Execute an HA call on the process-wide bounded tool runner.

    Python cannot cancel an already-running thread, so timed-out calls are
    marked through a cooperative cancellation event and must never create a
    fresh executor thread per invocation.  Context variables are copied into
    the worker so the tool retains the requester/lane/deadline context that
    was active at dispatch.
    """
    try:
        timeout_seconds = float(timeout_seconds)
    except (TypeError, ValueError):
        timeout_seconds = 30.0
    if timeout_seconds <= 0:
        timeout_seconds = 0.001
    try:
        from openjarvis.tools.request_context import get_execution_deadline

        execution_deadline = get_execution_deadline()
    except Exception:
        execution_deadline = None
    if execution_deadline is not None:
        remaining = max(0.001, float(execution_deadline) - time.monotonic())
        if remaining <= 0.001:
            try:
                from openjarvis.tools.request_context import get_tool_cancel_event

                outer_cancel_event = get_tool_cancel_event()
            except Exception:
                outer_cancel_event = None
            cancel_event = (
                outer_cancel_event
                if isinstance(outer_cancel_event, threading.Event)
                else threading.Event()
            )
            cancel_event.set()
            return ToolResult(
                tool_name=tool.spec.name,
                content="Home Assistant operation deadline reached",
                success=False,
                metadata={"error_kind": "timeout"},
            )
        timeout_seconds = min(timeout_seconds, remaining)
    try:
        from openjarvis.tools.request_context import get_tool_cancel_event

        outer_cancel_event = get_tool_cancel_event()
    except Exception:
        outer_cancel_event = None
    cancel_event = (
        outer_cancel_event
        if isinstance(outer_cancel_event, threading.Event)
        else threading.Event()
    )
    tool_context = contextvars.copy_context()
    try:
        from openjarvis.tools.request_context import set_tool_cancel_event

        tool_context.run(set_tool_cancel_event, cancel_event)
    except Exception:
        pass

    def execute_with_context() -> ToolResult:
        try:
            from openjarvis.tools.request_context import set_tool_cancel_event

            tool_context.run(set_tool_cancel_event, cancel_event)
        except Exception:
            pass
        return tool_context.run(tool.execute, **kwargs)

    try:
        # Reuse a process-wide bounded daemon pool instead of creating one
        # non-daemon ThreadPoolExecutor for every timed-out HA call.
        future = _HA_TOOL_RUNNER.submit(
            execute_with_context,
            _context=tool_context,
            _tool_name=tool.spec.name,
        )
    except Exception as exc:
        cancel_event.set()
        return ToolResult(
            tool_name=tool.spec.name,
            content=f"Home Assistant operation could not be started: {exc}",
            success=False,
            metadata={"error_kind": "timeout"},
        )

    if future is None:
        cancel_event.set()
        return ToolResult(
            tool_name=tool.spec.name,
            content=(
                "Home Assistant operation timed out because the shared "
                "tool execution capacity is exhausted"
            ),
            success=False,
            metadata={"error_kind": "timeout"},
        )

    try:
        return future.result(timeout=timeout_seconds)
    except concurrent.futures.TimeoutError:
        future.cancel()
        cancel_event.set()
        return ToolResult(
            tool_name=tool.spec.name,
            content="Home Assistant operation timed out",
            success=False,
            metadata={"error_kind": "timeout"},
        )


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


_STATEFUL_DOMAINS = frozenset(
    {
        "light",
        "switch",
        "fan",
        "climate",
        "media_player",
        "cover",
        "lock",
        "alarm_control_panel",
        "input_boolean",
        "automation",
        "siren",
    }
)

_STRICT_WRITE_STATE_SERVICES = frozenset(
    {
        "turn_on",
        "turn_off",
        "lock",
        "unlock",
        "alarm_disarm",
        "alarm_arm_home",
        "alarm_arm_away",
    }
)

_FIXED_EXPECTED_STATES = {
    "lock": frozenset({"locked"}),
    "unlock": frozenset({"unlocked"}),
    "alarm_disarm": frozenset({"disarmed"}),
    "alarm_arm_home": frozenset({"armed_home"}),
    "alarm_arm_away": frozenset({"armed_away"}),
    "alarm_arm_night": frozenset({"armed_night"}),
    "open_cover": frozenset({"open", "opening"}),
    "close_cover": frozenset({"closed", "closing"}),
    "media_play": frozenset({"playing"}),
    "media_pause": frozenset({"paused"}),
    "media_stop": frozenset({"idle", "off", "standby"}),
}

_TURN_ON_STATES = {
    "media_player": frozenset({"on", "idle", "playing", "paused", "standby"}),
    "climate": frozenset(
        {"on", "heat", "cool", "heat_cool", "auto", "dry", "fan_only"}
    ),
}


def expected_ha_states(
    entity_id: str,
    service: str,
    inner_args: dict[str, Any],
) -> frozenset[str]:
    """States that prove a service call took effect (empty when unverifiable)."""
    domain = str(entity_id or "").split(".", 1)[0].strip().lower()
    if service in {"turn_on", "turn_off"} and domain not in _STATEFUL_DOMAINS:
        # scene/script/button/... states are timestamps or transient: nothing
        # meaningful to read back.
        return frozenset()
    if service == "turn_off":
        return frozenset({"off"})
    if service == "turn_on":
        return _TURN_ON_STATES.get(domain, frozenset({"on"}))
    if service == "set_hvac_mode":
        mode = str(_service_data(inner_args).get("hvac_mode", "")).strip().lower()
        return frozenset({mode}) if mode else frozenset()
    return _FIXED_EXPECTED_STATES.get(service, frozenset())


def expected_ha_temperature(
    service: str,
    inner_args: dict[str, Any],
) -> float | None:
    data = _service_data(inner_args)
    temperature_keys = (
        "temperature",
        "target_temp_low",
        "target_temp_high",
    )
    for key in temperature_keys:
        if key in data:
            return _as_celsius(data.get(key))
    return None


def climate_temperature_details(payload: Any) -> dict[str, Any]:
    """Extract a climate entity's current/target temperature and state."""
    attributes = _payload_attributes(payload)
    unit = str(attributes.get("temperature_unit") or "°C").strip()
    current = attributes.get("current_temperature")
    target = attributes.get("temperature")
    state = _payload_state(payload)
    name = str(attributes.get("friendly_name") or "").strip()
    if not name:
        name = _payload_entity_id(payload)
    return {
        "name": name,
        "current_temperature": current,
        "target_temperature": target,
        "temperature_unit": unit,
        "state": state,
    }


def format_climate_temperature_summary(
    entities: list[dict],
    payloads: dict[str, Any],
    *,
    hebrew: bool,
) -> str:
    """Render live climate temperatures without relying on model inference."""
    lines: list[str] = []
    for item in entities:
        entity_id = str(item.get("entity_id") or "").strip()
        payload = payloads.get(entity_id)
        details = climate_temperature_details(payload)
        name = str(
            item.get("friendly_name") or details.get("name") or entity_id
        ).strip()
        current = details.get("current_temperature")
        target = details.get("target_temperature")
        unit = str(details.get("temperature_unit") or "°C").strip()
        state = str(details.get("state") or item.get("state") or "").strip()

        if hebrew:
            text = f"{name}: "
            if current is not None:
                text += f"טמפרטורה נוכחית {current}{unit}"
            else:
                text += "טמפרטורה נוכחית לא זמינה"
            if target is not None:
                text += f", יעד {target}{unit}"
            if state:
                text += f", מצב {state}"
        else:
            text = f"{name}: "
            if current is not None:
                text += f"current temperature {current}{unit}"
            else:
                text += "current temperature unavailable"
            if target is not None:
                text += f", target {target}{unit}"
            if state:
                text += f", state {state}"
        lines.append(text)

    if not lines:
        return "לא נמצאו מזגנים." if hebrew else "No climate entities were found."
    if hebrew:
        return "מצבי הטמפרטורה כרגע:\n" + "\n".join(f"- {line}" for line in lines)
    return "Current temperature status:\n" + "\n".join(f"- {line}" for line in lines)


def _payload_attributes(payload: Any) -> dict[str, Any]:
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (json.JSONDecodeError, TypeError):
            return {}
    if not isinstance(payload, dict):
        return {}
    attributes = payload.get("attributes")
    if isinstance(attributes, dict):
        return attributes
    for key in ("data", "result", "entity", "state"):
        nested = payload.get(key)
        if isinstance(nested, dict):
            found = _payload_attributes(nested)
            if found:
                return found
    return {}


# How long the post-write state readback polls before giving up.
_READBACK_DEADLINE_SECONDS = 3.0


_AMBIGUOUS_FAILURE_RE = re.compile(
    r"timed?[ -]?out|timeout|\b5\d\d\b|server error|bad gateway|"
    r"service unavailable|temporarily unavailable|"
    r"connection (?:reset|aborted|closed|lost)|econnreset|remote end closed|"
    r"read ?error|broken pipe|unexpected eof|server disconnected",
    re.IGNORECASE,
)


def _failure_kind(result: ToolResult) -> str:
    """Classify a failed write: ``server`` (explicit error) else uncertain.

    An error that reports a timeout or a gateway/5xx failure is not an explicit
    service error even when the MCP layer flags it as one: the request may have
    reached Home Assistant before the connection gave up.
    """
    kind = str((result.metadata or {}).get("error_kind", "")).strip().lower()
    ambiguous = bool(_AMBIGUOUS_FAILURE_RE.search(str(result.content or "")))
    if kind == "server":
        return "timeout" if ambiguous else "server"
    if kind in {"timeout", "transport"}:
        return kind
    return "timeout" if ambiguous else "unknown"


def _readback_matches(
    homeassistant_tools: list[Any],
    entity_id: str,
    expected_states: frozenset[str],
    expected_temperature: float | None,
) -> Tuple[bool, str]:
    """Poll the device state; ``(True, "")`` only when it matches the request."""
    read_proxy = None
    for candidate in homeassistant_tools:
        if candidate.spec.name == "ha_call_read_tool":
            read_proxy = candidate
            break
    if read_proxy is None:
        return False, "לא ניתן לאמת את מצב המכשיר לאחר הפעולה"
    read_timeout = float(getattr(read_proxy.spec, "timeout_seconds", 30.0) or 30.0)
    deadline = time.monotonic() + _READBACK_DEADLINE_SECONDS
    while time.monotonic() <= deadline:
        read_result = _execute_tool_with_timeout(
            read_proxy,
            timeout_seconds=min(read_timeout, _READBACK_DEADLINE_SECONDS),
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
            return False, "לא אומת שהמצב שייך לישות המבוקשת"
        state = _payload_state(read_payload)
        if not state:
            return False, "לא התקבל מצב מאומת מהמערכת"
        state_ok = not expected_states or state in expected_states
        temperature_ok = True
        if expected_temperature is not None:
            actual = _as_celsius(_payload_attributes(read_payload).get("temperature"))
            temperature_ok = (
                actual is not None and abs(actual - expected_temperature) < 0.05
            )
        if state_ok and temperature_ok:
            return True, ""
        time.sleep(0.1)
    return False, "לא אומת מצב המכשיר לאחר הפעולה"


def execute_homeassistant_action(
    action: Any,
    homeassistant_tools: Iterable[Any],
    allowed_entity_ids: Iterable[str] | None = None,
) -> Tuple[bool, str]:
    """Execute an approved pending action through its HA MCP adapter.

    Returns an :class:`~openjarvis.tools.approval_execution.ExecutionResult`
    (unpacks as ``(success, message)``) whose ``outcome`` is:

    * ``executed``     the write succeeded and the device state was read back
      (or no readback is meaningful, e.g. configuration tools);
    * ``not_executed`` proven: rejected before anything was dispatched;
    * ``failed``       Home Assistant explicitly reported an error;
    * ``uncertain``    timeout/transport error/unverified: the change may have
      been applied, so the caller must never retry it blindly. When the write
      call did not return but the readback shows the requested state, the
      result is ``executed`` (the goal state is verified, not assumed).

    ``allowed_entity_ids`` is accepted for backward compatibility; the
    approval itself, not the allowlist, authorizes this exact payload.
    """
    from openjarvis.tools import approval_execution as outcomes

    payload = getattr(action, "payload", {}) or {}
    tool_name = payload.get("tool_name", "")
    tool_arguments = payload.get("tool_arguments", {})
    if not isinstance(tool_arguments, dict):
        return outcomes.not_executed("Invalid Home Assistant action arguments")
    canonical_action_type = f"homeassistant_{tool_name}"
    declared_action_type = str(getattr(action, "action_type", "") or "").strip().lower()
    if declared_action_type != canonical_action_type.lower():
        return outcomes.not_executed(
            "Declared action type does not match the canonical Home Assistant payload"
        )

    validation_error = _validate_ha_write_arguments(tool_name, tool_arguments)
    if validation_error:
        return outcomes.not_executed(f"פעולת בית חכם נדחתה: {validation_error}")

    tools = list(homeassistant_tools)
    tool = next((t for t in tools if t.spec.name == tool_name), None)
    if tool is None:
        return outcomes.not_executed(
            f"Home Assistant tool '{tool_name}' is unavailable"
        )

    inner_name, inner_args = _unwrap_nested_arguments(tool_arguments)
    service = _derive_ha_service(tool_name, inner_name, inner_args)
    entity_id = str(inner_args.get("entity_id", "")).strip()
    if entity_id:
        allowed = (
            frozenset(str(value) for value in allowed_entity_ids)
            if allowed_entity_ids is not None
            else frozenset(_DEFAULT_ALLOWED_HA_ENTITY_IDS)
        )
        tier_name = classify_ha_write_tier(entity_id, service, allowed)
        server_tier = (
            TIER_HIGH
            if tier_name == HA_TIER_T3
            else TIER_MEDIUM
            if tier_name == HA_TIER_T2
            else TIER_TRIVIAL
        )
        declared_tier = str(getattr(action, "tier", "") or "").strip().lower()
        if declared_tier and declared_tier != server_tier:
            return outcomes.not_executed(
                "Approval tier does not match the server-derived Home Assistant tier"
            )
    else:
        declared_tier = str(getattr(action, "tier", "") or "").strip().lower()
        if declared_tier and declared_tier != TIER_HIGH:
            return outcomes.not_executed(
                "Entity-less Home Assistant write requires TIER_HIGH approval"
            )
    expected_states = (
        expected_ha_states(entity_id, service, inner_args) if entity_id else frozenset()
    )
    expected_temperature = expected_ha_temperature(service, inner_args)
    can_verify = bool(entity_id) and (
        bool(expected_states) or expected_temperature is not None
    )

    def uncertain_or_reconciled(reason: str) -> Tuple[bool, str]:
        # The write did not return a usable result; the change may still have
        # been applied. Only a verified goal state is reported as executed.
        if can_verify:
            verified, _why = _readback_matches(
                tools, entity_id, expected_states, expected_temperature
            )
            if verified:
                return outcomes.executed(
                    "המצב המבוקש אומת בקריאה חוזרת (תגובת הפעולה לא התקבלה)"
                )
        return outcomes.uncertain(
            f"{reason} — ייתכן שהפעולה בוצעה; בדוק את המכשיר, לא ניסיתי שוב"
        )

    try:
        write_timeout = float(getattr(tool.spec, "timeout_seconds", 30.0) or 30.0)
        # The write must settle inside its execution lease: otherwise a sweep
        # would file a call that is still running (and may yet succeed) as
        # uncertain, and its late result would be discarded.
        write_timeout = min(write_timeout, EXECUTION_LEASE_SECONDS - 30.0)
        result = _execute_tool_with_timeout(
            tool,
            timeout_seconds=write_timeout,
            **tool_arguments,
        )
    except Exception as exc:  # noqa: BLE001 - raised after dispatch may have started
        return uncertain_or_reconciled(f"{type(exc).__name__}: {str(exc)[:120]}")

    if not result.success:
        reason = str(result.content)[:200]
        if _failure_kind(result) == "server":
            return outcomes.failed(reason)
        return uncertain_or_reconciled(reason)

    write_payload: Any = result.content
    if isinstance(write_payload, str):
        try:
            write_payload = json.loads(write_payload)
        except (json.JSONDecodeError, TypeError):
            write_payload = None
    if isinstance(write_payload, dict) and (
        write_payload.get("success") is False or write_payload.get("error")
    ):
        # An in-band failure report: neither an entity-less configuration tool
        # nor a service without a readback may turn it into "executed" just
        # because the transport call succeeded.
        return outcomes.failed(
            str(write_payload.get("error") or write_payload.get("message") or "")[:200]
            or "Home Assistant reported a failure"
        )

    if not entity_id:
        # Entity-less sensitive tools (automation/backup/config): nothing to
        # read back; the tool's own success is the result.
        return outcomes.executed(str(result.content))

    if not isinstance(write_payload, dict):
        return outcomes.uncertain("לא התקבל payload מאומת מהפעולה")
    returned_write_entity = _payload_entity_id(write_payload)
    if not returned_write_entity:
        return outcomes.uncertain("לא התקבל מזהה ישות מאומת מהפעולה")
    if returned_write_entity != entity_id:
        return outcomes.uncertain("לא אומת שהפעולה בוצעה על ישות המבוקשת")

    if expected_states and write_payload:
        write_state = _payload_state(write_payload)
        strict_write_state = service in _STRICT_WRITE_STATE_SERVICES and (
            entity_id.split(".", 1)[0]
            in {"light", "switch", "lock", "alarm_control_panel"}
        )
        if strict_write_state and not write_state:
            return outcomes.uncertain("לא התקבל מצב מאומת מהפעולה")
        if (
            strict_write_state
            and write_state
            and write_state not in expected_states
            and write_state not in _TRANSITIONAL_HA_STATES
        ):
            return outcomes.uncertain("לא אומת מצב המכשיר שהוחזר מהפעולה")

    if can_verify:
        verified, why = _readback_matches(
            tools, entity_id, expected_states, expected_temperature
        )
        if not verified:
            return outcomes.uncertain(why)

    return outcomes.executed(str(result.content))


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
        str(item.get(key) or "") for key in ("friendly_name", "entity_id", "area")
    ).lower()
    return needle in haystack


_HA_CONTROL_DOMAINS = ("light", "switch", "media_player", "climate", "fan")

_HA_TARGET_STOPWORDS = frozenset(
    {
        "את",
        "של",
        "על",
        "עם",
        "או",
        "אם",
        "כל",
        "הכל",
        "מתחת",
        "בבקשה",
        "כבה",
        "תכבה",
        "כבי",
        "תכבי",
        "לכבות",
        "כיבוי",
        "תוריד",
        "צריך",
        "רוצה",
        "אני",
        "עכשיו",
        "turn",
        "off",
        "the",
        "all",
        "please",
    }
)


def homeassistant_target_tokens(text: str) -> list[str]:
    """Content words naming a device in a natural off request."""
    tokens = re.findall(r"[א-תa-zA-Z0-9_]+", str(text or "").lower())
    return [
        token
        for token in tokens
        if len(token) >= 2 and token not in _HA_TARGET_STOPWORDS
    ]


def homeassistant_name_forms(word: str) -> set[str]:
    """Raw word plus the word without one Hebrew prefix letter (ה/ב/ל/מ/...)."""
    word = str(word or "").lower()
    forms = {word}
    if len(word) >= 3 and word[0] in "הבלמוכש":
        forms.add(word[1:])
    return forms


def homeassistant_match_score(item: dict, tokens: list[str]) -> int:
    """How many requested words appear in an entity's name or area."""
    name_forms: set[str] = set()
    for text in (item.get("friendly_name"), item.get("area")):
        for word in re.findall(r"[א-תa-zA-Z0-9_]+", str(text or "").lower()):
            name_forms |= homeassistant_name_forms(word)
    return sum(1 for token in tokens if homeassistant_name_forms(token) & name_forms)


def homeassistant_drop_sub_settings(items: list[dict]) -> list[dict]:
    """Remove English "<device> <setting>" entities when the bare device is present.

    Home Assistant names integration settings with an English suffix, e.g.
    "<device> Child lock". Such an entity repeats its parent's name, so the
    parent is the intended target. A Hebrew suffix (e.g. "פס לד מזנון") is a
    different device name, so that case stays a tie for the caller to clarify.
    """
    names = [str(item.get("friendly_name") or "").strip() for item in items]
    kept = []
    for item, name in zip(items, names):
        is_sub_setting = any(
            other
            and name != other
            and name.startswith(other + " ")
            and name[len(other) :].strip().isascii()
            for other in names
        )
        if not is_sub_setting:
            kept.append(item)
    return kept
