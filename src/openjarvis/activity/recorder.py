"""Record what Jarvis does on an event bus into the activity journal."""

from __future__ import annotations

import logging
import weakref
from typing import Optional

from openjarvis.activity.store import (
    ActivityStore,
    get_activity_store,
    set_process_source,
)
from openjarvis.core.events import Event, EventBus, EventType

logger = logging.getLogger(__name__)

# Buses already recorded, so attaching twice is harmless.
_attached: "weakref.WeakSet[EventBus]" = weakref.WeakSet()

# Jarvis's own dashboard reports are already journal entries.
_QUIET_TOOL_PREFIXES = ("dashboard_",)


def _tool_label(name: str) -> str:
    return name.replace("_", " ").strip() or "tool"


def attach_activity_recorder(
    bus: Optional[EventBus], source: str, *, store: Optional[ActivityStore] = None
) -> bool:
    """Journal tool calls and finished exchanges published on ``bus``.

    ``source`` names the surface ("chat", "voice", "discord", "server") and
    is shown next to each entry. Never raises: the journal is best-effort.
    """
    if bus is None or bus in _attached:
        return False

    def journal() -> ActivityStore:
        return store or get_activity_store()

    def write(message: str, **kwargs: str) -> None:
        try:
            journal().log(message, source=source, **kwargs)
        except Exception:
            logger.debug("Activity journal write failed", exc_info=True)

    def on_tool_start(event: Event) -> None:
        tool = str(event.data.get("tool") or "")
        if tool.startswith(_QUIET_TOOL_PREFIXES):
            return
        write(f"Using {_tool_label(tool)}", kind="tool")

    def on_tool_end(event: Event) -> None:
        tool = str(event.data.get("tool") or "")
        if tool.startswith(_QUIET_TOOL_PREFIXES) or event.data.get("success", True):
            return
        write(f"{_tool_label(tool)} failed", kind="tool", level="error")

    def on_exchange(event: Event) -> None:
        text = str(event.data.get("user_text") or "").strip()
        if text:
            write(f"Answered: {text}", kind="exchange", level="success")

    try:
        bus.subscribe(EventType.TOOL_CALL_START, on_tool_start)
        bus.subscribe(EventType.TOOL_CALL_END, on_tool_end)
        bus.subscribe(EventType.CHAT_EXCHANGE_COMPLETED, on_exchange)
    except Exception:
        logger.debug("Could not attach the activity recorder", exc_info=True)
        return False
    _attached.add(bus)
    set_process_source(source)
    return True
