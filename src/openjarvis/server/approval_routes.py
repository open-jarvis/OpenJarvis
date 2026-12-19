"""REST endpoints for the proactive-agent approval queue."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Dict, Optional

from openjarvis.tools.approval_store import (
    STATUS_APPROVED,
    STATUS_DENIED,
    ApprovalStore,
    PendingAction,
)

try:
    from fastapi import APIRouter, HTTPException, Request
except ImportError:
    raise ImportError("fastapi is required for approval routes")

logger = logging.getLogger(__name__)

router = APIRouter()

# Singleton that shares the same DB file as ProactiveAgent (WAL mode is safe)
_store: Optional[ApprovalStore] = None
_executor_fn: Optional[Any] = None


def _get_store() -> ApprovalStore:
    global _store
    if _store is None:
        _store = ApprovalStore()
    return _store


def set_approval_executor(executor_fn: Any) -> None:
    """Set the synchronous approval executor used by REST approval routes."""
    global _executor_fn
    _executor_fn = executor_fn


def _store_for_request(request: Request) -> ApprovalStore:
    store = getattr(request.app.state, "approval_store", None)
    if isinstance(store, ApprovalStore):
        return store
    bridge = getattr(request.app.state, "channel_bridge", None)
    bridge_store = getattr(bridge, "_approval_store", None)
    if isinstance(bridge_store, ApprovalStore):
        return bridge_store
    return _get_store()


def _executor_for_request(request: Request) -> Optional[Any]:
    executor = getattr(request.app.state, "approval_executor", None)
    if callable(executor):
        return executor
    bridge = getattr(request.app.state, "channel_bridge", None)
    bridge_executor = getattr(bridge, "_approval_executor", None)
    if callable(bridge_executor):
        return bridge_executor
    return _executor_fn


def _requester_id_for_request(request: Request) -> str:
    """Return the requester identity established by the auth middleware.

    Fails closed: the identity is taken ONLY from ``request.state`` (set by
    :class:`AuthMiddleware`, never from headers or the body). A missing
    identity, or a shared/synthetic principal, is refused.
    """
    requester_id = str(
        getattr(
            getattr(request, "state", None),
            "requester_id",
            "",
        )
        or ""
    ).strip()
    if not requester_id:
        raise HTTPException(
            status_code=403,
            detail="Authenticated requester identity is required",
        )
    try:
        from openjarvis.tools.request_context import is_shared_personal_principal

        disallowed = is_shared_personal_principal(requester_id)
    except Exception:
        disallowed = requester_id.startswith("rest:key:")
    if disallowed:
        raise HTTPException(
            status_code=403,
            detail="Shared or synthetic principals cannot access personal approvals",
        )
    return requester_id


def _require_authenticated_approver(request: Request) -> None:
    """Approving needs a *proven* caller, not just a placeholder identity.

    In keyless local mode the middleware assigns ``rest:local`` to every
    caller, so an unauthenticated caller could otherwise create a privileged
    action (through chat) and approve it itself. Approval therefore requires
    API-key authentication; denying stays available (it is the safe direction).
    """
    method = str(getattr(getattr(request, "state", None), "auth_method", "") or "")
    if method != "api_key":
        raise HTTPException(
            status_code=403,
            detail=(
                "Approving actions over REST requires API-key authentication. "
                "Set OPENJARVIS_API_KEY, or approve in the authorized chat."
            ),
        )


def _sanitize_payload(value: Any) -> Any:
    sensitive_markers = (
        "token",
        "secret",
        "password",
        "authorization",
        "api_key",
        "apikey",
        "credential",
        "private_key",
        "passphrase",
        "pin",
        "auth",
        "code",
        "otp",
        "cookie",
        "session",
        "jwt",
        "bearer",
        "accesstoken",
        "refreshtoken",
    )
    if isinstance(value, dict):
        sanitized = {}
        for key, item in value.items():
            key_text = str(key).lower()
            normalized_key = re.sub(r"[^a-z0-9]", "", key_text)
            if any(
                marker in key_text or marker in normalized_key
                for marker in sensitive_markers
            ):
                sanitized[str(key)] = "[redacted]"
            else:
                sanitized[str(key)] = _sanitize_payload(item)
        return sanitized
    if isinstance(value, list):
        return [_sanitize_payload(item) for item in value]
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                parsed = json.loads(stripped)
            except Exception:
                return value
            return _sanitize_payload(parsed)
        redacted = re.sub(
            r"(?i)\b(authorization|bearer|api[-_]?key|access[-_]?token|"
            r"refresh[-_]?token|password|secret|cookie|session|pin|jwt)\b"
            r"(\s*[:=]\s*)[^,\s;&]+",
            r"\1\2[redacted]",
            value,
        )
        redacted = re.sub(
            r"(?i)([?&](?:token|api[-_]?key|access[-_]?token|secret)=)[^&#\s]+",
            r"\1[redacted]",
            redacted,
        )
        redacted = re.sub(
            r"(?i)\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b",
            "[redacted]",
            redacted,
        )
        return redacted
    return value


def _serialize(action: PendingAction) -> Dict[str, Any]:
    return {
        "id": action.id,
        "action_type": action.action_type,
        "description": action.description,
        "payload": _sanitize_payload(action.payload),
        "permission_key": action.permission_key,
        "tier": action.tier,
        "status": action.status,
        "created_at": action.created_at,
        "expires_at": action.expires_at,
    }


@router.get("/v1/approvals/pending")
async def list_pending_approvals(request: Request) -> Dict[str, Any]:
    requester_id = _requester_id_for_request(request)
    store = _store_for_request(request)
    store.expire_stale()
    actions = store.list_pending(requester_id=requester_id)
    return {"actions": [_serialize(a) for a in actions], "count": len(actions)}


@router.post("/v1/approvals/{action_id}/approve")
async def approve_action(action_id: str, request: Request) -> Dict[str, Any]:
    requester_id = _requester_id_for_request(request)
    _require_authenticated_approver(request)
    store = _store_for_request(request)
    action = store.get_action(action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="Action not found")
    if not action.requester_id or action.requester_id != requester_id:
        raise HTTPException(
            status_code=403,
            detail="Action is not authorized for this requester",
        )
    if not store.claim_action(
        action_id,
        STATUS_APPROVED,
        requester_id=requester_id,
    ):
        raise HTTPException(
            status_code=409,
            detail="Action is no longer pending or has expired",
        )
    executor_fn = _executor_for_request(request)
    if executor_fn is None:
        logger.info("Action %s approved via REST (no executor)", action_id)
        return {"status": "approved", "id": action_id}

    from openjarvis.tools.approval_execution import (
        OUTCOME_NOT_CLAIMED,
        execute_approved_action,
    )
    from openjarvis.tools.approval_store import OUTCOME_EXECUTED

    # The executor performs a blocking Home Assistant call (plus readback): keep
    # it off the event loop so one slow approval cannot stall every request.
    report = await asyncio.to_thread(
        execute_approved_action,
        store,
        action_id,
        requester_id=requester_id,
        executor=executor_fn,
    )
    if report.outcome == OUTCOME_EXECUTED:
        return {"status": "executed", "id": action_id}
    if report.outcome == OUTCOME_NOT_CLAIMED:
        raise HTTPException(
            status_code=409,
            detail="Action is already executing or was already settled",
        )
    # not_executed / failed / uncertain: reported distinctly and never retried.
    raise HTTPException(
        status_code=502,
        detail={
            "status": report.outcome,
            "id": action_id,
            "message": report.message,
        },
    )


@router.post("/v1/approvals/{action_id}/deny")
async def deny_action(action_id: str, request: Request) -> Dict[str, Any]:
    requester_id = _requester_id_for_request(request)
    store = _store_for_request(request)
    action = store.get_action(action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="Action not found")
    if not action.requester_id or action.requester_id != requester_id:
        raise HTTPException(
            status_code=403,
            detail="Action is not authorized for this requester",
        )
    if not store.claim_action(
        action_id,
        STATUS_DENIED,
        requester_id=requester_id,
    ):
        raise HTTPException(
            status_code=409,
            detail="Action is no longer pending or has expired",
        )
    logger.info("Action %s denied via UI", action_id)
    return {"status": "denied", "id": action_id}


__all__ = ["router"]
