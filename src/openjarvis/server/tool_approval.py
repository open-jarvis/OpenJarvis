"""Human-in-the-loop tool confirmation bridge backed by ApprovalStore.

Managed-agent ticks (Run Now, immediate messages, and scheduled ticks) run on
background worker threads without an interactive terminal. When an agent invokes
a tool marked ``requires_confirmation=True`` (such as ``shell_exec``), the
callback produced here queues a ``tool_confirmation`` pending action in
``ApprovalStore`` so the user can approve or deny it through the approval API
and UI bell, failing closed on denial, timeout, or storage error.
"""

from __future__ import annotations

import logging
import time
from typing import Callable, Optional

from openjarvis.tools.approval_store import (
    STATUS_APPROVED,
    STATUS_DENIED,
    STATUS_EXECUTED,
    STATUS_EXPIRED,
    STATUS_PENDING,
    TIER_HIGH,
    ApprovalStore,
)

logger = logging.getLogger(__name__)

ACTION_TYPE_TOOL_CONFIRMATION = "tool_confirmation"
DEFAULT_TOOL_APPROVAL_TIMEOUT_SECONDS = 300.0
DEFAULT_TOOL_APPROVAL_POLL_INTERVAL = 0.5


def make_approval_confirm_callback(
    *,
    agent_id: str,
    store_factory: Optional[Callable[[], ApprovalStore]] = None,
    db_path: str = "",
    timeout_seconds: float = DEFAULT_TOOL_APPROVAL_TIMEOUT_SECONDS,
    poll_interval: float = DEFAULT_TOOL_APPROVAL_POLL_INTERVAL,
    on_waiting: Optional[Callable[[str], None]] = None,
) -> Callable[[str], bool]:
    """Create a synchronous fail-closed ``confirm_callback`` backed by ApprovalStore.

    Args:
        agent_id: Identifier of the managed agent requesting confirmation.
        store_factory: Optional callable returning an ``ApprovalStore`` instance
            (for example ``approval_routes._get_store``). Callers retain ownership
            of stores returned by ``store_factory``.
        db_path: Optional SQLite path used when ``store_factory`` is omitted.
        timeout_seconds: Maximum seconds to wait for a human decision before
            expiring the request and returning ``False``.
        poll_interval: Polling interval in seconds while waiting for a decision.
        on_waiting: Optional hook called with the queued ``action.id`` once the
            request is persisted and awaiting user approval.

    Returns:
        A ``Callable[[str], bool]`` suitable for ``ToolExecutor`` and
        ``AgentExecutor`` that returns ``True`` only on explicit approval.
    """
    effective_timeout = max(0.0, float(timeout_seconds))
    effective_poll = max(0.01, float(poll_interval))

    def _confirm(prompt: str) -> bool:
        owned_store: Optional[ApprovalStore] = None
        action_id: Optional[str] = None
        try:
            if store_factory is not None:
                store = store_factory()
            else:
                owned_store = ApprovalStore(db_path=db_path)
                store = owned_store

            action = store.queue_action(
                action_type=ACTION_TYPE_TOOL_CONFIRMATION,
                description=prompt,
                payload={"agent_id": agent_id, "prompt": prompt},
                permission_key=f"{ACTION_TYPE_TOOL_CONFIRMATION}:{agent_id}",
                tier=TIER_HIGH,
                ttl_seconds=effective_timeout,
            )
            action_id = action.id
            logger.info(
                "Queued tool confirmation %s for agent %s (timeout=%.1fs)",
                action_id,
                agent_id,
                effective_timeout,
            )

            if on_waiting is not None:
                try:
                    on_waiting(action_id)
                except Exception:
                    logger.debug(
                        "on_waiting hook failed for confirmation %s",
                        action_id,
                        exc_info=True,
                    )

            deadline = time.monotonic() + effective_timeout
            while True:
                current = store.get_action(action_id)
                if current is None:
                    logger.warning(
                        "Tool confirmation %s disappeared; denying execution",
                        action_id,
                    )
                    return False

                if current.status == STATUS_APPROVED:
                    store.update_status(action_id, STATUS_EXECUTED)
                    logger.info(
                        "Tool confirmation %s approved for agent %s",
                        action_id,
                        agent_id,
                    )
                    return True

                if current.status in (STATUS_DENIED, STATUS_EXPIRED):
                    logger.info(
                        "Tool confirmation %s %s for agent %s",
                        action_id,
                        current.status,
                        agent_id,
                    )
                    return False

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if current.status == STATUS_PENDING:
                        store.update_status(action_id, STATUS_EXPIRED)
                    logger.warning(
                        "Tool confirmation %s timed out after %.1fs for agent %s",
                        action_id,
                        effective_timeout,
                        agent_id,
                    )
                    return False

                time.sleep(min(effective_poll, remaining))
        except Exception:
            logger.warning(
                "Tool confirmation failed for agent %s (action=%s); denying execution",
                agent_id,
                action_id,
                exc_info=True,
            )
            return False
        finally:
            if owned_store is not None:
                try:
                    owned_store.close()
                except Exception:
                    pass

    return _confirm


__all__ = [
    "ACTION_TYPE_TOOL_CONFIRMATION",
    "DEFAULT_TOOL_APPROVAL_POLL_INTERVAL",
    "DEFAULT_TOOL_APPROVAL_TIMEOUT_SECONDS",
    "make_approval_confirm_callback",
]
