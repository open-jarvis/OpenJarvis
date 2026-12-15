"""Normalize and format Home Assistant proactive events."""

from __future__ import annotations

from typing import Any, Dict


def _first(payload: Dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = payload.get(key)
        if value not in (None, ""):
            return value
    return None


def merge_event_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively merge common HA event/data envelope containers."""
    if not isinstance(payload, dict):
        return {}
    merged = dict(payload)
    for key in ("data", "event"):
        nested = payload.get(key)
        if isinstance(nested, dict):
            merged.update(merge_event_payload(nested))
    return merged


def normalize_homeassistant_event(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Return a stable subset of an incoming Home Assistant event."""
    if not isinstance(payload, dict):
        payload = {}

    merged = merge_event_payload(payload)

    status_raw = _first(merged, "status", "confirmation", "confidence")
    confirmed = merged.get("confirmed")
    if confirmed is True:
        status = "confirmed"
    elif confirmed is False:
        status = "suspected"
    elif isinstance(status_raw, str) and status_raw.strip().lower() in {
        "confirmed",
        "verified",
        "מאומת",
    }:
        status = "confirmed"
    elif isinstance(status_raw, str) and status_raw.strip().lower() in {
        "suspected",
        "unconfirmed",
        "חשד",
    }:
        status = "suspected"
    else:
        status = "unknown"

    title = _first(
        merged,
        "title",
        "name",
        "event_type",
        "type",
        "friendly_name",
        "summary",
    )
    location = _first(
        merged,
        "area",
        "room",
        "location",
        "friendly_name",
        "entity_id",
    )
    timestamp = _first(merged, "timestamp", "time", "occurred_at", "last_updated")
    meaning = _first(
        merged,
        "meaning",
        "possible_meaning",
        "implication",
        "description",
        "message",
    )
    recommendation = _first(
        merged,
        "recommendation",
        "recommended_action",
        "suggested_action",
        "action",
    )

    return {
        "status": status,
        "title": str(title).strip() if title is not None else "",
        "location": str(location).strip() if location is not None else "",
        "timestamp": str(timestamp).strip() if timestamp is not None else "",
        "meaning": str(meaning).strip() if meaning is not None else "",
        "recommendation": str(recommendation).strip()
        if recommendation is not None
        else "",
        "entity_id": str(_first(merged, "entity_id") or "").strip(),
        "severity": str(_first(merged, "severity", "level") or "").strip(),
    }


def format_homeassistant_event(payload: Dict[str, Any]) -> str:
    """Format a normalized event as concise Hebrew WhatsApp text."""
    event = normalize_homeassistant_event(payload)
    status = event["status"]
    if status == "confirmed":
        heading = "⚠️ אירוע בית חכם מאומת"
    elif status == "suspected":
        heading = "⚠️ חשד לאירוע בית חכם"
    else:
        heading = "⚠️ התראה מהבית החכם"

    lines = [heading]
    if event["title"]:
        lines.append(f"מה קרה: {event['title']}")
    if event["location"]:
        lines.append(f"איפה: {event['location']}")
    if event["timestamp"]:
        lines.append(f"מתי: {event['timestamp']}")
    if event["meaning"]:
        lines.append(f"המשמעות האפשרית: {event['meaning']}")
    if event["recommendation"]:
        lines.append(f"מה מומלץ: {event['recommendation']}")
    return "\n".join(lines)
