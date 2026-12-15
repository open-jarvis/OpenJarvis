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


def get_requester_id() -> str:
    return str(_requester_id.get() or "").strip()


def get_chat_id() -> str:
    return str(_chat_id.get() or "").strip()


def get_correlation_id() -> str:
    return str(_correlation_id.get() or "").strip()


def set_requester_id(requester_id: str) -> None:
    _requester_id.set(str(requester_id or "").strip())


def set_chat_id(chat_id: str) -> None:
    _chat_id.set(str(chat_id or "").strip())


def set_correlation_id(correlation_id: str) -> None:
    _correlation_id.set(str(correlation_id or "").strip())


@contextmanager
def request_context(
    *,
    requester_id: str = "",
    chat_id: str = "",
    correlation_id: str = "",
) -> Iterator[None]:
    requester_token = _requester_id.set(str(requester_id or "").strip())
    chat_token = _chat_id.set(str(chat_id or "").strip())
    correlation_token = _correlation_id.set(
        str(correlation_id or "").strip()
    )
    try:
        yield
    finally:
        _correlation_id.reset(correlation_token)
        _chat_id.reset(chat_token)
        _requester_id.reset(requester_token)
