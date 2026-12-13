"""Approval that only the user can give.

``ToolSpec.requires_confirmation`` is answered by whatever callback the caller
installed, and several callers (``jarvis ask``, managed agents) install one that
always says yes. Tools with ``requires_user_approval`` need more: the executor
only accepts an answer from a :class:`UserConfirmation`, which wraps a function
that really asks a person.
"""

from __future__ import annotations

import sys
import threading
from dataclasses import dataclass
from typing import Callable, Optional

from openjarvis.core.types import ToolResult


@dataclass(slots=True)
class ApprovalRequest:
    """What to ask the user, and the action to run if they say yes."""

    question: str
    run: Callable[[], ToolResult]


class UserConfirmation:
    """A confirmation callback backed by a real question to the user.

    ``ask_user`` must put the question to a person and return True only for a
    clear yes. ``confirm`` optionally answers ordinary ``requires_confirmation``
    prompts differently (for example, automatically); it is never used for
    tools that need the user's own approval.
    """

    def __init__(
        self,
        ask_user: Callable[[str], bool],
        *,
        confirm: Optional[Callable[[str], bool]] = None,
    ) -> None:
        self._ask_user = ask_user
        self._confirm = confirm
        # Agents may run tool calls in parallel; ask one question at a time.
        self._lock = threading.Lock()

    def __call__(self, prompt: str) -> bool:
        if self._confirm is not None:
            return self._confirm(prompt)
        return self.ask_user(prompt)

    def ask_user(self, question: str) -> bool:
        with self._lock:
            return self._ask_user(question) is True


def ask_in_terminal(question: str) -> bool:
    """Ask on the terminal; without one nobody can answer, so deny."""
    import click

    if not sys.stdin.isatty():
        return False
    try:
        return click.confirm(f"\n{question}", default=False, err=True)
    except click.Abort:
        return False


__all__ = ["ApprovalRequest", "UserConfirmation", "ask_in_terminal"]
