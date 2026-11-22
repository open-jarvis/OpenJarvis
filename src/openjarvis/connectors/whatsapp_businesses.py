"""Approve and exclude lists for WhatsApp business chats.

The desktop connector and ``jarvis whatsapp review`` share one file so a
decision made in either place is the decision the other honors.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import tomlkit

from openjarvis.core.paths import get_config_dir

DEFAULT_BUSINESSES_PATH = get_config_dir() / "whatsapp_businesses.toml"


@dataclass
class BusinessDecisions:
    """JIDs the user has approved or excluded from business-chat ingestion."""

    approved: set[str] = field(default_factory=set)
    excluded: set[str] = field(default_factory=set)


def load_business_decisions(path: Path | None = None) -> BusinessDecisions:
    """Load decisions. A missing file is an empty decision, not an error.

    Keys other than ``approved`` and ``excluded`` are left unread so a
    hand-edited file can carry notes without failing the load.
    """
    target = DEFAULT_BUSINESSES_PATH if path is None else path
    if not target.is_file():
        return BusinessDecisions()
    document = tomlkit.parse(target.read_text(encoding="utf-8"))
    return BusinessDecisions(
        approved=_jid_set(document.get("approved")),
        excluded=_jid_set(document.get("excluded")),
    )


def save_business_decisions(
    decisions: BusinessDecisions,
    path: Path | None = None,
) -> None:
    """Write the two JID lists, creating parent directories when needed."""
    target = DEFAULT_BUSINESSES_PATH if path is None else path
    target.parent.mkdir(parents=True, exist_ok=True)
    document = tomlkit.document()
    document.add("approved", sorted(decisions.approved))
    document.add("excluded", sorted(decisions.excluded))
    target.write_text(tomlkit.dumps(document), encoding="utf-8")


def is_excluded(jid: str, decisions: BusinessDecisions) -> bool:
    return jid in decisions.excluded


def is_approved(jid: str, decisions: BusinessDecisions) -> bool:
    return jid in decisions.approved


def _jid_set(value: object) -> set[str]:
    if not isinstance(value, list):
        return set()
    return {item for item in value if isinstance(item, str)}
