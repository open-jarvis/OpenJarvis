"""The one code path that runs a human-approved action and settles its state.

The Telegram/WhatsApp bridge, the REST approval route and the internal
``execute_pending_actions`` tool all execute approved actions through
:func:`execute_approved_action`, so the state machine is enforced in a single
place:

``approved -> executing -> executed | not_executed | failed | uncertain``

* ``executed``     the side effect completed (and was verified where possible).
* ``not_executed`` proven: nothing was dispatched (validation/unavailable).
* ``failed``       the target explicitly reported failure.
* ``uncertain``    the side effect may have been (partly) applied.

Every outcome is terminal. Nothing here ever makes a failed or uncertain action
eligible for a blind retry: the target (Home Assistant, e-mail, ...) cannot
guarantee exactly-once execution, so recovery is a *new* command that goes
through a new human approval. Executors that return a plain ``(False, msg)``
are treated as ``uncertain`` (fail safe); only an executor that can prove it
dispatched nothing may say ``not_executed``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Optional

from openjarvis.tools.approval_store import (
    OUTCOME_EXECUTED,
    OUTCOME_FAILED,
    OUTCOME_NOT_EXECUTED,
    OUTCOME_UNCERTAIN,
    ApprovalStore,
    PendingAction,
)

logger = logging.getLogger(__name__)

# Report-only value: the lease was never taken, so no execution was attempted.
OUTCOME_NOT_CLAIMED = "not_claimed"

_FAILURE_OUTCOMES = (OUTCOME_NOT_EXECUTED, OUTCOME_FAILED, OUTCOME_UNCERTAIN)


class ExecutionResult(tuple):
    """A ``(success, message)`` pair that also carries an ``outcome`` class.

    It unpacks exactly like the legacy ``Tuple[bool, str]`` executor result
    (``success, message = result``) and compares equal to it.
    """

    def __new__(cls, success: bool, message: str = "", outcome: str = ""):
        obj = super().__new__(cls, (bool(success), str(message)))
        if success:
            obj.outcome = OUTCOME_EXECUTED
        elif outcome in _FAILURE_OUTCOMES:
            obj.outcome = outcome
        else:
            obj.outcome = OUTCOME_UNCERTAIN
        return obj


def executed(message: str = "") -> ExecutionResult:
    return ExecutionResult(True, message)


def not_executed(message: str) -> ExecutionResult:
    """Proven failure before anything was dispatched."""
    return ExecutionResult(False, message, OUTCOME_NOT_EXECUTED)


def failed(message: str) -> ExecutionResult:
    """The target explicitly reported that the operation failed."""
    return ExecutionResult(False, message, OUTCOME_FAILED)


def uncertain(message: str) -> ExecutionResult:
    """The operation may have been applied (timeout, transport, unverified)."""
    return ExecutionResult(False, message, OUTCOME_UNCERTAIN)


def as_execution_result(value: Any) -> ExecutionResult:
    """Normalize an executor return value; plain failures are ``uncertain``."""
    if isinstance(value, ExecutionResult):
        return value
    try:
        success, message = value
    except (TypeError, ValueError):
        return uncertain("invalid executor result")
    return ExecutionResult(bool(success), str(message))


@dataclass(frozen=True)
class ExecutionReport:
    """What happened when an approved action was run."""

    action_id: str
    outcome: str  # an OUTCOME_* value, or OUTCOME_NOT_CLAIMED
    message: str
    claimed: bool
    recorded: bool

    @property
    def success(self) -> bool:
        return self.outcome == OUTCOME_EXECUTED


def execute_approved_action(
    store: ApprovalStore,
    action_id: str,
    *,
    requester_id: str,
    executor: Optional[Callable[[PendingAction], Any]],
) -> ExecutionReport:
    """Lease, execute and settle one approved action (exactly one attempt).

    The executor receives the payload-verified action returned by the lease, so
    it runs precisely what the human approved. Concurrent callers cannot both
    obtain the lease. An exception from the executor is ``uncertain`` because
    it may have been raised after the side effect.
    """
    if executor is None:
        return ExecutionReport(
            action_id,
            OUTCOME_NOT_CLAIMED,
            "no approved-action dispatcher is configured",
            claimed=False,
            recorded=False,
        )
    claimed = store.claim_action_for_execution(action_id, requester_id=requester_id)
    if claimed is None:
        return ExecutionReport(
            action_id,
            OUTCOME_NOT_CLAIMED,
            "already executing, not approved, expired or already settled",
            claimed=False,
            recorded=False,
        )
    try:
        result = as_execution_result(executor(claimed))
    except Exception as exc:  # noqa: BLE001 - settle the lease whatever happens
        logger.warning(
            "approved action %s raised %s during execution; marking uncertain",
            action_id,
            type(exc).__name__,
        )
        result = uncertain(f"{type(exc).__name__}: {str(exc)[:160]}")
    settlement_reason = "finish_execution returned a rejected outcome"
    try:
        recorded = store.finish_execution(
            action_id,
            requester_id=requester_id,
            outcome=result.outcome,
            detail=result[1],
        )
    except Exception as exc:  # noqa: BLE001 - never turn a settlement exception into success
        settlement_reason = (
            f"finish_execution raised {type(exc).__name__}: {str(exc)[:160]}"
        )
        logger.warning(
            "approved action %s could not settle its execution because "
            "finish_execution raised %s",
            action_id,
            type(exc).__name__,
        )
        recorded = False
    if not recorded:
        logger.warning(
            "approved action %s finished as %s but the state could not be recorded",
            action_id,
            result.outcome,
        )
        original_outcome = result.outcome
        # A false or late result is never sufficient evidence that the
        # state-machine lease was settled.  Whether the executor proved
        # not_executed/failed or simply reported success, a rejected/raised
        # settlement is conservative evidence only of uncertainty.
        if result.outcome == OUTCOME_EXECUTED:
            detail = str(result[1]).strip()
            result = uncertain(
                "late successful result was not recorded"
                + (f": {detail}" if detail else "")
            )
        else:
            detail = str(result[1]).strip()
            result = uncertain(
                "execution result was not recorded" + (f": {detail}" if detail else "")
            )
        fallback = getattr(store, "settle_execution_uncertain", None)
        if callable(fallback):
            try:
                fallback_detail = (
                    f"{settlement_reason}; original outcome {original_outcome}"
                    + (f": {str(result[1]).strip()}" if str(result[1]).strip() else "")
                )
                fallback_recorded = fallback(
                    action_id,
                    requester_id=requester_id,
                    detail=fallback_detail,
                )
                if fallback_recorded:
                    recorded = True
                    logger.warning(
                        "approved action %s persisted terminal uncertain "
                        "through the atomic store fallback",
                        action_id,
                    )
            except Exception as fallback_exc:  # noqa: BLE001
                logger.warning(
                    "approved action %s uncertain-store fallback raised %s",
                    action_id,
                    type(fallback_exc).__name__,
                )
    return ExecutionReport(
        action_id, result.outcome, result[1], claimed=True, recorded=recorded
    )


__all__ = [
    "ExecutionReport",
    "ExecutionResult",
    "OUTCOME_NOT_CLAIMED",
    "as_execution_result",
    "execute_approved_action",
    "executed",
    "failed",
    "not_executed",
    "uncertain",
]
