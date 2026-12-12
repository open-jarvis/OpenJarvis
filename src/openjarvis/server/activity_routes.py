"""Overview dashboard API: activity journal, host metrics, editable layout."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel

from openjarvis.activity import layout as layouts
from openjarvis.activity.store import TASK_STATUSES, get_activity_store
from openjarvis.activity.system_stats import system_snapshot

router = APIRouter(prefix="/v1/dashboard", tags=["dashboard"])


@router.get("/activity")
def get_activity(events: int = 30, tasks: int = 10) -> Dict[str, Any]:
    return get_activity_store().snapshot(
        events=max(1, min(events, 200)), tasks=max(1, min(tasks, 50))
    )


class TaskUpdate(BaseModel):
    status: Optional[str] = None
    note: Optional[str] = None


@router.post("/tasks/{task_id}")
def update_task(task_id: str, req: TaskUpdate) -> Dict[str, Any]:
    if req.status is not None and req.status not in TASK_STATUSES:
        raise HTTPException(400, f"status must be one of {', '.join(TASK_STATUSES)}")
    try:
        task = get_activity_store().update_task(
            task_id, status=req.status, note=req.note
        )
    except KeyError:
        raise HTTPException(404, "task not found") from None
    return task.to_dict()


@router.get("/ui-commands")
def get_ui_commands(after: int = -1) -> Dict[str, Any]:
    """Polled by open dashboard tabs: what Jarvis asked the interface to do."""
    commands, latest = get_activity_store().ui_commands(after)
    return {"commands": commands, "latest_id": latest}


@router.get("/system")
def get_system() -> Dict[str, Any]:
    return system_snapshot()


def _enabled_tools() -> list[str]:
    """Tool names enabled in config.toml, for the connected-tool status dots."""
    try:
        from openjarvis.core.config import load_config

        enabled = load_config().tools.enabled
    except Exception:
        return []
    if isinstance(enabled, str):
        enabled = enabled.split(",")
    return [str(name).strip() for name in enabled or [] if str(name).strip()]


def _layout_response(layout: Dict[str, Any], error: Optional[str]) -> Dict[str, Any]:
    return {
        "layout": layout,
        "path": str(layouts.layout_path()),
        "error": error,
        "enabled_tools": _enabled_tools(),
    }


@router.get("/layout")
def get_layout() -> Dict[str, Any]:
    layout, error = layouts.load_layout()
    return _layout_response(layout, error)


@router.put("/layout")
def put_layout(layout: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    try:
        saved = layouts.save_layout(layout)
    except layouts.LayoutError as exc:
        raise HTTPException(400, str(exc)) from None
    return _layout_response(saved, None)


@router.post("/layout/reset")
def post_layout_reset() -> Dict[str, Any]:
    return _layout_response(layouts.reset_layout(), None)
