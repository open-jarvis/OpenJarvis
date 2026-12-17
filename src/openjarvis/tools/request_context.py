"""Immutable per-request identity for tool execution."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

_requester_id: ContextVar[str] = ContextVar(
    "openjarvis_requester_id",
    default="",
)
_chat_id: ContextVar[str] = ContextVar(
    "openjarvis_chat_id",
    default="",
)
_correlation_id: ContextVar[str] = ContextVar(
    "openjarvis_correlation_id",
    default="",
)
_owner_id: ContextVar[str] = ContextVar(
    "openjarvis_owner_id",
    default="",
)
_shared_namespace: ContextVar[str] = ContextVar(
    "openjarvis_shared_namespace",
    default="",
)
_request_context_active: ContextVar[bool] = ContextVar(
    "openjarvis_request_context_active",
    default=False,
)

LOCAL_REQUESTER_ID = "rest:local"
SHARED_HOUSEHOLD_REQUESTER_ID = "household:shared"


def get_requester_id() -> str:
    return str(_requester_id.get() or "").strip()


def get_chat_id() -> str:
    return str(_chat_id.get() or "").strip()


def get_correlation_id() -> str:
    return str(_correlation_id.get() or "").strip()


def get_owner_id() -> str:
    return str(_owner_id.get() or "").strip()


def get_shared_namespace() -> str:
    return str(_shared_namespace.get() or "").strip()


def is_request_context_active() -> bool:
    return bool(_request_context_active.get())


def is_shared_api_principal(requester_id: str) -> bool:
    """Whether a principal represents a shared bearer API key, not a person."""
    return str(requester_id or "").strip().startswith("rest:key:")


def is_shared_household_principal(requester_id: str) -> bool:
    """Whether a principal is the explicitly shared household namespace."""
    requester_id = str(requester_id or "").strip()
    normalized = requester_id.lower()
    return (
        requester_id == SHARED_HOUSEHOLD_REQUESTER_ID
        or normalized in ("shared", "rest:shared", "namespace:shared")
        or normalized.startswith(
            ("shared:", "household:", "rest:shared:", "namespace:shared:")
        )
    )


def is_synthetic_principal(requester_id: str) -> bool:
    """Whether a principal is process-derived rather than a trusted person."""
    requester_id = str(requester_id or "").strip()
    if not requester_id:
        return False
    normalized = requester_id.lower()
    return (
        normalized == "synthetic"
        or normalized.startswith("synthetic:")
        or normalized.startswith("synthetic-")
        or normalized.startswith("process:")
        or normalized.startswith("daemon:")
        or normalized.startswith("worker:")
        or normalized == "rest:synthetic"
    )


def is_shared_personal_principal(requester_id: str) -> bool:
    """Whether a principal must not access personal per-user data."""
    requester_id = str(requester_id or "").strip()
    # Empty identity is handled by direct-local compatibility callers.  It
    # must not be classified as synthetic/shared merely because a context
    # variable has not yet been installed.
    if not requester_id:
        return False
    return (
        is_shared_api_principal(requester_id)
        or is_shared_household_principal(requester_id)
        or is_synthetic_principal(requester_id)
    )


def is_explicit_shared_namespace(
    namespace: str,
    *,
    requester_id: str = "",
    owner_id: str = "",
    allowed_shared_namespaces: tuple[str, ...] | list[str] | set[str] | None = None,
) -> bool:
    """Whether an explicit namespace is safe for shared knowledge/search.

    A household namespace is only accepted when a trusted, non-shared owner
    context is present.  Bearer-key and synthetic namespaces are never
    treated as personal knowledge namespaces.
    """
    namespace = str(namespace or "").strip()
    requester_id = str(requester_id or "").strip()
    owner_id = str(owner_id or "").strip()
    if not namespace:
        return False
    normalized = namespace.lower()
    household_namespace = namespace == SHARED_HOUSEHOLD_REQUESTER_ID
    household_namespace = household_namespace or normalized.startswith(
        (
            "shared:",
            "household:",
            "rest:shared:",
            "namespace:shared:",
        )
    )
    if allowed_shared_namespaces is not None:
        allowed = {
            str(item or "").strip()
            for item in allowed_shared_namespaces
            if str(item or "").strip()
        }
        if namespace not in allowed:
            return False
    if household_namespace:
        if not owner_id or is_shared_personal_principal(owner_id):
            return False
        if requester_id and is_synthetic_principal(requester_id):
            return False
        return True
    # A shared bearer or synthetic identity is never a personal namespace,
    # and cannot be promoted into one by supplying the namespace itself.
    return False


def require_requester_id() -> str:
    """Return a trusted requester principal or fail closed."""
    requester_id = get_requester_id()
    if not requester_id:
        raise RuntimeError(
            "Authenticated requester identity is required for this operation"
        )
    if is_shared_personal_principal(requester_id):
        raise RuntimeError(
            "Shared or synthetic principals cannot access personal requester data"
        )
    return requester_id


def set_requester_id(requester_id: str) -> None:
    _requester_id.set(str(requester_id or "").strip())


def set_chat_id(chat_id: str) -> None:
    _chat_id.set(str(chat_id or "").strip())


def set_correlation_id(correlation_id: str) -> None:
    _correlation_id.set(str(correlation_id or "").strip())


def set_owner_id(owner_id: str) -> None:
    _owner_id.set(str(owner_id or "").strip())


def set_shared_namespace(shared_namespace: str) -> None:
    _shared_namespace.set(str(shared_namespace or "").strip())


@contextmanager
def request_context(
    *,
    requester_id: str = "",
    chat_id: str = "",
    correlation_id: str = "",
    owner_id: str = "",
    shared_namespace: str = "",
) -> Iterator[None]:
    active_token = _request_context_active.set(True)
    requester_token = _requester_id.set(str(requester_id or "").strip())
    chat_token = _chat_id.set(str(chat_id or "").strip())
    correlation_token = _correlation_id.set(str(correlation_id or "").strip())
    owner_token = _owner_id.set(str(owner_id or "").strip())
    shared_namespace_token = _shared_namespace.set(str(shared_namespace or "").strip())
    try:
        yield
    finally:
        _shared_namespace.reset(shared_namespace_token)
        _owner_id.reset(owner_token)
        _correlation_id.reset(correlation_token)
        _chat_id.reset(chat_token)
        _requester_id.reset(requester_token)
        _request_context_active.reset(active_token)
