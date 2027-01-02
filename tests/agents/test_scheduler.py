"""Tests for AgentScheduler tick scheduling."""

from __future__ import annotations

import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def manager():
    from openjarvis.agents.manager import AgentManager

    with tempfile.TemporaryDirectory() as tmpdir:
        mgr = AgentManager(db_path=str(Path(tmpdir) / "agents.db"))
        yield mgr
        mgr.close()


class TestSchedulerBasic:
    def test_create_scheduler(self, manager):
        from openjarvis.agents.scheduler import AgentScheduler

        executor = MagicMock()
        scheduler = AgentScheduler(manager=manager, executor=executor)
        assert scheduler is not None

    def test_register_agent_with_interval(self, manager):
        from openjarvis.agents.scheduler import AgentScheduler

        executor = MagicMock()
        scheduler = AgentScheduler(manager=manager, executor=executor)

        agent = manager.create_agent(
            name="test",
            agent_type="monitor_operative",
            config={"schedule_type": "interval", "schedule_value": 60},
        )
        scheduler.register_agent(agent["id"])
        assert agent["id"] in scheduler.registered_agents

    def test_register_agent_with_cron(self, manager):
        from openjarvis.agents.scheduler import AgentScheduler

        executor = MagicMock()
        scheduler = AgentScheduler(manager=manager, executor=executor)

        agent = manager.create_agent(
            name="test",
            agent_type="monitor_operative",
            config={"schedule_type": "cron", "schedule_value": "0 9 * * *"},
        )
        scheduler.register_agent(agent["id"])
        assert agent["id"] in scheduler.registered_agents

    def test_cron_uses_agent_timezone(self, manager, monkeypatch):
        from openjarvis.agents import scheduler as scheduler_module
        from openjarvis.agents.scheduler import AgentScheduler

        fixed_now = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc).timestamp()
        monkeypatch.setattr(scheduler_module.time, "time", lambda: fixed_now)
        scheduler = AgentScheduler(manager=manager, executor=MagicMock())
        agent = manager.create_agent(
            name="timezone-agent",
            config={
                "schedule_type": "cron",
                "schedule_value": "0 5 * * *",
                "timezone": "America/Los_Angeles",
            },
        )

        scheduler.register_agent(agent["id"])

        expected = datetime(2026, 1, 15, 13, 0, tzinfo=timezone.utc).timestamp()
        assert scheduler._agents[agent["id"]]["next_fire"] == expected
        assert scheduler._agents[agent["id"]]["timezone"] == "America/Los_Angeles"

    def test_missing_croniter_fails_loudly(self, monkeypatch):
        import builtins

        from openjarvis.agents.scheduler import _next_cron_fire

        real_import = builtins.__import__

        def without_croniter(name, *args, **kwargs):
            if name == "croniter":
                raise ImportError("blocked for test")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", without_croniter)
        with pytest.raises(RuntimeError, match="croniter is required"):
            _next_cron_fire("0 5 * * *", now=0)

    def test_deregister_agent(self, manager):
        from openjarvis.agents.scheduler import AgentScheduler

        executor = MagicMock()
        scheduler = AgentScheduler(manager=manager, executor=executor)

        agent = manager.create_agent(
            name="test",
            agent_type="monitor_operative",
            config={"schedule_type": "interval", "schedule_value": 60},
        )
        scheduler.register_agent(agent["id"])
        scheduler.deregister_agent(agent["id"])
        assert agent["id"] not in scheduler.registered_agents

    def test_manual_schedule_not_auto_registered(self, manager):
        from openjarvis.agents.scheduler import AgentScheduler

        executor = MagicMock()
        scheduler = AgentScheduler(manager=manager, executor=executor)

        agent = manager.create_agent(
            name="test",
            agent_type="monitor_operative",
            config={"schedule_type": "manual"},
        )
        scheduler.register_agent(agent["id"])
        # Manual agents are registered but never auto-fired
        assert agent["id"] in scheduler.registered_agents

    def test_start_stop(self, manager):
        from openjarvis.agents.scheduler import AgentScheduler

        executor = MagicMock()
        scheduler = AgentScheduler(manager=manager, executor=executor)
        scheduler.start()
        assert scheduler.is_running
        scheduler.stop()
        assert not scheduler.is_running

    def test_tick_fires_executor(self, manager):
        from openjarvis.agents.scheduler import AgentScheduler

        executor = MagicMock()
        scheduler = AgentScheduler(
            manager=manager, executor=executor, tick_interval=0.1
        )

        agent = manager.create_agent(
            name="test",
            agent_type="monitor_operative",
            config={"schedule_type": "interval", "schedule_value": 0},
        )
        scheduler.register_agent(agent["id"])
        scheduler.start()
        time.sleep(0.5)
        scheduler.stop()

        assert executor.execute_tick.call_count >= 1
        executor.execute_tick.assert_called_with(agent["id"])

    def test_two_phase_stop_retains_and_drains_active_worker(self, manager):
        """Shutdown quiesces later ticks and can wait again after cancellation."""

        from openjarvis.agents.scheduler import AgentScheduler

        started = threading.Event()
        release = threading.Event()
        calls: list[str] = []

        class _BlockingExecutor:
            def execute_tick(self, agent_id):
                calls.append(agent_id)
                started.set()
                release.wait(timeout=2)

        scheduler = AgentScheduler(
            manager=manager,
            executor=_BlockingExecutor(),
            tick_interval=0.01,
            max_workers=1,
        )
        agents = [
            manager.create_agent(
                name=f"test-{index}",
                agent_type="monitor_operative",
                config={"schedule_type": "interval", "schedule_value": 0},
            )
            for index in range(2)
        ]
        for agent in agents:
            scheduler.register_agent(agent["id"])

        scheduler.start()
        assert started.wait(timeout=1)
        scheduler.request_stop()
        assert scheduler.wait_stopped(timeout=0.01) is False
        assert scheduler._thread is not None

        release.set()
        assert scheduler.wait_stopped(timeout=1) is True
        assert scheduler._thread is None
        assert calls == [agents[0]["id"]]

    def test_slow_tick_does_not_block_next_due_agent(self, manager):
        """A blocked tick must not delay another due agent's tick."""

        from openjarvis.agents.scheduler import AgentScheduler

        first_started = threading.Event()
        second_started = threading.Event()
        release_first = threading.Event()
        agents = [
            manager.create_agent(
                name=f"test-{index}",
                agent_type="monitor_operative",
                config={"schedule_type": "interval", "schedule_value": 0},
            )
            for index in range(2)
        ]
        first_id = agents[0]["id"]

        class _BlockingExecutor:
            def execute_tick(self, agent_id):
                if agent_id == first_id:
                    first_started.set()
                    release_first.wait(timeout=5)
                else:
                    second_started.set()

        # Long tick interval: the loop checks due agents exactly once.
        scheduler = AgentScheduler(
            manager=manager,
            executor=_BlockingExecutor(),
            tick_interval=60,
        )
        for agent in agents:
            scheduler.register_agent(agent["id"])

        scheduler.start()
        try:
            assert first_started.wait(timeout=2)
            assert second_started.wait(timeout=2), (
                "second agent tick waited for the blocked first tick"
            )
            assert not release_first.is_set()
        finally:
            release_first.set()
            scheduler.stop(timeout=5)

    def test_in_flight_agent_is_not_enqueued_again(self, manager):
        """A due agent whose tick is still blocked must not get a second tick."""

        from openjarvis.agents.scheduler import AgentScheduler

        started = threading.Event()
        release = threading.Event()

        def _block(agent_id):
            started.set()
            release.wait(timeout=5)

        executor = MagicMock()
        executor.execute_tick.side_effect = _block
        agent = manager.create_agent(
            name="test",
            agent_type="monitor_operative",
            config={"schedule_type": "interval", "schedule_value": 0},
        )
        scheduler = AgentScheduler(manager=manager, executor=executor, tick_interval=60)
        scheduler.register_agent(agent["id"])

        try:
            scheduler._check_due_agents()
            assert started.wait(timeout=2)
            for _ in range(5):
                scheduler._check_due_agents()
            assert executor.execute_tick.call_count == 1
        finally:
            release.set()
            assert scheduler._wait_for_idle(timeout=5)
            scheduler.request_stop()

    def test_reconcile_runs_while_tick_blocked(self, manager):
        """Stall reconcile must run even when a tick blocks."""

        from openjarvis.agents.scheduler import AgentScheduler

        tick_started = threading.Event()
        release = threading.Event()
        reconciled = threading.Event()

        class _BlockingExecutor:
            def execute_tick(self, agent_id):
                tick_started.set()
                release.wait(timeout=5)

        scheduler = AgentScheduler(
            manager=manager, executor=_BlockingExecutor(), tick_interval=0.01
        )
        scheduler._reconcile = MagicMock(side_effect=lambda: reconciled.set())
        agent = manager.create_agent(
            name="test",
            agent_type="monitor_operative",
            config={"schedule_type": "interval", "schedule_value": 0},
        )
        scheduler.register_agent(agent["id"])

        scheduler.start()
        try:
            assert tick_started.wait(timeout=2)
            assert reconciled.wait(timeout=2), (
                "reconcile did not run while tick was blocked"
            )
            assert not release.is_set()
        finally:
            release.set()
            scheduler.stop(timeout=5)

    def test_tick_completions_from_threads_count_exactly(self, manager):
        """Concurrent completions trigger learning once per threshold.

        No counts may be lost.
        """
        from openjarvis.agents.scheduler import AgentScheduler
        from openjarvis.core.events import EventType

        published = []

        class _RecordingBus:
            def publish(self, event_type, data):
                published.append((event_type, data))

        scheduler = AgentScheduler(
            manager=manager, executor=MagicMock(), event_bus=_RecordingBus()
        )
        agent = manager.create_agent(
            name="test",
            agent_type="monitor_operative",
            config={"learning_enabled": True, "learning_schedule": "every_5_ticks"},
        )
        agent_id = agent["id"]
        threads_n, calls_each = 8, 13
        barrier = threading.Barrier(threads_n)

        def _work():
            barrier.wait()
            for _ in range(calls_each):
                scheduler._on_tick_completed(agent_id)

        threads = [threading.Thread(target=_work) for _ in range(threads_n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        # 104 calls with threshold 5 -> 20 triggers, remainder 4.
        learning = [e for e in published if e[0] == EventType.AGENT_LEARNING_STARTED]
        assert len(learning) == 20
        assert all(e[1] == {"agent_id": agent_id} for e in learning)
        assert scheduler._tick_counts[agent_id] == 4

    def test_skips_paused_agents(self, manager):
        from openjarvis.agents.scheduler import AgentScheduler

        executor = MagicMock()
        scheduler = AgentScheduler(
            manager=manager, executor=executor, tick_interval=0.1
        )

        agent = manager.create_agent(
            name="test",
            agent_type="monitor_operative",
            config={"schedule_type": "interval", "schedule_value": 0},
        )
        manager.pause_agent(agent["id"])
        scheduler.register_agent(agent["id"])
        scheduler.start()
        time.sleep(0.3)
        scheduler.stop()

        executor.execute_tick.assert_not_called()
