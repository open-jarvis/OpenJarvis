"""Functional verification of the #1363 remediation.

Runs the patched TaskScheduler/Store/Tools standalone (only stdlib + croniter)
and asserts the four bug fixes plus the security guard.
"""

import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path

from openjarvis.scheduler.scheduler import TaskScheduler
from openjarvis.scheduler.store import SchedulerStore
from openjarvis.scheduler.tools import ScheduleTaskTool

TMP = Path(tempfile.mkdtemp(prefix="oj-1363-"))
TMP.mkdir(exist_ok=True)


def fresh_store(name: str) -> SchedulerStore:
    p = TMP / name
    if p.exists():
        p.unlink()
    return SchedulerStore(p)


class FakeSystem:
    """Stands in for JarvisSystem; records ask() calls."""

    def __init__(self):
        self.calls = []

    def ask(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        return f"ran: {prompt}"


class TestBug3OnceTimezone(unittest.TestCase):
    def test_offset_once_task_fires_at_correct_utc_moment(self):
        """17:40:00+01:00 == 16:40:00Z; due exactly then, not an hour later."""
        sched = TaskScheduler(fresh_store("b3a.db"))
        task = sched.create_task(
            "hello",
            "once",
            "2026-11-21T17:40:00+01:00",
        )
        expected = "2026-11-21T16:40:00+00:00"
        self.assertEqual(task.next_run, expected)

        # Not due one minute before
        before = "2026-11-21T16:39:00+00:00"
        self.assertEqual(sched._store.get_due_tasks(before), [])
        # Due at the exact instant
        due = sched._store.get_due_tasks(expected)
        self.assertEqual([t["id"] for t in due], [task.id])

    def test_negative_offset_fires_late_bug_fixed(self):
        """Old code: 16:40-05:00 stored raw -> '16:40' <= '21:40Z' fired 5h early."""
        sched = TaskScheduler(fresh_store("b3b.db"))
        task = sched.create_task("x", "once", "2026-11-21T16:40:00-05:00")
        self.assertEqual(task.next_run, "2026-11-21T21:40:00+00:00")
        before = "2026-11-21T21:39:00+00:00"
        self.assertEqual(sched._store.get_due_tasks(before), [])

    def test_naive_once_respects_metadata_timezone(self):
        sched = TaskScheduler(fresh_store("b3c.db"))
        task = sched.create_task(
            "x",
            "once",
            "2026-11-21T17:40:00",
            metadata={"timezone": "Europe/Madrid"},
        )
        self.assertEqual(task.next_run, "2026-11-21T16:40:00+00:00")

    def test_invalid_once_value_raises_at_creation(self):
        sched = TaskScheduler(fresh_store("b3d.db"))
        with self.assertRaises(ValueError):
            sched.create_task("x", "once", "not-a-date")

    def test_z_suffix_value(self):
        sched = TaskScheduler(fresh_store("b3e.db"))
        task = sched.create_task("x", "once", "2026-11-21T16:40:00Z")
        self.assertEqual(task.next_run, "2026-11-21T16:40:00+00:00")


class TestCronTimezone(unittest.TestCase):
    def test_cron_with_metadata_timezone(self):
        """45 7 * * * in Europe/Madrid (CET, UTC+1) -> 06:45Z."""
        sched = TaskScheduler(fresh_store("cron.db"))
        task = sched.create_task(
            "digest",
            "cron",
            "45 7 * * *",
            metadata={"timezone": "Europe/Madrid"},
        )
        # Whatever "now" is, next 07:45 Madrid must map to 06:45 UTC in winter.
        dt = datetime.fromisoformat(task.next_run)
        self.assertEqual((dt.hour, dt.minute), (6, 45))

    def test_cron_default_utc(self):
        sched = TaskScheduler(fresh_store("cron2.db"))
        task = sched.create_task("x", "cron", "45 7 * * *")
        dt = datetime.fromisoformat(task.next_run)
        self.assertEqual((dt.hour, dt.minute), (7, 45))


class TestDryRunVsRealExecution(unittest.TestCase):
    def _make_due_task(self, store, sched):
        # once task due in the past (offset normalization also exercised)
        past = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        return sched.create_task("say hello", "once", past)

    def test_no_system_still_dry_runs_but_does_not_lose_result(self):
        store = fresh_store("dry.db")
        sched = TaskScheduler(store)
        task = self._make_due_task(store, sched)
        sched._execute_task(task)
        logs = store.get_run_logs(task.id)
        self.assertEqual(len(logs), 1)
        self.assertIn("[dry-run]", logs[0]["result"])
        # documented behavior kept: once task completes even in dry-run —
        # which is exactly why `scheduler start` must now refuse to run
        # without a system (asserted at CLI level).
        self.assertEqual(store.get_task(task.id)["status"], "completed")

    def test_with_system_executes_real_prompt(self):
        store = fresh_store("real.db")
        fake = FakeSystem()
        sched = TaskScheduler(store, system=fake)
        task = self._make_due_task(store, sched)
        sched._execute_task(task)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0][0], "say hello")
        logs = store.get_run_logs(task.id)
        self.assertEqual(logs[0]["result"], "ran: say hello")
        self.assertTrue(logs[0]["success"])


class TestSecurityGuard(unittest.TestCase):
    def _tool(self, allowed=None):
        t = ScheduleTaskTool()
        t._scheduler = TaskScheduler(fresh_store(f"sec-{uuid.uuid4().hex}.db"))
        t._allowed_tools = frozenset(allowed) if allowed else None
        return t

    def test_escalation_refused(self):
        tool = self._tool(allowed={"web_search", "get_weather"})
        res = tool.execute(
            prompt="rm -rf",
            schedule_type="once",
            schedule_value="2026-11-21T17:40:00+01:00",
            tools="shell_exec,file_write",
        )
        self.assertFalse(res.success)
        self.assertIn("Refused to schedule task", res.content)
        self.assertIn("shell_exec", res.content)
        # nothing persisted
        self.assertEqual(tool._scheduler.list_tasks(), [])

    def test_subset_allowed(self):
        tool = self._tool(allowed={"web_search", "get_weather", "calculator"})
        res = tool.execute(
            prompt="weather tomorrow",
            schedule_type="once",
            schedule_value="2026-11-21T17:40:00+01:00",
            tools="web_search,calculator",
        )
        self.assertTrue(res.success)
        task = tool._scheduler.list_tasks()[0]
        self.assertEqual(task.tools, "web_search,calculator")

    def test_unwired_tool_keeps_backwards_compat(self):
        tool = self._tool(allowed=None)
        res = tool.execute(
            prompt="x",
            schedule_type="once",
            schedule_value="2026-11-21T17:40:00+01:00",
            tools="anything",
        )
        self.assertTrue(res.success)

    def test_invalid_timezone_refused(self):
        tool = self._tool(allowed=None)
        res = tool.execute(
            prompt="x",
            schedule_type="cron",
            schedule_value="45 7 * * *",
            timezone="Mars/Olympus",
        )
        self.assertFalse(res.success)
        self.assertIn("Invalid timezone", res.content)

    def test_timezone_metadata_persisted(self):
        tool = self._tool(allowed=None)
        res = tool.execute(
            prompt="x",
            schedule_type="cron",
            schedule_value="45 7 * * *",
            timezone="Europe/Madrid",
        )
        self.assertTrue(res.success)
        task = tool._scheduler.list_tasks()[0]
        self.assertEqual(task.metadata.get("timezone"), "Europe/Madrid")


if __name__ == "__main__":
    unittest.main(verbosity=2)
