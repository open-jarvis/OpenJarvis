"""Tests for Harness2NightAgent."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from openjarvis.agents._stubs import AgentResult
from openjarvis.core.registry import AgentRegistry
from openjarvis.learning.harness2.night import NightResult


def test_harness2_night_registered():
    from openjarvis.agents.harness2_night import Harness2NightAgent

    AgentRegistry.register_value("harness2_night", Harness2NightAgent)
    assert AgentRegistry.contains("harness2_night")
    assert Harness2NightAgent.agent_id == "harness2_night"


def test_harness2_night_run_delegates_to_runner():
    from openjarvis.agents.harness2_night import Harness2NightAgent

    mock_engine = MagicMock()
    night = NightResult(
        outcome="completed",
        detail="completed",
        adopted=True,
        dry_night=False,
        night_id="abc",
        after_fp="fp1",
    )
    with patch(
        "openjarvis.agents.harness2_night.Harness2NightRunner"
    ) as runner_cls:
        runner_cls.return_value.run_night.return_value = night
        agent = Harness2NightAgent(mock_engine, "test-model")
        result = agent.run("scheduled night", dry_night=False)

    assert isinstance(result, AgentResult)
    assert "completed" in result.content.casefold()
    assert result.metadata["night_id"] == "abc"
    runner_cls.return_value.run_night.assert_called_once_with(dry_night=False)


def test_harness2_night_run_honors_dry_night_kwarg():
    from openjarvis.agents.harness2_night import Harness2NightAgent

    mock_engine = MagicMock()
    night = NightResult(outcome="skipped", detail="skipped:no_task", dry_night=True)
    with patch(
        "openjarvis.agents.harness2_night.Harness2NightRunner"
    ) as runner_cls:
        runner_cls.return_value.run_night.return_value = night
        agent = Harness2NightAgent(mock_engine, "test-model")
        agent.run("probe", dry_night=True)
        runner_cls.return_value.run_night.assert_called_once_with(dry_night=True)