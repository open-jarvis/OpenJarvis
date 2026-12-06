"""Spoken-text pronunciation overrides applied before speech synthesis.

TTS front-ends guess pronunciations from spelling, which goes wrong for many
names (French "Régis" is read "Régi" because a final ``s`` is usually silent).
``[speech] pronunciations`` maps a written word to a respelling that the
backend pronounces correctly. Only the audio changes; the text shown to the
user keeps the original spelling.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional


def compile_pronunciations(
    mapping: Optional[Mapping[str, Any]],
) -> Optional[tuple[re.Pattern[str], dict[str, str]]]:
    """Build a whole-word, case-insensitive matcher for *mapping*.

    Returns ``None`` when there is nothing to replace. Entries with an empty
    key or a non-string value are ignored.
    """
    if not mapping:
        return None
    table: dict[str, str] = {}
    for written, spoken in mapping.items():
        if not isinstance(written, str) or not isinstance(spoken, str):
            continue
        written = written.strip()
        if written:
            table[written.casefold()] = spoken
    if not table:
        return None
    # Longest first so "Jean-Régis" wins over "Régis".
    alternatives = sorted(table, key=len, reverse=True)
    pattern = re.compile(
        r"(?<!\w)(?:" + "|".join(re.escape(w) for w in alternatives) + r")(?!\w)",
        re.IGNORECASE,
    )
    return pattern, table


def apply_pronunciations(
    text: str,
    compiled: Optional[tuple[re.Pattern[str], dict[str, str]]],
) -> str:
    """Replace every configured word in *text* with its spoken form."""
    if not compiled or not text:
        return text
    pattern, table = compiled
    return pattern.sub(lambda m: table.get(m.group(0).casefold(), m.group(0)), text)


def pronunciations_from_config(
    config: Any,
) -> Optional[tuple[re.Pattern[str], dict[str, str]]]:
    """Compile ``config.speech.pronunciations``, or ``None`` if unset."""
    speech = getattr(config, "speech", None)
    return compile_pronunciations(getattr(speech, "pronunciations", None))


__all__ = [
    "apply_pronunciations",
    "compile_pronunciations",
    "pronunciations_from_config",
]
