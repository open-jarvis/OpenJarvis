"""Tests for tool execution timeout (Phase 14.1)."""

from __future__ import annotations

import os
import subprocess
import sys
import contextvars
import threading
import time
from pathlib import Path

import pytest

from openjarvis.core.events import EventBus, EventType
from openjarvis.core.types import ToolCall, ToolResult
from openjarvis.tools._stubs import _MAX_TOOL_WORKERS, BaseTool, ToolExecutor, ToolSpec


@pytest.fixture(scope="module", autouse=True)
def _restart_bounded_tool_runner():
    from openjarvis.tools._stubs import _TOOL_RUNNER

    _TOOL_RUNNER.restart()
    yield


class SlowTool(BaseTool):
    """A tool that sleeps for a configurable duration."""

    tool_id = "slow_tool"

    def __init__(self, delay: float = 5.0):
        self._delay = delay

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="slow_tool",
            description="A tool that takes a long time.",
            timeout_seconds=1.0,  # 1-second timeout
        )

    def execute(self, **params) -> ToolResult:
        time.sleep(self._delay)
        return ToolResult(tool_name="slow_tool", content="Done", success=True)


class FastTool(BaseTool):
    """A tool that returns immediately."""

    tool_id = "fast_tool"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="fast_tool",
            description="A fast tool.",
            timeout_seconds=10.0,
        )

    def execute(self, **params) -> ToolResult:
        return ToolResult(
            tool_name="fast_tool",
            content=f"Result: {params.get('input', '')}",
            success=True,
        )


class TestToolTimeout:
    def test_shutdown_signals_running_cancel_event(self):
        from openjarvis.tools._stubs import _BoundedToolRunner
        from openjarvis.tools.request_context import set_tool_cancel_event

        runner = _BoundedToolRunner(
            max_workers=1,
            max_pending=2,
            thread_name_prefix="openjarvis-shutdown-test",
        )
        cancel_event = threading.Event()
        started = threading.Event()
        release = threading.Event()

        def blocker():
            started.set()
            release.wait(1.0)
            return ToolResult(
                tool_name="blocker",
                content="late",
                success=True,
            )

        context = contextvars.copy_context()
        context.run(set_tool_cancel_event, cancel_event)
        future = runner.submit(
            blocker,
            _context=context,
            _tool_name="blocker",
        )
        assert future is not None
        assert started.wait(1.0)
        runner.shutdown()
        assert cancel_event.wait(1.0)
        release.set()
        result = future.result(timeout=1.0)
        assert result.success

    def test_submit_rejected_after_shutdown_until_explicit_restart(self):
        from openjarvis.tools._stubs import _TOOL_RUNNER

        _TOOL_RUNNER.shutdown()
        try:
            future = _TOOL_RUNNER.submit(
                lambda: ToolResult(
                    tool_name="rejected",
                    content="should not run",
                    success=True,
                )
            )
        except RuntimeError:
            future = None
        assert future is None

        _TOOL_RUNNER.restart()
        future = _TOOL_RUNNER.submit(
            lambda: ToolResult(
                tool_name="restarted",
                content="ran",
                success=True,
            )
        )
        assert future is not None
        assert future.result(timeout=1.0).success

    def test_fast_tool_succeeds(self):
        executor = ToolExecutor([FastTool()])
        call = ToolCall(id="1", name="fast_tool", arguments='{"input": "hello"}')
        result = executor.execute(call)
        assert result.success
        assert "hello" in result.content

    def test_slow_tool_times_out(self):
        executor = ToolExecutor([SlowTool(delay=5.0)])
        call = ToolCall(id="1", name="slow_tool", arguments="{}")
        result = executor.execute(call)
        assert not result.success
        assert "timed out" in result.content

    def test_slow_tool_times_out_promptly(self):
        """execute() must return around the configured timeout, not wait
        for the slow tool to actually finish (issue #749)."""
        executor = ToolExecutor([SlowTool(delay=8.0)])
        call = ToolCall(id="1", name="slow_tool", arguments="{}")

        t0 = time.time()
        result = executor.execute(call)
        elapsed = time.time() - t0

        assert not result.success
        assert elapsed < 3.0, (
            f"execute() took {elapsed:.1f}s to return; expected it to "
            "return promptly after the 1s timeout instead of blocking "
            "until the 8s tool finished"
        )

    def test_overall_deadline_overrides_tool_spec_timeout(self):
        executor = ToolExecutor([SlowTool(delay=5.0)])
        call = ToolCall(id="deadline", name="slow_tool", arguments="{}")

        t0 = time.time()
        result = executor.execute(call, timeout_override=0.05)
        elapsed = time.time() - t0

        assert not result.success
        assert "timed out" in result.content
        assert elapsed < 1.0

    def test_execution_context_deadline_bounds_execute_without_override(self):
        from openjarvis.tools.request_context import execution_deadline

        executor = ToolExecutor([SlowTool(delay=5.0)])
        call = ToolCall(
            id="context-deadline",
            name="slow_tool",
            arguments="{}",
        )

        t0 = time.time()
        with execution_deadline(0.05):
            result = executor.execute(call)
        elapsed = time.time() - t0

        assert not result.success
        assert "timed out" in result.content
        assert elapsed < 1.0

    def test_timeout_override_is_visible_to_nested_tool_context(self):
        from openjarvis.tools.request_context import get_execution_deadline

        captured: dict = {}

        class DeadlineProbeTool(BaseTool):
            tool_id = "deadline_probe"

            @property
            def spec(self) -> ToolSpec:
                return ToolSpec(
                    name="deadline_probe",
                    description="Captures nested deadline",
                    timeout_seconds=1.0,
                )

            def execute(self, **params):
                deadline = get_execution_deadline()
                captured["deadline"] = deadline
                return ToolResult(
                    tool_name="deadline_probe",
                    content="ok",
                    success=True,
                )

        executor = ToolExecutor([DeadlineProbeTool()])
        call = ToolCall(
            id="nested-deadline",
            name="deadline_probe",
            arguments="{}",
        )
        before = time.monotonic()
        result = executor.execute(call, timeout_override=0.25)

        assert result.success
        deadline = captured.get("deadline")
        assert deadline is not None
        assert before < deadline <= before + 0.5

    def test_tool_timeout_sets_cooperative_cancel_event(self):
        captured: dict = {}

        class CooperativeSlowTool(BaseTool):
            tool_id = "cooperative_slow"

            @property
            def spec(self) -> ToolSpec:
                return ToolSpec(
                    name="cooperative_slow",
                    description="cooperatively cancellable",
                    timeout_seconds=1.0,
                )

            def execute(self, **params):
                from openjarvis.tools.request_context import get_tool_cancel_event

                event = get_tool_cancel_event()
                captured["event"] = event
                time.sleep(0.02)
                return ToolResult(
                    tool_name="cooperative_slow",
                    content="completed",
                    success=True,
                )

        executor = ToolExecutor([CooperativeSlowTool()])
        call = ToolCall(
            id="cancel",
            name="cooperative_slow",
            arguments="{}",
        )
        result = executor.execute(call, timeout_override=0.01)

        assert not result.success
        assert captured["event"].is_set()

    def test_timeout_event_emitted(self):
        bus = EventBus(record_history=True)
        executor = ToolExecutor([SlowTool(delay=5.0)], bus=bus)
        call = ToolCall(id="1", name="slow_tool", arguments="{}")
        executor.execute(call)

        timeout_events = [
            e for e in bus.history if e.event_type == EventType.TOOL_TIMEOUT
        ]
        assert len(timeout_events) == 1
        assert timeout_events[0].data["tool"] == "slow_tool"

    def test_default_timeout_used(self):
        """When ToolSpec has no timeout, the executor default is used."""

        class NoTimeoutTool(BaseTool):
            tool_id = "no_timeout"

            @property
            def spec(self):
                return ToolSpec(
                    name="no_timeout",
                    description="test",
                    timeout_seconds=0,
                )

            def execute(self, **params):
                return ToolResult(tool_name="no_timeout", content="ok")

        executor = ToolExecutor([NoTimeoutTool()], default_timeout=60.0)
        call = ToolCall(id="1", name="no_timeout", arguments="{}")
        result = executor.execute(call)
        assert result.success

    def test_timeout_seconds_on_toolspec(self):
        spec = ToolSpec(name="test", description="test", timeout_seconds=42.0)
        assert spec.timeout_seconds == 42.0

    def test_unknown_tool(self):
        executor = ToolExecutor([FastTool()])
        call = ToolCall(id="1", name="nonexistent", arguments="{}")
        result = executor.execute(call)
        assert not result.success
        assert "Unknown tool" in result.content

    def test_repeated_timeouts_use_bounded_workers(self):
        """Timed-out calls must not create one live thread per invocation."""

        class BrieflyStuckTool(SlowTool):
            @property
            def spec(self) -> ToolSpec:
                return ToolSpec(
                    name="slow_tool",
                    description="test",
                    timeout_seconds=0.01,
                )

        def live_tool_workers() -> set[threading.Thread]:
            return {
                thread
                for thread in threading.enumerate()
                if thread.name.startswith("openjarvis-tool-")
            }

        # Workers left by earlier tests may still be alive, so count only new ones.
        workers_before = live_tool_workers()
        executor = ToolExecutor([BrieflyStuckTool(delay=0.3)])
        results = [
            executor.execute(ToolCall(id=str(i), name="slow_tool", arguments="{}"))
            for i in range(24)
        ]

        workers = live_tool_workers() - workers_before
        assert len(workers) <= _MAX_TOOL_WORKERS
        # The pool is shared, so its total size is bounded even when leftover
        # workers are already alive and the new-worker count above is zero.
        assert len(live_tool_workers()) <= _MAX_TOOL_WORKERS
        assert all(not result.success for result in results)
        assert any("capacity is exhausted" in result.content for result in results)

    def test_queued_work_is_not_executed_after_saturation_deadline(self):
        """Queued work must fail closed when its submitted deadline expires."""
        from openjarvis.tools._stubs import _BoundedToolRunner
        from openjarvis.tools.request_context import execution_deadline

        runner = _BoundedToolRunner(max_workers=1, max_pending=8)
        blocker_started = threading.Event()
        release_blocker = threading.Event()
        execute_calls = 0

        def blocker() -> ToolResult:
            blocker_started.set()
            release_blocker.wait(1.0)
            return ToolResult(
                tool_name="blocker",
                content="released",
                success=True,
            )

        class QueuedTool(BaseTool):
            tool_id = "queued_deadline"

            @property
            def spec(self) -> ToolSpec:
                return ToolSpec(
                    name="queued_deadline",
                    description="Must not execute after deadline",
                    timeout_seconds=1.0,
                )

            def execute(self, **params) -> ToolResult:
                nonlocal execute_calls
                execute_calls += 1
                return ToolResult(
                    tool_name="queued_deadline",
                    content="should not execute",
                    success=True,
                )

        try:
            blocker_future = runner.submit(blocker)
            assert blocker_started.wait(1.0)

            queued_tool = QueuedTool()
            with execution_deadline(0.05):
                queued_future = runner.submit(queued_tool.execute)

            time.sleep(0.08)
            release_blocker.set()

            blocker_result = blocker_future.result(timeout=1.0)
            queued_result = queued_future.result(timeout=1.0)
        finally:
            release_blocker.set()
            runner.shutdown()

        assert blocker_result.success
        assert execute_calls == 0
        assert not queued_result.success
        assert queued_result.tool_name == "queued_deadline"
        assert "timed out" in queued_result.content.lower()
        assert queued_result.metadata.get("deadline_expired") is True

    def test_timed_out_tool_does_not_delay_process_exit(self):
        """A permanently blocked tool runs only on daemon workers."""
        source_root = Path(__file__).resolve().parents[2] / "src"
        env = {**os.environ, "PYTHONPATH": str(source_root)}
        script = """
import threading
from openjarvis.core.types import ToolCall, ToolResult
from openjarvis.tools._stubs import BaseTool, ToolExecutor, ToolSpec

block = threading.Event()
class BlockingTool(BaseTool):
    tool_id = "blocking"
    @property
    def spec(self):
        return ToolSpec(name="blocking", description="test", timeout_seconds=0.01)
    def execute(self, **params):
        block.wait()
        return ToolResult(tool_name="blocking", content="done")

result = ToolExecutor([BlockingTool()]).execute(
    ToolCall(id="1", name="blocking", arguments="{}")
)
assert not result.success
"""
        completed = subprocess.run(
            [sys.executable, "-c", script],
            env=env,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr
