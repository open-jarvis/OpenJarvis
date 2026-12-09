"""Tools that let Jarvis use his Overview dashboard.

Jarvis reports multi-step jobs as tasks (title, progress, current step) and
notes to the activity journal, and can read the dashboard back: what is
running, recent activity, and this computer's load.
"""

from __future__ import annotations

from typing import Any, Optional

from openjarvis.activity.store import (
    TASK_STATUSES,
    ActivityStore,
    get_activity_store,
    process_source,
)
from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec


class _DashboardTool(BaseTool):
    def __init__(self, store: Optional[ActivityStore] = None) -> None:
        self._store = store

    @property
    def store(self) -> ActivityStore:
        return self._store or get_activity_store()

    def _result(self, content: str, ok: bool = True, **metadata: Any) -> ToolResult:
        return ToolResult(
            tool_name=self.tool_id, success=ok, content=content, metadata=metadata
        )

    def _task_id(self, params: dict[str, Any]) -> Optional[str]:
        task_id = str(params.get("task_id") or "").strip()
        if task_id:
            return task_id
        task = self.store.latest_active_task(process_source()) or (
            self.store.latest_active_task()
        )
        return task.id if task else None


@ToolRegistry.register("dashboard_task_start")
class DashboardTaskStartTool(_DashboardTool):
    tool_id = "dashboard_task_start"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description=(
                "Show a job on the user's dashboard 'In progress' panel. Call it "
                "at the start of any job that takes several steps or tool calls, "
                "then report progress with dashboard_task_update. Returns the "
                "task id."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Short name of the job, e.g. 'Plan the week'.",
                    },
                    "subtitle": {
                        "type": "string",
                        "description": "Optional category, e.g. 'Research / web'.",
                    },
                },
                "required": ["title"],
            },
            category="dashboard",
        )

    def execute(self, **params: Any) -> ToolResult:
        try:
            task = self.store.start_task(
                str(params.get("title") or ""),
                subtitle=str(params.get("subtitle") or ""),
                source=process_source(),
            )
        except ValueError as exc:
            return self._result(str(exc), ok=False)
        return self._result(
            f"Task started on the dashboard: {task.id}", task_id=task.id
        )


@ToolRegistry.register("dashboard_task_update")
class DashboardTaskUpdateTool(_DashboardTool):
    tool_id = "dashboard_task_update"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description=(
                "Update the dashboard task: progress (0-100), the current step, "
                "a log line, or finish it with status 'completed' or 'failed'. "
                "Without task_id it updates your latest running task."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "Optional task id."},
                    "progress": {
                        "type": "number",
                        "description": "Percent done, 0-100.",
                    },
                    "step": {
                        "type": "string",
                        "description": "What you are doing now.",
                    },
                    "note": {
                        "type": "string",
                        "description": "A line for the execution log.",
                    },
                    "status": {
                        "type": "string",
                        "enum": list(TASK_STATUSES),
                        "description": "Set 'completed' or 'failed' when done.",
                    },
                    "summary": {
                        "type": "string",
                        "description": "One-line result when finishing.",
                    },
                },
            },
            category="dashboard",
        )

    def execute(self, **params: Any) -> ToolResult:
        task_id = self._task_id(params)
        if task_id is None:
            return self._result(
                "No running dashboard task; start one with dashboard_task_start.",
                ok=False,
            )
        try:
            task = self.store.update_task(
                task_id,
                progress=params.get("progress"),
                step=params.get("step"),
                note=params.get("note"),
                status=params.get("status") or None,
                summary=params.get("summary"),
            )
        except KeyError:
            return self._result(f"Unknown task id: {task_id}", ok=False)
        except ValueError as exc:
            return self._result(str(exc), ok=False)
        pct = "?" if task.progress is None else f"{task.progress:.0f}%"
        return self._result(
            f"Task {task.id} is {task.status} ({pct}).", task_id=task.id
        )


@ToolRegistry.register("dashboard_log")
class DashboardLogTool(_DashboardTool):
    tool_id = "dashboard_log"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description=(
                "Post a line to the dashboard event stream, e.g. a finding or a "
                "reminder the user should see later. While a dashboard task is "
                "running it also goes in that task's execution log."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "message": {"type": "string"},
                    "level": {
                        "type": "string",
                        "enum": ["info", "success", "warning", "error"],
                    },
                },
                "required": ["message"],
            },
            category="dashboard",
        )

    def execute(self, **params: Any) -> ToolResult:
        # While a task is running here, the line also joins its execution log.
        running = self.store.latest_active_task(process_source())
        try:
            self.store.log(
                str(params.get("message") or ""),
                source=process_source(),
                level=str(params.get("level") or "info"),
                task_id=running.id if running else None,
            )
        except ValueError as exc:
            return self._result(str(exc), ok=False)
        return self._result("Posted to the dashboard.")


@ToolRegistry.register("dashboard_status")
class DashboardStatusTool(_DashboardTool):
    tool_id = "dashboard_status"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description=(
                "Read your dashboard: running and recent tasks, the latest "
                "activity across chat, voice and Discord, and this computer's "
                "CPU, memory and disk use."
            ),
            parameters={"type": "object", "properties": {}},
            category="dashboard",
        )

    def execute(self, **params: Any) -> ToolResult:
        from openjarvis.activity.system_stats import system_snapshot

        lines: list[str] = []
        active = [t for t in self.store.active_tasks() if not t.stale]
        lines.append("Running tasks:" if active else "Running tasks: none")
        for t in active:
            pct = "" if t.progress is None else f" {t.progress:.0f}%"
            step = f" — {t.step}" if t.step else ""
            lines.append(f"- [{t.id}] {t.title}{pct}{step}")
        done = [t for t in self.store.tasks(5) if t.status != "active"]
        if done:
            lines.append("Recent tasks:")
            lines += [f"- {t.title}: {t.status}" for t in done]
        events = self.store.events(8)
        if events:
            lines.append("Recent activity (newest first):")
            lines += [f"- ({e.source}) {e.message}" for e in events]
        stats = system_snapshot()
        if stats.get("available"):
            disk = stats.get("disk_percent")
            lines.append(
                f"Computer: CPU {stats['cpu_percent']:.0f}%, memory "
                f"{stats['memory_percent']:.0f}%"
                + (f", home disk {disk:.0f}% full" if disk is not None else "")
            )
        return self._result("\n".join(lines))
