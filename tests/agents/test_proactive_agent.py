"""Regression tests for proactive scheduling and notification setup."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from openjarvis.agents._stubs import AgentContext
from openjarvis.agents.proactive_agent import (
    _PROACTIVE_CRON_PROMPT,
    ProactiveAgent,
    _build_notification_channel,
    register_cron,
)
from openjarvis.core.registry import ChannelRegistry
from openjarvis.scheduler.scheduler import TaskScheduler
from openjarvis.scheduler.store import SchedulerStore
from openjarvis.tools.approval_store import ApprovalStore
from openjarvis.tools.request_context import request_context


@pytest.fixture()
def scheduler(tmp_path):
    store = SchedulerStore(tmp_path / "scheduler.db")
    scheduler = TaskScheduler(store)
    yield scheduler
    scheduler.stop()
    store.close()


def _register(scheduler, *, schedule="0 5 * * *", channel="telegram:123"):
    return register_cron(
        scheduler,
        notification_channel_id=channel,
        cron_expr=schedule,
        hours_back=24,
        timezone="UTC",
    )


class TestRegisterCron:
    def test_reuses_exact_task_and_cancels_duplicates(self, scheduler):
        first = _register(scheduler)
        duplicate = scheduler.create_task(
            _PROACTIVE_CRON_PROMPT,
            "cron",
            "0 5 * * *",
            agent="proactive",
            metadata=first.metadata,
        )

        returned = _register(scheduler)

        assert returned.id in {first.id, duplicate.id}
        assert [task.id for task in scheduler.list_tasks(status="active")] == [
            returned.id
        ]
        cancelled_id = scheduler.list_tasks(status="cancelled")[0].id
        assert cancelled_id == ({first.id, duplicate.id} - {returned.id}).pop()

    def test_replaces_task_when_configuration_changes(self, scheduler):
        old = _register(scheduler, schedule="0 5 * * *", channel="telegram:old")

        new = _register(scheduler, schedule="0 7 * * *", channel="telegram:new")

        assert new.id != old.id
        assert new.schedule_value == "0 7 * * *"
        assert new.metadata["notification_channel_id"] == "telegram:new"
        assert scheduler.list_tasks(status="cancelled")[0].id == old.id

    def test_preserves_pause_across_restart(self, scheduler):
        paused = _register(scheduler)
        scheduler.pause_task(paused.id)

        returned = _register(scheduler, schedule="0 7 * * *")

        assert returned.id == paused.id
        assert returned.status == "paused"
        assert scheduler.list_tasks(status="active") == []

    def test_migrates_legacy_tasks_without_stable_key(self, scheduler):
        legacy = scheduler.create_task(
            _PROACTIVE_CRON_PROMPT,
            "cron",
            "0 5 * * *",
            agent="proactive",
            metadata={
                "notification_channel_id": "telegram:123",
                "hours_back": 24,
                "timezone": "UTC",
            },
        )

        current = _register(scheduler)

        assert current.id != legacy.id
        assert current.metadata["openjarvis_task_key"] == "proactive-daily"
        assert scheduler.list_tasks(status="cancelled")[0].id == legacy.id


@pytest.mark.parametrize(
    "requester_id",
    ["rest:key:test", "process:worker-1", "household:shared", "shared:alice"],
)
def test_proactive_shared_requester_is_rejected_before_collection(
    requester_id,
):
    engine = MagicMock()
    store = ApprovalStore(":memory:")
    agent = ProactiveAgent(
        engine=engine,
        model="test-model",
        approval_store=store,
    )
    agent._executor = MagicMock()
    result = agent.run(
        context=AgentContext(metadata={"requester_id": requester_id}),
    )
    assert result.metadata["security_denied"] is True
    agent._executor.execute.assert_not_called()
    store.close()


def test_proactive_run_falls_back_to_live_request_context():
    from openjarvis.core.types import ToolResult

    engine = MagicMock()
    store = ApprovalStore(":memory:")
    agent = ProactiveAgent(
        engine=engine,
        model="test-model",
        approval_store=store,
    )
    agent._executor = MagicMock()
    agent._executor.execute.return_value = ToolResult(
        tool_name="digest_collect",
        success=False,
        content="",
    )
    with request_context(
        requester_id="alice",
        chat_id="chat-alice",
        correlation_id="corr-live",
        owner_id="alice",
    ):
        result = agent.run()

    assert "Missing requester identity" not in result.content
    collect_call = agent._executor.execute.call_args.args[0]
    assert collect_call.requester_id == "alice"
    assert collect_call.chat_id == "chat-alice"
    assert collect_call.correlation_id == "corr-live"
    assert collect_call.owner_id == "alice"
    store.close()


class TestNotificationChannel:
    def test_telegram_is_configured_without_starting_polling(self):
        class FakeTelegram:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                self.connect = MagicMock()

        config = MagicMock()
        with (
            patch.object(ChannelRegistry, "contains", return_value=True),
            patch.object(ChannelRegistry, "get", return_value=FakeTelegram),
            patch("openjarvis.core.config.load_config", return_value=config),
            patch(
                "openjarvis.system._channel_kwargs.build_channel_kwargs",
                return_value={"bot_token": "configured-token"},
            ),
        ):
            channel = _build_notification_channel("telegram:123")

        assert channel.kwargs == {"bot_token": "configured-token"}
        channel.connect.assert_not_called()

    def test_non_telegram_channel_keeps_connect_lifecycle(self):
        class FakeChannel:
            def __init__(self, **kwargs):
                self.connect = MagicMock()

        with (
            patch.object(ChannelRegistry, "contains", return_value=True),
            patch.object(ChannelRegistry, "get", return_value=FakeChannel),
        ):
            channel = _build_notification_channel("twilio:15551234567")

        channel.connect.assert_called_once_with()

    def test_global_memory_files_are_not_loaded_by_proactive_prompt(
        self,
        tmp_path,
        monkeypatch,
    ):
        config_dir = tmp_path / ".openjarvis"
        config_dir.mkdir()
        (config_dir / "MEMORY.md").write_text(
            "PRIVATE GLOBAL MEMORY SENTINEL",
            encoding="utf-8",
        )
        (config_dir / "USER.md").write_text(
            "PRIVATE GLOBAL USER SENTINEL",
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "openjarvis.core.paths.get_config_dir",
            lambda: config_dir,
        )
        engine = MagicMock()
        agent = ProactiveAgent(
            engine,
            "test-model",
        )
        prompt = agent._build_system_prompt(
            requester_id="telegram:user:alice",
            query="hello",
        )
        assert "PRIVATE GLOBAL MEMORY SENTINEL" not in prompt
        assert "PRIVATE GLOBAL USER SENTINEL" not in prompt
