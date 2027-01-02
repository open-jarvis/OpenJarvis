"""Regression tests for proactive scheduling and notification setup."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from openjarvis.agents.proactive_agent import (
    _PROACTIVE_CRON_PROMPT,
    _build_notification_channel,
    register_cron,
)
from openjarvis.core.registry import ChannelRegistry
from openjarvis.scheduler.scheduler import TaskScheduler
from openjarvis.scheduler.store import SchedulerStore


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



def test_proactive_agent_does_not_expose_record_decision(tmp_path):
    from openjarvis.agents.proactive_agent import ProactiveAgent
    from openjarvis.tools.approval_store import ApprovalStore

    store = ApprovalStore(tmp_path / "approvals.db")
    try:
        agent = ProactiveAgent(
            engine=MagicMock(),
            model="test-model",
            approval_store=store,
            notification_channel_id="",
        )

        tool_names = {tool.spec.name for tool in agent._tools}

        assert "record_decision" not in tool_names
        assert "check_permission" not in tool_names
        assert "execute_pending_actions" in tool_names
    finally:
        store.close()


def test_model_cannot_auto_approve_trivial_action(tmp_path):
    from openjarvis.agents.proactive_agent import ProactiveAgent
    from openjarvis.tools.approval_store import STATUS_PENDING, ApprovalStore

    store = ApprovalStore(tmp_path / "approvals.db")
    try:
        agent = ProactiveAgent(
            engine=MagicMock(),
            model="test-model",
            approval_store=store,
            notification_channel_id="",
        )

        agent._executor.execute = MagicMock(
            return_value=MagicMock(
                success=True,
                content="Collected test digest",
            )
        )
        agent._generate = MagicMock(
            return_value={
                "content": (
                    '[{"action_type":"email_delete",'
                    '"description":"Delete an email",'
                    '"payload":{"message_id":"test-id"},'
                    '"permission_key":"email_delete:test",'
                    '"tier":"trivial"}]'
                )
            }
        )

        result = agent.run()
        actions = store.list_pending()

        assert result.metadata["auto_executed"] == 0
        assert result.metadata["pending_approval"] == 1
        assert len(actions) == 1
        assert actions[0].status == STATUS_PENDING
    finally:
        store.close()


def test_model_cannot_reuse_remembered_permission_to_auto_approve(tmp_path):
    from openjarvis.agents.proactive_agent import ProactiveAgent
    from openjarvis.tools.approval_store import (
        DECISION_ALWAYS_APPROVE,
        STATUS_PENDING,
        ApprovalStore,
    )

    store = ApprovalStore(tmp_path / "approvals.db")
    try:
        store.set_permission(
            "email_archive:trusted-sender",
            DECISION_ALWAYS_APPROVE,
            approved=True,
        )

        agent = ProactiveAgent(
            engine=MagicMock(),
            model="test-model",
            approval_store=store,
            notification_channel_id="",
        )
        agent._executor.execute = MagicMock(
            return_value=MagicMock(success=True, content="[]")
        )
        agent._generate = MagicMock(
            return_value={
                "content": (
                    '[{"action_type":"email_delete",'
                    '"description":"Delete an email",'
                    '"payload":{"message_id":"test-id"},'
                    '"permission_key":"email_archive:trusted-sender",'
                    '"tier":"medium"}]'
                )
            }
        )

        result = agent.run()
        actions = store.list_pending()

        assert result.metadata["auto_executed"] == 0
        assert result.metadata["pending_approval"] == 1
        assert len(actions) == 1
        assert actions[0].status == STATUS_PENDING
    finally:
        store.close()


def test_model_cannot_reuse_remembered_deny_permission_to_suppress_action(tmp_path):
    from openjarvis.agents.proactive_agent import ProactiveAgent
    from openjarvis.tools.approval_store import (
        DECISION_ALWAYS_DENY,
        STATUS_PENDING,
        ApprovalStore,
    )

    store = ApprovalStore(tmp_path / "approvals.db")
    try:
        store.set_permission(
            "email_archive:trusted-sender",
            DECISION_ALWAYS_DENY,
            approved=False,
        )

        agent = ProactiveAgent(
            engine=MagicMock(),
            model="test-model",
            approval_store=store,
            notification_channel_id="",
        )
        agent._executor.execute = MagicMock(
            return_value=MagicMock(success=True, content="[]")
        )
        agent._generate = MagicMock(
            return_value={
                "content": (
                    '[{"action_type":"email_delete",'
                    '"description":"Delete an email",'
                    '"payload":{"message_id":"test-id"},'
                    '"permission_key":"email_archive:trusted-sender",'
                    '"tier":"medium"}]'
                )
            }
        )

        result = agent.run()
        actions = store.list_pending()

        assert result.metadata["auto_executed"] == 0
        assert result.metadata["pending_approval"] == 1
        assert len(actions) == 1
        assert actions[0].status == STATUS_PENDING
    finally:
        store.close()
