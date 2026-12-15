"""Clean text so the taint scanner stays quiet about the snapshot."""

from __future__ import annotations

import re
from email.utils import parseaddr

from openjarvis.security.taint import pii_patterns, secret_patterns

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_ELLIPSIS = "…"


def _replace(pattern: re.Pattern, mask: str, text: str) -> str:
    """Substitute matches, keeping any leading space a pattern swallowed."""

    def sub(m: re.Match) -> str:
        lead = m.group(0)[: len(m.group(0)) - len(m.group(0).lstrip())]
        return lead + mask

    return pattern.sub(sub, text)


def _mask(text: str) -> str:
    """Mask until no taint pattern matches (a mask can expose a new match)."""
    text = _EMAIL.sub(lambda m: f"someone at {m.group(1)}", text)
    while True:
        before = text
        for pattern in pii_patterns():
            text = _replace(pattern, "####", text)
        for pattern in secret_patterns():
            text = _replace(pattern, "[hidden]", text)
        if text == before:
            return text


def mask_text(text: str) -> str:
    """Mask emails, PII-like numbers and secrets, without shortening the text."""
    return _mask(text)


def clean_text(text: str, limit: int = 100) -> str:
    """Mask emails, PII-like numbers and secrets; cut to ``limit`` characters."""
    text = _mask(" ".join(text.split()))
    while len(text) > limit:
        # Cutting can create a new match (a new word boundary), so mask again.
        text = _mask(text[: limit - 1].rstrip() + _ELLIPSIS)
        if len(text) <= limit:
            break
        text = text[: limit - 1]
    return text


def sender_label(from_header: str) -> str:
    """A sender as a name, or ``someone at <domain>`` when only an address."""
    name, addr = parseaddr(from_header or "")
    if not addr:  # parseaddr gives up on odd headers such as "a@b <a@b>"
        found = _EMAIL.search(from_header or "")
        addr = found.group(0) if found else ""
        name = ""
    if name and "@" not in name:
        return clean_text(name)
    domain = addr.rpartition("@")[2].strip()
    if domain:
        return f"someone at {domain}"
    return "unknown sender"
