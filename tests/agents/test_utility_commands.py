"""Date/time, arithmetic and timeout behaviour without relying on the model."""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest

from openjarvis.agents._stubs import AgentContext
from openjarvis.agents._utility_commands import is_timeout_error
from openjarvis.agents.orchestrator import OrchestratorAgent
from openjarvis.tools.calculator import CalculatorTool
from openjarvis.tools.current_datetime import CurrentDateTimeTool


def _ctx():
    return AgentContext(metadata={"requester_id": "telegram:user:1"})


def _agent():
    engine = MagicMock()
    return OrchestratorAgent(engine, "m"), engine


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("מה השעה?", "השעה עכשיו"),
        ("מה התאריך היום", "היום יום"),
        ("what time is it", "It's"),
        ("what's today's date?", "Today is"),
    ],
)
def test_clock_questions_use_the_clock_not_the_model(text, needle) -> None:
    agent, engine = _agent()
    result = agent.run(text, context=_ctx())
    assert needle in result.content
    assert result.metadata["utility"] == "current_datetime"
    engine.generate.assert_not_called()


@pytest.mark.parametrize(
    ("text", "answer"),
    [
        ("כמה זה 12*7", "84"),
        ("what is 15% of 200", "30"),
        ("חשב 2^10", "1024"),
        ("12 x 7", "84"),
        ("calculate (3+4)*5", "35"),
    ],
)
def test_arithmetic_is_computed_deterministically(text, answer) -> None:
    agent, engine = _agent()
    result = agent.run(text, context=_ctx())
    assert result.content.endswith(answer)
    engine.generate.assert_not_called()


@pytest.mark.parametrize(
    "text",
    [
        "2024-01-05",
        "תדליק את האור בסלון",
        "what is the capital of France",
        "call me at 050-1234567",
        "what is 5",
    ],
)
def test_non_arithmetic_text_still_reaches_the_model(text) -> None:
    agent, engine = _agent()
    engine.generate.return_value = {"content": "model", "usage": {}}
    result = agent.run(text, context=_ctx())
    if text != "תדליק את האור בסלון":
        assert result.content == "model"


def test_division_by_zero_is_reported_not_crashed() -> None:
    agent, _ = _agent()
    assert "חלוקה באפס" in agent.run("כמה זה 5/0", context=_ctx()).content


def test_calculator_rejects_huge_powers() -> None:
    assert CalculatorTool().execute(expression="9**9**9").success is False
    assert CalculatorTool().execute(expression="2**10").content == "1024.0"


def test_current_datetime_tool_and_timezone() -> None:
    ok = CurrentDateTimeTool().execute(timezone="Asia/Jerusalem")
    assert ok.success and ok.metadata["timezone"]
    assert CurrentDateTimeTool().execute(timezone="Mars/Base").success is False


def test_clock_question_honors_configured_timezone(monkeypatch) -> None:
    from datetime import datetime
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo

    monkeypatch.setattr(
        "openjarvis.core.config.load_config",
        lambda: SimpleNamespace(
            system_prompt=SimpleNamespace(timezone="Asia/Jerusalem")
        ),
    )
    seen = []

    def fixed_now_in(timezone_name=""):
        seen.append(timezone_name)
        return datetime(2026, 12, 19, 13, 9, tzinfo=ZoneInfo("Asia/Jerusalem"))

    monkeypatch.setattr(
        "openjarvis.tools.current_datetime.now_in",
        fixed_now_in,
    )
    agent, engine = _agent()
    result = agent.run("מה השעה?", context=_ctx())
    assert result.metadata["utility"] == "current_datetime"
    assert seen == ["Asia/Jerusalem"]
    assert "13:09" in result.content
    engine.generate.assert_not_called()


def test_model_timeout_returns_a_specific_answer() -> None:
    agent, engine = _agent()
    engine.generate.side_effect = httpx.ReadTimeout("slow")
    result = agent.run("ספר לי סיפור ארוך", context=AgentContext(), timeout=60)
    assert result.metadata["timed_out"] is True
    assert "60" in result.content


def test_total_budget_is_shared_across_model_calls() -> None:
    agent, engine = _agent()
    seen: list[float] = []

    def generate(messages, **kwargs):
        seen.append(kwargs["timeout"])
        return {"content": "ok", "usage": {}}

    engine.generate.side_effect = generate
    agent.run("hello there", context=AgentContext(), timeout=30)
    assert seen and seen[0] <= 30


def test_is_timeout_error_follows_the_cause_chain() -> None:
    try:
        try:
            raise httpx.ReadTimeout("x")
        except httpx.ReadTimeout as inner:
            raise RuntimeError("wrapped") from inner
    except RuntimeError as outer:
        assert is_timeout_error(outer)
    assert not is_timeout_error(ValueError("boom"))
