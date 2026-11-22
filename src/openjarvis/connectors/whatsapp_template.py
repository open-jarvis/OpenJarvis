"""Schema-less decode of WhatsApp type-19 template metadata.

``ZWAMEDIAITEM.ZMETADATA`` is a protobuf message. A walk over its
length-delimited fields recovers the body, Meta's template category, and
button labels without a compiled schema.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Wrappers whose bytes can look like UTF-8. Recurse anyway, or the body is
# misread as one string (the spike's first pass lost messages this way).
_FORCE_NESTED = {"24", "24.1", "24.1.8", "24.1.8.1", "24.1.8.2"}

_BODY_PATH = "24.1.6"
_CATEGORY_PATH = "24.7"
# displayText is field 1 of quick-reply (1), URL (2), and call (3) buttons.
# Field 2 under those buttons is a payload, URL, or phone number.
_BUTTON_LABEL_RE = re.compile(r"^24\.1\.8\.[123]\.1$")
_LANGUAGE_RE = re.compile(r"[A-Za-z\u0900-\u097F]{3}")
_MAX_DEPTH = 8


@dataclass
class TemplateDecode:
    """Human-readable fields from a type-19 template blob.

    ``category`` is ``""`` when field ``24.7`` is absent. ``button_texts``
    holds display labels only, in protobuf order.
    """

    body: str
    category: str
    button_texts: list[str]


def decode_template_metadata(blob: bytes) -> TemplateDecode:
    """Return body, category, and button labels.

    An empty or unparseable blob returns empty fields rather than raising.
    """
    body = ""
    category = ""
    button_texts: list[str] = []
    for path, text in _iter_strings(blob):
        if path == _BODY_PATH and not body:
            body = text
        elif path == _CATEGORY_PATH and not category:
            category = text
        elif _BUTTON_LABEL_RE.fullmatch(path):
            button_texts.append(text)
    return TemplateDecode(body=body, category=category, button_texts=button_texts)


def _varint(buf: bytes, index: int) -> tuple[int, int]:
    shift = result = 0
    while True:
        if index >= len(buf):
            raise ValueError("truncated varint")
        byte = buf[index]
        index += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, index
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")


def _parse(buf: bytes) -> list[tuple[int, int, int | bytes]]:
    """Return ``(field_no, wire, value)`` or raise if *buf* is not a message."""
    out: list[tuple[int, int, int | bytes]] = []
    index = 0
    while index < len(buf):
        key, index = _varint(buf, index)
        field, wire = key >> 3, key & 7
        if field == 0:
            raise ValueError("field 0")
        if wire == 0:
            value, index = _varint(buf, index)
        elif wire == 1:
            value, index = buf[index : index + 8], index + 8
        elif wire == 5:
            value, index = buf[index : index + 4], index + 4
        elif wire == 2:
            length, index = _varint(buf, index)
            if index + length > len(buf):
                raise ValueError("overrun")
            value, index = buf[index : index + length], index + length
        else:
            raise ValueError(f"wire {wire}")
        out.append((field, wire, value))
    return out


def _readable_text(buf: bytes) -> str | None:
    try:
        text = buf.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text:
        return None
    printable = sum(char.isprintable() or char in "\n\t" for char in text)
    if printable / len(text) > 0.95:
        return text
    return None


def _iter_strings(buf: bytes, path: str = "", depth: int = 0):
    """Yield ``(path, text)`` for UTF-8 leaves, recursing into submessages."""
    try:
        fields = _parse(buf)
    except ValueError:
        return
    for field, wire, value in fields:
        if wire != 2 or not isinstance(value, bytes):
            continue
        child = f"{path}.{field}" if path else str(field)
        nested = None
        if depth < _MAX_DEPTH and value:
            try:
                nested = _parse(value)
            except ValueError:
                nested = None
        text = _readable_text(value)
        # Prefer a forced recurse over text: these paths are wrappers.
        if nested is not None and child in _FORCE_NESTED:
            yield from _iter_strings(value, child, depth + 1)
        elif text is not None and _LANGUAGE_RE.search(text):
            yield child, text
        elif nested is not None:
            yield from _iter_strings(value, child, depth + 1)
        elif text is not None:
            yield child, text
