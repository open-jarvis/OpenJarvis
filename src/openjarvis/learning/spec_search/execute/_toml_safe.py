"""Helpers that keep edit payloads from escaping their place in a TOML file.

Appliers build ``config.toml`` / ``descriptions.toml`` text with f-strings from
values that originate in model output.  Without checks, a value containing a
quote or a newline can close its string and add arbitrary tables or keys, and
an agent name containing ``..`` can point a file write outside its directory.
"""

from __future__ import annotations

import re
from typing import Any

import tomllib

_IDENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]*")

# Control characters TOML basic strings must escape (everything below 0x20 and
# DEL), plus the two characters that delimit the string.
_ESCAPES = {
    "\\": "\\\\",
    '"': '\\"',
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}


def is_safe_identifier(value: Any) -> bool:
    """True for names usable as a TOML bare key segment or a path component.

    Rejects ``..``, separators, quotes, whitespace and newlines.
    """
    return (
        isinstance(value, str) and bool(_IDENT.fullmatch(value)) and ".." not in value
    )


def toml_string(value: str) -> str:
    """Return *value* as a TOML basic string literal, quotes included."""
    out = []
    for ch in value:
        if ch in _ESCAPES:
            out.append(_ESCAPES[ch])
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def is_safe_toml_value(value: Any) -> bool:
    """True when *value* serialises to exactly one TOML value and nothing else.

    Numbers and booleans are always fine.  A string is treated as an already
    formatted TOML literal (the historical behaviour, e.g. ``"0.7"`` or
    ``'"fast"'``) and must parse as a single ``v = <literal>`` assignment.
    """
    if isinstance(value, (bool, int, float)):
        return True
    if not isinstance(value, str) or "\n" in value or "\r" in value:
        return False
    try:
        return set(tomllib.loads(f"v = {value}\n")) == {"v"}
    except tomllib.TOMLDecodeError:
        return False


def toml_literal(value: Any) -> str:
    """Serialise a value accepted by :func:`is_safe_toml_value`."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)
