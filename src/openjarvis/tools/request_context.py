"""Immutable per-request identity for tool execution."""

from __future__ import annotations

import time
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
_execution_lane: ContextVar[str] = ContextVar(
    "openjarvis_execution_lane",
    default="",
)
_tool_cancel_event: ContextVar[object | None] = ContextVar(
    "openjarvis_tool_cancel_event",
    default=None,
)
_execution_deadline: ContextVar[float | None] = ContextVar(
    "openjarvis_execution_deadline",
    default=None,
)
_explicit_memory_write: ContextVar[bool] = ContextVar(
    "openjarvis_explicit_memory_write",
    default=False,
)
_explicit_memory_action: ContextVar[str] = ContextVar(
    "openjarvis_explicit_memory_action",
    default="",
)
_explicit_memory_fact: ContextVar[str] = ContextVar(
    "openjarvis_explicit_memory_fact",
    default="",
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


def get_execution_lane() -> str:
    """Return the explicit execution lane for the current request."""
    lane = str(_execution_lane.get() or "").strip().lower()
    return lane if lane in {"interactive", "scheduled"} else ""


def get_execution_deadline() -> float | None:
    """Return the earliest active wall-clock request deadline."""
    return _execution_deadline.get()


def is_explicit_memory_write() -> bool:
    """Whether this request carries a server-verified explicit memory command."""
    return bool(_explicit_memory_write.get())


def set_explicit_memory_write(enabled: bool) -> object:
    """Set the explicit-memory-write marker and return its context token."""
    return _explicit_memory_write.set(bool(enabled))


def reset_explicit_memory_write(token: object) -> None:
    """Restore the explicit-memory-write marker from a context token."""
    _explicit_memory_write.reset(token)


def get_explicit_memory_action() -> str:
    """Return the server-verified explicit-memory action, if any."""
    return str(_explicit_memory_action.get() or "").strip().lower()


def set_explicit_memory_action(action: str) -> object:
    """Set the explicit-memory action and return its context token."""
    normalized = str(action or "").strip().lower()
    return _explicit_memory_action.set(
        normalized
        if normalized in {"store", "correct", "forget", "forget_bulk"}
        else ""
    )


def reset_explicit_memory_action(token: object) -> None:
    """Restore the explicit-memory action from a context token."""
    _explicit_memory_action.reset(token)


def get_explicit_memory_fact() -> str:
    """Return the exact server-parsed fact authorized by the explicit command."""
    return str(_explicit_memory_fact.get() or "").strip()


def set_explicit_memory_fact(fact: str) -> object:
    """Set the exact server-parsed explicit-memory fact for this request."""
    return _explicit_memory_fact.set(str(fact or "").strip())


def reset_explicit_memory_fact(token: object) -> None:
    """Restore the explicit-memory fact from a context token."""
    _explicit_memory_fact.reset(token)


def set_execution_deadline(deadline: float | None) -> object:
    """Set the active wall-clock deadline and return its context token."""
    if deadline is None:
        return _execution_deadline.set(None)
    try:
        normalized = float(deadline)
    except (TypeError, ValueError):
        normalized = 0.0
    if normalized <= 0:
        return _execution_deadline.set(None)
    return _execution_deadline.set(normalized)


def reset_execution_deadline(token: object) -> None:
    """Restore the execution deadline from a context token."""
    _execution_deadline.reset(token)


@contextmanager
def execution_deadline(timeout: float | None) -> Iterator[float | None]:
    """Install the shared request deadline, preserving any earlier deadline."""
    deadline: float | None = None
    try:
        timeout_value = float(timeout) if timeout is not None else None
    except (TypeError, ValueError):
        timeout_value = None
    if timeout_value is not None and timeout_value > 0:
        deadline = time.monotonic() + timeout_value

    active_deadline = get_execution_deadline()
    if active_deadline is not None:
        deadline = (
            active_deadline if deadline is None else min(active_deadline, deadline)
        )

    token = set_execution_deadline(deadline)
    try:
        yield get_execution_deadline()
    finally:
        reset_execution_deadline(token)


def set_execution_lane(lane: str) -> None:
    normalized = str(lane or "").strip().lower()
    _execution_lane.set(
        normalized if normalized in {"interactive", "scheduled"} else ""
    )


def is_interactive_lane() -> bool:
    return get_execution_lane() == "interactive"


def is_scheduled_lane() -> bool:
    return get_execution_lane() == "scheduled"


def get_tool_cancel_event() -> object | None:
    """Return the cooperative cancellation event for the current tool call."""
    return _tool_cancel_event.get()


def set_tool_cancel_event(cancel_event: object | None) -> None:
    _tool_cancel_event.set(cancel_event)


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
    lane: str = "",
    explicit_memory_write: bool = False,
    explicit_memory_action: str = "",
    explicit_memory_fact: str = "",
    deadline_timeout: float | None = None,
) -> Iterator[None]:
    normalized_lane = str(lane or "").strip().lower()
    if normalized_lane not in {"interactive", "scheduled"}:
        normalized_lane = str(_execution_lane.get() or "").strip().lower()
    outer_lane = str(_execution_lane.get() or "").strip().lower()
    if outer_lane and normalized_lane and outer_lane != normalized_lane:
        raise RuntimeError("Execution lane conflicts with the active request context")

    active_token = _request_context_active.set(True)
    requester_token = _requester_id.set(str(requester_id or "").strip())
    chat_token = _chat_id.set(str(chat_id or "").strip())
    correlation_token = _correlation_id.set(str(correlation_id or "").strip())
    owner_token = _owner_id.set(str(owner_id or "").strip())
    shared_namespace_token = _shared_namespace.set(str(shared_namespace or "").strip())
    lane_token = _execution_lane.set(
        normalized_lane if normalized_lane in {"interactive", "scheduled"} else ""
    )
    explicit_memory_token = _explicit_memory_write.set(bool(explicit_memory_write))
    explicit_action_token = _explicit_memory_action.set(
        str(explicit_memory_action or "").strip().lower()
        if str(explicit_memory_action or "").strip().lower()
        in {"store", "correct", "forget", "forget_bulk"}
        else ""
    )
    explicit_fact_token = _explicit_memory_fact.set(
        str(explicit_memory_fact or "").strip()
    )
    deadline: float | None = None
    try:
        deadline_seconds = (
            float(deadline_timeout) if deadline_timeout is not None else None
        )
    except (TypeError, ValueError):
        deadline_seconds = None
    if deadline_seconds is not None and deadline_seconds > 0:
        deadline = time.monotonic() + deadline_seconds
    active_deadline = _execution_deadline.get()
    if active_deadline is not None:
        deadline = (
            active_deadline if deadline is None else min(active_deadline, deadline)
        )
    deadline_context_token = _execution_deadline.set(deadline)
    # Preserve a cancellation event installed by an outer request context.
    # Nested context managers must not silently detach child tools from the
    # outer 300-second Telegram/REST cancellation boundary.
    cancel_token = _tool_cancel_event.set(_tool_cancel_event.get())
    try:
        yield
    finally:
        _execution_deadline.reset(deadline_context_token)
        _explicit_memory_fact.reset(explicit_fact_token)
        _explicit_memory_action.reset(explicit_action_token)
        _explicit_memory_write.reset(explicit_memory_token)
        _tool_cancel_event.reset(cancel_token)
        _execution_lane.reset(lane_token)
        _shared_namespace.reset(shared_namespace_token)
        _owner_id.reset(owner_token)
        _correlation_id.reset(correlation_token)
        _chat_id.reset(chat_token)
        _requester_id.reset(requester_token)
        _request_context_active.reset(active_token)
