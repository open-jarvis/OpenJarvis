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


# ---------------------------------------------------------------------------
# Opening and customizing the interface
# ---------------------------------------------------------------------------

# Page names Jarvis can open -> app paths.
PAGES = {
    "overview": "/dashboard",
    "dashboard": "/dashboard",
    "chat": "/",
    "agents": "/agents",
    "integrations": "/data-sources",
    "settings": "/settings",
    "memory": "/settings",
    "system": "/logs",
    "logs": "/logs",
}

SECTIONS = ("quick_launch", "connected_tools", "environments")


def interface_url(path: str = "/dashboard") -> str:
    """URL of the web interface served by ``jarvis serve``."""
    host, port = "127.0.0.1", 8000
    try:
        from openjarvis.core.config import load_config

        server = load_config().server
        host = str(server.host or host)
        port = int(server.port or port)
    except Exception:
        pass
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    return f"http://{host}:{port}{path}"


def _open_in_browser(url: str) -> bool:
    import os
    import shutil
    import subprocess

    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    if shutil.which("xdg-open") is None:
        return False
    subprocess.Popen(
        ["xdg-open", url],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return True


@ToolRegistry.register("dashboard_open")
class DashboardOpenTool(_DashboardTool):
    tool_id = "dashboard_open"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description=(
                "Open or show your own interface (the OpenJarvis dashboard / "
                "front end / web UI) on the user's screen. If it is already "
                "open, switches it to the requested page instead of opening a "
                "new window. Use this, not obsidian_open or open_app, whenever "
                "the user asks for your interface, dashboard or front end."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "page": {
                        "type": "string",
                        "enum": sorted(set(PAGES)),
                        "description": "Page to show; default 'overview'.",
                    },
                },
            },
            category="dashboard",
        )

    def execute(self, **params: Any) -> ToolResult:
        page = str(params.get("page") or "overview").strip().lower()
        path = PAGES.get(page)
        if path is None:
            return self._result(
                f"Unknown page {page!r}; use one of {', '.join(sorted(PAGES))}.",
                ok=False,
            )
        if self.store.ui_open():
            self.store.push_ui_command("navigate", path)
            return self._result(f"Switched the open interface to the {page} page.")
        url = interface_url(path)
        try:
            opened = _open_in_browser(url)
        except OSError as exc:
            return self._result(f"Could not open the browser: {exc}", ok=False)
        if not opened:
            return self._result(
                f"No desktop session to open a browser from; the interface is at {url}",
                ok=False,
            )
        return self._result(f"Opened the interface ({page}) in the browser: {url}")


@ToolRegistry.register("dashboard_customize")
class DashboardCustomizeTool(_DashboardTool):
    tool_id = "dashboard_customize"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description=(
                "List, add or remove buttons on your dashboard interface. "
                "Sections: quick_launch (command buttons), connected_tools "
                "(tool cards), environments (page tiles). A button's action "
                "is 'run' (sends target to you as a request), 'prefill' (types "
                "target into the command box), 'navigate' (app page like "
                "/agents) or 'url' (web link). For a button that asks you "
                "something, use action_type 'run' and put the full request in "
                'target, e.g. "What\'s the weather today?". Pick the icon '
                "that fits the topic. Use operation 'list' to see what exists."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "operation": {"type": "string", "enum": ["list", "add", "remove"]},
                    "section": {"type": "string", "enum": list(SECTIONS)},
                    "label": {
                        "type": "string",
                        "description": "Button text (to add, or which one to remove).",
                    },
                    "subtitle": {"type": "string"},
                    "icon": {
                        "type": "string",
                        "description": (
                            "One of activity, bot, brain, calendar, code, cpu, "
                            "database, file, folder, github, globe, mail, mic, "
                            "music, notebook, plug, search, server, terminal, "
                            "wrench, zap."
                        ),
                    },
                    "action_type": {
                        "type": "string",
                        "enum": ["run", "prefill", "navigate", "url"],
                    },
                    "target": {
                        "type": "string",
                        "description": "Request text, page path or URL for the action.",
                    },
                },
                "required": ["operation"],
            },
            category="dashboard",
        )

    def execute(self, **params: Any) -> ToolResult:
        from openjarvis.activity import layout as layouts

        operation = str(params.get("operation") or "list")
        layout, error = layouts.load_layout()
        if error:
            return self._result(
                f"The layout file has an error, fix it first: {error}", ok=False
            )
        if operation == "list":
            lines = []
            for section in SECTIONS:
                items = layout.get(section) or []
                lines.append(f"{section}:")
                for item in items:
                    action = item.get("action") or {}
                    lines.append(
                        f"- {item.get('label')} ({action.get('type', '-')}: "
                        f"{action.get('target', '')})"
                    )
            return self._result("\n".join(lines))

        section = str(params.get("section") or "quick_launch")
        if section not in SECTIONS:
            return self._result(
                f"section must be one of {', '.join(SECTIONS)}", ok=False
            )
        label = str(params.get("label") or "").strip()
        if not label:
            return self._result("label is required", ok=False)
        items = list(layout.get(section) or [])

        if operation == "remove":
            kept = [
                i for i in items if str(i.get("label", "")).lower() != label.lower()
            ]
            if len(kept) == len(items):
                return self._result(f"No {section} button named {label!r}.", ok=False)
            layout[section] = kept
            verb = "Removed"
        elif operation == "add":
            target = str(params.get("target") or "").strip()
            item: dict[str, Any] = {"label": label}
            if params.get("subtitle"):
                item["subtitle"] = str(params["subtitle"])
            item["icon"] = str(params.get("icon") or "zap")
            if target:
                item["action"] = {
                    "type": str(params.get("action_type") or "run"),
                    "target": target,
                }
            items = [
                i for i in items if str(i.get("label", "")).lower() != label.lower()
            ]
            layout[section] = items + [item]
            verb = "Added"
        else:
            return self._result("operation must be list, add or remove", ok=False)

        try:
            layouts.save_layout(layout)
        except layouts.LayoutError as exc:
            return self._result(f"Not saved: {exc}", ok=False)
        self.store.push_ui_command("reload_layout")
        return self._result(f"{verb} {label!r} in {section}.")
