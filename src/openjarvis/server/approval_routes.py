"""REST endpoints for the proactive-agent approval queue."""

from __future__ import annotations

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
    """Require an explicit authenticated requester identity."""
    requester_id = str(
        getattr(
            getattr(request, "state", None),
            "requester_id",
            "",
        )
        or ""
    ).strip()
    if not requester_id:
        app = getattr(request, "app", None)
        app_state = getattr(app, "state", None)
        api_key = str(getattr(app_state, "api_key", "") or "").strip()
        if not api_key:
            return "rest:local"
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
    if executor_fn is not None:
        from openjarvis.tools.proactive_tools import ExecutePendingActionsTool

        tool = ExecutePendingActionsTool(
            store=store,
            executor_fn=executor_fn,
        )
        tool.set_requester(requester_id)
        result = tool.execute(action_ids=[action_id], human_approval=True)
        metadata = result.metadata or {}
        if metadata.get("executed") == 1:
            return {"status": "executed", "id": action_id}
        raise HTTPException(
            status_code=502,
            detail={
                "status": "failed",
                "id": action_id,
                "message": result.content,
            },
        )
    logger.info("Action %s approved via UI", action_id)
    return {"status": "approved", "id": action_id}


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
