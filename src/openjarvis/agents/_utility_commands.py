"""Deterministic utilities for the orchestrator: date/time, arithmetic, timeouts.

A 4B model is unreliable at the clock and at arithmetic, so these are answered
by tools without a model call, in the language of the user's message.
"""

from __future__ import annotations

import concurrent.futures
import math
import re
from typing import Any, Optional

from openjarvis.agents._stubs import AgentContext, AgentResult
from openjarvis.core.types import ToolResult, extract_current_turn

_HE = "א-ת"
_POLITE_TAIL = r"(?:\s+(?:please|בבקשה|now|right\s+now|עכשיו|כרגע))*"
_TIME_RE = re.compile(
    rf"^\s*(?:(?:מה|כמה)\s+(?:ה)?שעה|איזו?\s+שעה(?:\s+זה)?|"
    r"what(?:'s|\s+is)?\s+the\s+(?:current\s+)?time|what\s+time\s+is\s+it|"
    rf"current\s+time|time\s+now){_POLITE_TAIL}\s*[?!.]*\s*$",
    re.IGNORECASE,
)
_DATE_RE = re.compile(
    rf"^\s*(?:(?:מה|איזה)\s+(?:ה)?תאריך|איזה\s+יום\s+(?:זה\s+)?|מה\s+היום|"
    r"what(?:'s|\s+is)?\s+(?:the\s+|today'?s\s+)(?:current\s+)?date|"
    r"what\s+day\s+(?:is\s+it|is\s+today)|today'?s\s+date)"
    rf"(?:\s+(?:היום|today))?{_POLITE_TAIL}\s*[?!.]*\s*$",
    re.IGNORECASE,
)
_CALC_PREFIX = re.compile(
    r"^\s*(?:כמה\s+(?:זה|יוצא|שווה)|מה\s+(?:זה|התוצאה\s+של)|תחשב|חשב|חישוב|"
    r"calculate|compute|what(?:'s|\s+is)|how\s+much\s+is|calc)\s*:?\s*",
    re.IGNORECASE,
)
_PERCENT_OF = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(?:%|אחוז(?:ים)?)\s*(?:of|מ-?|מתוך)\s*(\d+(?:[.,]\d+)?)",
    re.IGNORECASE,
)
_DATE_LIKE = re.compile(r"\d{1,2}/\d{1,2}/\d{2,4}|\d{4}-\d{1,2}-\d{1,2}")
_EXPR_CHARS = re.compile(r"^[\d\s+\-*/^%().,×÷x]+$", re.IGNORECASE)
_STRONG_OPERATOR = re.compile(r"[*×÷/+^]|\d\s*x\s*\d", re.IGNORECASE)


def is_timeout_error(exc: BaseException) -> bool:
    """Whether ``exc`` (or its cause) is a timeout from the model or a tool."""
    seen: set[int] = set()
    current: Optional[BaseException] = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (TimeoutError, concurrent.futures.TimeoutError)):
            return True
        name = type(current).__name__.lower()
        if "timeout" in name or "timedout" in name:
            return True
        if "timed out" in str(current).lower():
            return True
        current = current.__cause__ or current.__context__
    return False


def _is_hebrew(text: str) -> bool:
    return bool(re.search(rf"[{_HE}]", text))


def _format_number(value: float) -> str:
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return f"{value:.10g}"


def _expression_from(text: str) -> Optional[str]:
    """Pure arithmetic found in ``text`` or ``None`` (conservative)."""
    percent = _PERCENT_OF.search(text)
    leftover = _CALC_PREFIX.sub("", _PERCENT_OF.sub("", text)).strip(" ?=.")
    if percent and not leftover:
        rate = percent.group(1).replace(",", ".")
        base = percent.group(2).replace(",", ".")
        return f"({rate}/100)*{base}"
    stripped = text.strip().rstrip("?=").strip()
    prefix = _CALC_PREFIX.match(stripped)
    body = stripped[prefix.end() :] if prefix else stripped
    if not body or not _EXPR_CHARS.match(body):
        return None
    if re.search(r"\d\s+\d", body) or _DATE_LIKE.search(body):
        return None  # phone numbers, dates, ids: not arithmetic
    if len(re.findall(r"\d+(?:[.,]\d+)?", body)) < 2:
        return None
    if not prefix and not _STRONG_OPERATOR.search(body):
        return None
    expression = body.replace("×", "*").replace("÷", "/")
    expression = re.sub(r"(?<=\d)\s*x\s*(?=\d)", "*", expression, flags=re.IGNORECASE)
    expression = re.sub(r"(?<=\d),(?=\d{3}\b)", "", expression)
    expression = expression.replace(",", ".").replace("^", "**")
    if "%" in expression:
        return None
    return expression


class UtilityCommandMixin:
    """Host provides ``_emit``-free helpers only; no agent state is needed."""

    def _try_utility_command(
        self,
        input_text: str,
        context: Optional[AgentContext] = None,
    ) -> Optional[AgentResult]:
        text = extract_current_turn(input_text).strip()
        if not text or len(text) > 200:
            return None
        # Only for identified requests (channel/REST via JarvisSystem.ask), where
        # a small model is the front line; bare agent.run() keeps the model loop.
        if context is None or not context.metadata.get("requester_id"):
            return None
        hebrew = _is_hebrew(text)

        if _TIME_RE.search(text) or _DATE_RE.search(text):
            from openjarvis.prompt.time_context import resolve_timezone
            from openjarvis.tools.current_datetime import describe, now_in

            configured_timezone = ""
            try:
                from openjarvis.core.config import load_config

                configured_timezone = str(
                    getattr(
                        getattr(load_config(), "system_prompt", None),
                        "timezone",
                        "",
                    )
                    or ""
                ).strip()
            except Exception:
                configured_timezone = ""
            timezone_name, _zone = resolve_timezone(configured_timezone)
            info = describe(now_in(timezone_name or ""))
            wants_time = bool(_TIME_RE.search(text))
            if hebrew:
                day = info["weekday_he"]
                y, m, d = info["date"].split("-")
                content = (
                    f"השעה עכשיו {info['time']}, יום {day}, {d}.{m}.{y}."
                    if wants_time
                    else f"היום יום {day}, {d}.{m}.{y}."
                )
            else:
                content = (
                    f"It's {info['time']} on {info['weekday']}, {info['date']}."
                    if wants_time
                    else f"Today is {info['weekday']}, {info['date']}."
                )
            return self._utility_reply(content, "current_datetime")

        expression = _expression_from(text)
        if expression is None:
            return None
        from openjarvis.tools.calculator import CalculatorTool

        try:
            result = CalculatorTool().execute(expression=expression)
        except (OverflowError, ValueError, ZeroDivisionError, RecursionError):
            result = ToolResult(tool_name="calculator", content="Error", success=False)
        value: Optional[float] = None
        if result.success:
            try:
                value = float(result.content)
            except ValueError:
                value = None
        if value is None or math.isnan(value) or math.isinf(value):
            content = (
                "אי אפשר לחשב את זה (למשל חלוקה באפס)."
                if hebrew
                else "I can't compute that (for example, division by zero)."
            )
            return self._utility_reply(content, "calculator", [result])
        content = (
            f"התוצאה: {_format_number(value)}"
            if hebrew
            else f"Result: {_format_number(value)}"
        )
        return self._utility_reply(content, "calculator", [result])

    @staticmethod
    def _utility_reply(
        content: str,
        tool: str,
        results: Optional[list[ToolResult]] = None,
    ) -> AgentResult:
        return AgentResult(
            content=content,
            tool_results=list(results or []),
            turns=1,
            metadata={"utility": tool},
        )

    @staticmethod
    def _timeout_result(
        input_text: str,
        seconds: float,
        tool_results: list[ToolResult],
        turns: int,
    ) -> AgentResult:
        """A useful, language-matched answer when the time budget is spent."""
        hebrew = _is_hebrew(extract_current_turn(input_text))
        budget = f"{seconds:.0f}"
        content = (
            f"לא הספקתי לסיים בתוך {budget} שניות. נסה שוב, או נסח את הבקשה בקצרה."
            if hebrew
            else f"I couldn't finish within {budget} seconds. Please try again "
            "or ask more briefly."
        )
        metadata: dict[str, Any] = {"timed_out": True, "timeout_seconds": seconds}
        return AgentResult(
            content=content,
            tool_results=list(tool_results),
            turns=turns,
            metadata=metadata,
        )
