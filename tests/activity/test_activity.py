"""Activity journal, bus recorder, dashboard tools, layout file and routes."""

from __future__ import annotations

import json

import pytest

from openjarvis.activity import layout as layout_mod
from openjarvis.activity.recorder import attach_activity_recorder
from openjarvis.activity.store import ActivityStore, set_activity_store
from openjarvis.core.events import EventBus, EventType
from openjarvis.tools.dashboard_tools import (
    DashboardLogTool,
    DashboardStatusTool,
    DashboardTaskStartTool,
    DashboardTaskUpdateTool,
)


@pytest.fixture
def store(tmp_path):
    s = ActivityStore(tmp_path / "activity.db")
    set_activity_store(s)
    yield s
    set_activity_store(None)


def test_task_lifecycle(store):
    task = store.start_task("Plan the week", subtitle="Calendar")
    assert task.status == "active" and task.progress is None
    task = store.update_task(
        task.id, progress=40, step="Reading calendar", note="Loaded"
    )
    assert task.progress == 40 and task.step == "Reading calendar"
    task = store.update_task(task.id, progress=0.5)
    assert task.progress == 50  # a fraction is read as a share
    task = store.update_task(task.id, status="completed", summary="3 meetings")
    assert task.status == "completed" and task.progress == 100
    messages = [e.message for e in store.events()]
    assert messages[0] == "Completed: Plan the week"
    assert "Loaded" in messages and "Started: Plan the week" in messages
    snap = store.snapshot()
    assert snap["active_tasks"] == [] and snap["tasks"][0]["summary"] == "3 meetings"
    with pytest.raises(ValueError):
        store.update_task(task.id, status="bogus")
    with pytest.raises(KeyError):
        store.update_task("missing")


def test_recorder_journals_tools_and_exchanges(store):
    bus = EventBus()
    assert attach_activity_recorder(bus, "voice")
    assert not attach_activity_recorder(bus, "voice")  # once per bus
    bus.publish(EventType.TOOL_CALL_START, {"tool": "web_search"})
    bus.publish(EventType.TOOL_CALL_END, {"tool": "web_search", "success": False})
    bus.publish(EventType.TOOL_CALL_START, {"tool": "dashboard_log"})
    bus.publish(EventType.CHAT_EXCHANGE_COMPLETED, {"user_text": "what time is it"})
    events = store.events()
    assert [(e.source, e.message) for e in reversed(events)] == [
        ("voice", "Using web search"),
        ("voice", "web search failed"),
        ("voice", "Answered: what time is it"),
    ]


def test_dashboard_tools(store):
    started = DashboardTaskStartTool().execute(title="Research GPUs")
    assert started.success
    task_id = started.metadata["task_id"]
    # Without task_id the latest running task is updated.
    upd = DashboardTaskUpdateTool().execute(progress=68, step="Comparing prices")
    assert upd.success and "68%" in upd.content
    assert DashboardLogTool().execute(message="Found 3 options").success
    assert store.get_task(task_id).log[0].message == "Found 3 options"
    status = DashboardStatusTool().execute()
    assert "Research GPUs 68% — Comparing prices" in status.content
    assert "Found 3 options" in status.content
    done = DashboardTaskUpdateTool().execute(task_id=task_id, status="completed")
    assert done.success
    assert not DashboardTaskUpdateTool().execute(step="x").success  # none running
    assert not DashboardTaskStartTool().execute(title="  ").success


def test_layout_defaults_save_and_invalid(tmp_path):
    path = tmp_path / "dashboard.json"
    layout, error = layout_mod.load_layout(path)
    assert error is None and len(layout["quick_launch"]) == 4

    layout["quick_launch"] = [
        {
            "label": "Lights",
            "icon": "zap",
            "action": {"type": "run", "target": "Lights off"},
        }
    ]
    layout_mod.save_layout(layout, path)
    loaded, error = layout_mod.load_layout(path)
    assert error is None and loaded["quick_launch"][0]["label"] == "Lights"
    assert loaded["connected_tools"]  # untouched keys kept

    bad = dict(
        loaded,
        quick_launch=[
            {"label": "x", "action": {"type": "url", "target": "file:///etc"}}
        ],
    )
    with pytest.raises(layout_mod.LayoutError):
        layout_mod.save_layout(bad, path)
    path.write_text("{not json")
    fallback, error = layout_mod.load_layout(path)
    assert (
        "not valid JSON" in error and fallback["quick_launch"][0]["label"] == "Agenda"
    )


def test_routes(store, tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from openjarvis.server.activity_routes import router

    monkeypatch.setattr(layout_mod, "layout_path", lambda: tmp_path / "dashboard.json")
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    task = store.start_task("Index notes")
    body = client.get("/v1/dashboard/activity").json()
    assert body["active_tasks"][0]["title"] == "Index notes"
    r = client.post(f"/v1/dashboard/tasks/{task.id}", json={"status": "cancelled"})
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert client.post("/v1/dashboard/tasks/nope", json={}).status_code == 404

    sysinfo = client.get("/v1/dashboard/system").json()
    assert sysinfo["available"] and 0 <= sysinfo["memory_percent"] <= 100

    layout = client.get("/v1/dashboard/layout").json()
    assert layout["error"] is None
    new = layout["layout"]
    new["footer"] = "Custom footer"
    assert client.put("/v1/dashboard/layout", json=new).status_code == 200
    saved = json.loads((tmp_path / "dashboard.json").read_text())
    assert saved["footer"] == "Custom footer"
    new["telemetry_refresh_seconds"] = 0
    assert client.put("/v1/dashboard/layout", json=new).status_code == 400


def test_ui_commands_cursor_and_open_flag(store):
    assert not store.ui_open()
    commands, cursor = store.ui_commands(-1)  # a tab opens: no replay
    assert commands == [] and store.ui_open()
    store.push_ui_command("navigate", "/agents")
    commands, latest = store.ui_commands(cursor)
    assert [(c["action"], c["target"]) for c in commands] == [("navigate", "/agents")]
    assert store.ui_commands(latest)[0] == []
    with pytest.raises(ValueError):
        store.push_ui_command("rm -rf")


def test_dashboard_open_switches_open_tab_or_opens_browser(store, monkeypatch):
    from openjarvis.tools import dashboard_tools

    opened: list[str] = []
    monkeypatch.setattr(
        dashboard_tools, "_open_in_browser", lambda url: opened.append(url) or True
    )
    tool = dashboard_tools.DashboardOpenTool()

    res = tool.execute(page="agents")  # no tab open -> browser
    assert res.success and opened and opened[0].endswith("/agents")

    _, cursor = store.ui_commands(-1)  # now a tab is polling
    res = tool.execute(page="chat")
    assert res.success and "Switched" in res.content and len(opened) == 1
    assert store.ui_commands(cursor)[0][0]["target"] == "/"
    assert not tool.execute(page="nowhere").success


def test_dashboard_customize(store, tmp_path, monkeypatch):
    from openjarvis.tools.dashboard_tools import DashboardCustomizeTool

    monkeypatch.setattr(layout_mod, "layout_path", lambda: tmp_path / "dashboard.json")
    tool = DashboardCustomizeTool()
    assert "Agenda" in tool.execute(operation="list").content
    res = tool.execute(
        operation="add", label="Weather", icon="globe", target="What's the weather?"
    )
    assert res.success
    layout, _ = layout_mod.load_layout(tmp_path / "dashboard.json")
    assert layout["quick_launch"][-1]["action"] == {
        "type": "run",
        "target": "What's the weather?",
    }
    _, cursor = store.ui_commands(-1)
    assert tool.execute(operation="remove", label="weather").success
    assert store.ui_commands(cursor - 1)[0][-1]["action"] == "reload_layout"
    assert not tool.execute(operation="remove", label="nope").success
    bad = tool.execute(
        operation="add", label="X", action_type="url", target="file:///etc/passwd"
    )
    assert not bad.success
