"""Transparent action review policy for JARVIS X.

Warnings inform the user. Approval is reserved for actions with meaningful
external, destructive, or security impact; routine reversible actions proceed.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class ActionRisk(StrEnum):
    ROUTINE = "routine"
    SENSITIVE = "sensitive"
    DESTRUCTIVE = "destructive"


@dataclass(frozen=True, slots=True)
class ActionReview:
    risk: ActionRisk
    warning: str | None
    requires_approval: bool


def review_action(
    *,
    changes_files: bool = False,
    deletes_data: bool = False,
    sends_external_message: bool = False,
    changes_security_settings: bool = False,
    installs_software: bool = False,
) -> ActionReview:
    """Return a review decision; this function never executes the action."""
    if deletes_data or changes_security_settings:
        return ActionReview(
            ActionRisk.DESTRUCTIVE,
            "This action can remove data or weaken system security. Review the target and impact before proceeding.",
            True,
        )
    if sends_external_message or installs_software:
        return ActionReview(
            ActionRisk.SENSITIVE,
            "This action affects an external service or changes installed software.",
            True,
        )
    if changes_files:
        return ActionReview(
            ActionRisk.SENSITIVE,
            "This action will modify files. Check the target and keep a backup of important data.",
            False,
        )
    return ActionReview(ActionRisk.ROUTINE, None, False)
