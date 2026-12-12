"""Authorization helpers for WhatsApp smart-home users."""

from __future__ import annotations

import re
from typing import Iterable, Optional


def normalize_whatsapp_sender(sender: str) -> str:
    """Normalize a WhatsApp sender for exact or phone-number matching."""
    value = str(sender or "").strip()
    if not value:
        return ""
    value = re.sub(r"(?i)^whatsapp:", "", value).strip()
    if value.lower().startswith("+"):
        value = value[1:]
    if "@s.whatsapp.net" in value.lower():
        value = value.split("@", 1)[0]
    if re.fullmatch(r"[0-9]+", value):
        return value
    if value and re.search(r"[0-9]", value) and not re.search(r"[A-Za-z]", value):
        digits = re.sub(r"[^0-9]", "", value)
        if digits:
            return digits
    return value.lower()


def parse_sender_allowlist(
    allowed_senders: Optional[str | Iterable[str]],
) -> set[str]:
    """Parse a comma-separated or iterable WhatsApp sender allowlist."""
    if allowed_senders is None:
        return set()
    if isinstance(allowed_senders, str):
        values = allowed_senders.split(",")
    else:
        values = list(allowed_senders)

    normalized = {
        normalize_whatsapp_sender(str(value).strip())
        for value in values
        if str(value).strip()
    }
    return {value for value in normalized if value}


def is_sender_allowed(
    sender: str,
    allowed_senders: Optional[str | Iterable[str]],
    *,
    require_authorization: bool = False,
) -> bool:
    """Return whether a sender may use the smart-home assistant."""
    allowed = parse_sender_allowlist(allowed_senders)
    if require_authorization and not allowed:
        return False
    if not allowed:
        return not require_authorization

    normalized_sender = normalize_whatsapp_sender(sender)
    return bool(normalized_sender and normalized_sender in allowed)
