"""current_datetime tool — deterministic date and time, never model-guessed."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

_WEEKDAYS_HE = ("שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת", "ראשון")


def now_in(timezone: str = "") -> datetime:
    """Current time in ``timezone`` (IANA name) or the host's local zone."""
    timezone = str(timezone or "").strip()
    if timezone:
        return datetime.now(ZoneInfo(timezone))
    return datetime.now().astimezone()


def describe(moment: datetime) -> dict[str, str]:
    return {
        "iso": moment.isoformat(timespec="seconds"),
        "date": moment.strftime("%Y-%m-%d"),
        "time": moment.strftime("%H:%M"),
        "weekday": moment.strftime("%A"),
        "weekday_he": _WEEKDAYS_HE[moment.weekday()],
        "timezone": moment.tzname() or "",
        "utc_offset": moment.strftime("%z"),
    }


@ToolRegistry.register("current_datetime")
class CurrentDateTimeTool(BaseTool):
    """Return the real current date, time and weekday."""

    tool_id = "current_datetime"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="current_datetime",
            description=(
                "Get the current date, time and weekday. Always use this tool "
                "for questions about the time or date; never guess them."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "timezone": {
                        "type": "string",
                        "description": (
                            "Optional IANA time zone, e.g. 'Asia/Jerusalem'. "
                            "Defaults to the server's local time zone."
                        ),
                    },
                },
            },
            category="utility",
            timeout_seconds=5.0,
        )

    def execute(self, **params: Any) -> ToolResult:
        try:
            moment = now_in(params.get("timezone", ""))
        except (ZoneInfoNotFoundError, ValueError, KeyError):
            return ToolResult(
                tool_name="current_datetime",
                content=f"Unknown time zone: {params.get('timezone')!r}",
                success=False,
            )
        info = describe(moment)
        return ToolResult(
            tool_name="current_datetime",
            content=(
                f"{info['weekday']} {info['date']} {info['time']} "
                f"({info['timezone']}, UTC{info['utc_offset']}); "
                f"iso={info['iso']}"
            ),
            success=True,
            metadata=info,
        )


__all__ = ["CurrentDateTimeTool", "describe", "now_in"]
