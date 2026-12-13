"""Questions the web chat's agent is waiting on the user to answer.

The agent blocks in :meth:`UserApprovalBroker.ask` while the question shows in
the approval bell. Kept in memory on purpose: the SQLite approval queue can be
answered by agent tools (``record_decision``) and remembers "always" rules, and
neither may stand in for the user here.
"""

from __future__ import annotations

import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

ANSWER_SECONDS = 120.0


@dataclass
class _Question:
    id: str
    text: str
    created_at: datetime
    expires_at: datetime
    answered: threading.Event = field(default_factory=threading.Event)
    approved: bool = False


class UserApprovalBroker:
    def __init__(self, timeout: float = ANSWER_SECONDS) -> None:
        self._timeout = timeout
        self._lock = threading.Lock()
        self._questions: Dict[str, _Question] = {}

    def ask(self, question: str) -> bool:
        """Block until the user answers; no answer in time means no."""
        now = datetime.now(timezone.utc)
        entry = _Question(
            id=secrets.token_hex(16),
            text=question,
            created_at=now,
            expires_at=now + timedelta(seconds=self._timeout),
        )
        with self._lock:
            self._questions[entry.id] = entry
        entry.answered.wait(self._timeout)
        with self._lock:
            self._questions.pop(entry.id, None)
            return entry.approved

    def decide(self, question_id: str, approved: bool) -> bool:
        """Record the answer. False if nobody is waiting for it any more."""
        with self._lock:
            entry = self._questions.pop(question_id, None)
            if entry is None:
                return False
            entry.approved = approved
            entry.answered.set()
            return True

    def pending(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                {
                    "id": q.id,
                    "action_type": "user_approval",
                    "description": q.text,
                    "payload": {},
                    "permission_key": "",
                    "tier": "high",
                    "status": "pending",
                    "created_at": q.created_at.isoformat(),
                    "expires_at": q.expires_at.isoformat(),
                }
                for q in self._questions.values()
            ]


broker = UserApprovalBroker()

__all__ = ["UserApprovalBroker", "broker"]
