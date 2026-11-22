"""``jarvis whatsapp`` — approve business chats for the digest."""

from __future__ import annotations

import click

from openjarvis.connectors.whatsapp_businesses import (
    BusinessDecisions,
    load_business_decisions,
    save_business_decisions,
)
from openjarvis.connectors.whatsapp_desktop import (
    ReviewCandidate,
    WhatsAppDesktopConnector,
)


@click.group()
def whatsapp() -> None:
    """Manage WhatsApp business digest sources."""


def _format_candidate(candidate: ReviewCandidate) -> str:
    """One review row: name, category, date, jid, tier. No message text."""
    if candidate.last_message_date is None:
        when = "-"
    else:
        when = candidate.last_message_date.date().isoformat()
    category = candidate.category or "-"
    return (
        f"{candidate.name} | {category} | {when} | {candidate.jid} | {candidate.tier}"
    )


def _echo_candidates(candidates: list[ReviewCandidate]) -> None:
    if not candidates:
        click.echo("No businesses to review.")
        return
    for candidate in candidates:
        click.echo(_format_candidate(candidate))


def _apply_flags(
    decisions: BusinessDecisions,
    approve: tuple[str, ...],
    exclude: tuple[str, ...],
) -> bool:
    """Record flag decisions. Exclude wins when one jid is passed to both."""
    changed = False
    for jid in approve:
        if not jid:
            continue
        if jid in decisions.excluded:
            decisions.excluded.remove(jid)
            changed = True
        if jid not in decisions.approved:
            decisions.approved.add(jid)
            changed = True
    for jid in exclude:
        if not jid:
            continue
        if jid in decisions.approved:
            decisions.approved.remove(jid)
            changed = True
        if jid not in decisions.excluded:
            decisions.excluded.add(jid)
            changed = True
    return changed


def _record_choice(decisions: BusinessDecisions, jid: str, choice: str) -> bool:
    if choice == "a":
        if jid in decisions.excluded:
            decisions.excluded.remove(jid)
        decisions.approved.add(jid)
        return True
    if choice == "e":
        if jid in decisions.approved:
            decisions.approved.remove(jid)
        decisions.excluded.add(jid)
        return True
    return False


@whatsapp.command("review")
@click.option("--approve", multiple=True, help="JID to approve. Repeatable.")
@click.option("--exclude", multiple=True, help="JID to exclude. Repeatable.")
@click.option(
    "--list",
    "list_only",
    is_flag=True,
    help="List candidates without prompting.",
)
def review(
    approve: tuple[str, ...],
    exclude: tuple[str, ...],
    list_only: bool,
) -> None:
    """List suggested businesses and save approve or exclude decisions.

    With no flags, each candidate is shown and the prompt accepts
    ``a`` (approve), ``e`` (exclude), or ``s`` (skip).
    """
    decisions = load_business_decisions()
    if _apply_flags(decisions, approve, exclude):
        save_business_decisions(decisions)

    # Constructed with no root so tests can redirect DEFAULT_ROOT.
    connector = WhatsAppDesktopConnector()
    candidates = connector.list_review_candidates()

    if approve or exclude or list_only:
        if list_only:
            _echo_candidates(candidates)
        return

    if not candidates:
        click.echo("No businesses to review.")
        return

    changed = False
    for candidate in candidates:
        click.echo(_format_candidate(candidate))
        choice = click.prompt(
            "Action",
            default="s",
            type=click.Choice(["a", "e", "s"], case_sensitive=False),
            show_choices=True,
            show_default=True,
        )
        if _record_choice(decisions, candidate.jid, choice.casefold()):
            changed = True
    if changed:
        save_business_decisions(decisions)
