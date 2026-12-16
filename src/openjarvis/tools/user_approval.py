"""Approval that only the user can give.

``ToolSpec.requires_confirmation`` is answered by whatever callback the caller
installed, and several callers (``jarvis ask``, managed agents) install one that
always says yes. Tools with ``requires_user_approval`` need more: the executor
only accepts an answer from a :class:`UserConfirmation`, which wraps a function
that really asks a person.

Inside :meth:`UserConfirmation.request` (one user request, such as "delete the
old report"), the user's first yes also covers the rest of that request, so
the follow-up commands it takes run without asking again. The next request
asks again.
"""

from __future__ import annotations

import logging
import sys
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Iterator, Optional

from openjarvis.core.types import ToolResult

logger = logging.getLogger(__name__)

# Added to the first question of a request, so the user knows what yes means.
COVERS_REST = " If you say yes, I'll do the rest of this request without asking again."


@dataclass(slots=True)
class ApprovalRequest:
    """What to ask the user, and the action to run if they say yes."""

    question: str
    run: Callable[[], ToolResult]
    # Ask even when the user already said yes earlier in this request, and
    # don't let this yes cover anything else (e.g. each SMS to a real person).
    always_ask: bool = False


class UserConfirmation:
    """A confirmation callback backed by a real question to the user.

    ``ask_user`` must put the question to a person and return True only for a
    clear yes. ``confirm`` optionally answers ordinary ``requires_confirmation``
    prompts differently (for example, automatically); it is never used for
    tools that need the user's own approval. ``on_preapproved`` is told about
    each action that runs on an earlier yes, so the user can still see it.
    """

    def __init__(
        self,
        ask_user: Callable[[str], bool],
        *,
        confirm: Optional[Callable[[str], bool]] = None,
        on_preapproved: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._ask_user = ask_user
        self._confirm = confirm
        self._on_preapproved = on_preapproved
        # Agents may run tool calls in parallel; ask one question at a time.
        self._lock = threading.Lock()
        self._in_request = False
        self._request_approved = False

    @contextmanager
    def request(self) -> Iterator[None]:
        """Scope one user request: its first yes covers the rest of it.

        Only a yes from ``ask_user`` counts; an automatic ``confirm`` never
        approves a request. Callers that never open a request ask every time.
        """
        with self._lock:
            self._in_request, self._request_approved = True, False
        try:
            yield
        finally:
            with self._lock:
                self._in_request, self._request_approved = False, False

    def __call__(self, prompt: str) -> bool:
        if self._confirm is not None:
            return self._confirm(prompt)
        return self.ask_user(prompt)

    def ask_user(self, question: str, *, always_ask: bool = False) -> bool:
        with self._lock:
            if always_ask:
                return self._ask_user(question) is True
            if self._in_request and self._request_approved:
                logger.info("Approved earlier in this request: %s", question)
                if self._on_preapproved is not None:
                    try:
                        self._on_preapproved(question)
                    except Exception:  # noqa: BLE001 - display only
                        logger.debug("on_preapproved failed", exc_info=True)
                return True
            if self._in_request:
                question = question.rstrip() + COVERS_REST
            approved = self._ask_user(question) is True
            if approved and self._in_request:
                self._request_approved = True
            return approved


def ask_in_terminal(question: str) -> bool:
    """Ask on the terminal; without one nobody can answer, so deny."""
    import click

    if not sys.stdin.isatty():
        return False
    try:
        return click.confirm(f"\n{question}", default=False, err=True)
    except click.Abort:
        return False


__all__ = ["COVERS_REST", "ApprovalRequest", "UserConfirmation", "ask_in_terminal"]
