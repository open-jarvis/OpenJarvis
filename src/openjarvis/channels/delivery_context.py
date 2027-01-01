"""Per-turn destination binding for agent-initiated channel delivery."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Iterator


@dataclass(frozen=True, slots=True)
class ChannelDeliveryContext:
    """Authorized destination inherited from the current inbound message."""

    channel_id: str
    destination: str
    reply_to: str = ""


_CURRENT: ContextVar[ChannelDeliveryContext | None] = ContextVar(
    "openjarvis_channel_delivery_context", default=None
)


def current_delivery_context() -> ChannelDeliveryContext | None:
    """Return the delivery context for the current execution turn, if any."""
    return _CURRENT.get()


@contextmanager
def bind_delivery_context(
    context: ChannelDeliveryContext,
) -> Iterator[ChannelDeliveryContext]:
    """Bind *context* for one turn and reliably restore the previous value."""
    token = _CURRENT.set(context)
    try:
        yield context
    finally:
        _CURRENT.reset(token)


__all__ = [
    "ChannelDeliveryContext",
    "bind_delivery_context",
    "current_delivery_context",
]
