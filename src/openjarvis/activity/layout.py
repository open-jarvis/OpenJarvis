"""User-editable layout of the Overview dashboard.

Lives in ``<config dir>/dashboard.json``. Edit it by hand or from the
Customize dialog on the Overview page; the server re-reads it on every
request, so changes show up on the next refresh without a restart.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Optional

ACTION_TYPES = ("navigate", "url", "run", "prefill")

_HELP = (
    "OpenJarvis dashboard layout. Edit freely; invalid files fall back to the "
    "defaults and the Overview shows why. Actions: {type: navigate, target: "
    "'/agents'} opens a page; {type: url, target: 'https://…'} opens a link; "
    "{type: run, target: 'text'} sends text to Jarvis in Chat; {type: "
    "prefill, target: 'text'} puts text in the command deck to finish. "
    "'requires' lists tool names that must be enabled for the green dot. "
    "Icons: activity, bot, brain, calendar, code, cpu, database, file, folder, "
    "github, globe, mail, mic, music, notebook, plug, search, server, "
    "terminal, wrench, zap."
)

DEFAULT_LAYOUT: dict[str, Any] = {
    "_help": _HELP,
    "version": 1,
    "hero": {
        "eyebrow": "Cognitive command interface",
        "tagline": (
            "One command surface for thought, execution, and observation. "
            "Your local intelligence interface is standing by."
        ),
    },
    "connected_tools": [
        {
            "label": "Google",
            "subtitle": "Calendar & Gmail",
            "icon": "calendar",
            "requires": ["calendar_get_events_today", "gmail_list_unread"],
            "action": {"type": "navigate", "target": "/data-sources"},
        },
        {
            "label": "Obsidian",
            "subtitle": "Vault notes",
            "icon": "notebook",
            "requires": ["obsidian_read_note"],
            "action": {"type": "prefill", "target": "Find my Obsidian notes about "},
        },
        {
            "label": "Terminal",
            "subtitle": "Local shell",
            "icon": "terminal",
            "requires": ["shell_exec"],
            "action": {"type": "prefill", "target": "In the terminal, "},
        },
        {
            "label": "Desktop",
            "subtitle": "Apps & media",
            "icon": "music",
            "requires": ["open_app", "play_music"],
            "action": {"type": "prefill", "target": "Play "},
        },
    ],
    "quick_launch": [
        {
            "label": "Agenda",
            "subtitle": "Today's calendar",
            "icon": "calendar",
            "action": {"type": "run", "target": "What's on my calendar today?"},
        },
        {
            "label": "Inbox",
            "subtitle": "Unread email",
            "icon": "mail",
            "action": {"type": "run", "target": "Summarize my unread email."},
        },
        {
            "label": "Research",
            "subtitle": "Web search",
            "icon": "search",
            "action": {"type": "prefill", "target": "Research "},
        },
        {
            "label": "Diagnostics",
            "subtitle": "System scan",
            "icon": "activity",
            "action": {
                "type": "run",
                "target": (
                    "Check this computer's health: disk space, memory use and "
                    "load. Track it as a dashboard task while you work."
                ),
            },
        },
    ],
    "environments": [
        {
            "label": "Chat",
            "subtitle": "Talk to Jarvis with your tools and memory.",
            "action": {"type": "navigate", "target": "/"},
        },
        {
            "label": "Agents",
            "subtitle": "Background agents, their tasks and schedules.",
            "action": {"type": "navigate", "target": "/agents"},
        },
        {
            "label": "Integrations",
            "subtitle": "Connect and sync Google, Obsidian and more.",
            "action": {"type": "navigate", "target": "/data-sources"},
        },
    ],
    "telemetry_refresh_seconds": 5,
    "footer": "OpenJarvis / local node",
}

_MAX_ITEMS = 12
_MAX_BYTES = 64 * 1024


class LayoutError(ValueError):
    """The layout file or a submitted layout is not valid."""


def layout_path() -> Path:
    from openjarvis.core.config import get_config_dir

    return Path(get_config_dir()) / "dashboard.json"


def default_layout() -> dict[str, Any]:
    return copy.deepcopy(DEFAULT_LAYOUT)


def _text(
    item: dict[str, Any], key: str, where: str, *, required: bool = False
) -> None:
    value = item.get(key)
    if value is None and not required:
        return
    if not isinstance(value, str) or (required and not value.strip()):
        raise LayoutError(f"{where}.{key} must be a non-empty string")
    if len(value) > 400:
        raise LayoutError(f"{where}.{key} is longer than 400 characters")


def _check_action(action: Any, where: str) -> None:
    if not isinstance(action, dict):
        raise LayoutError(f"{where}.action must be an object")
    kind = action.get("type")
    if kind not in ACTION_TYPES:
        raise LayoutError(
            f"{where}.action.type must be one of {', '.join(ACTION_TYPES)}"
        )
    target = action.get("target")
    if not isinstance(target, str) or not target.strip():
        raise LayoutError(f"{where}.action.target must be a non-empty string")
    if kind == "url" and not target.startswith(("https://", "http://")):
        raise LayoutError(f"{where}.action.target must start with http:// or https://")
    if kind == "navigate" and not target.startswith("/"):
        raise LayoutError(f"{where}.action.target must be an app path such as /agents")


def _check_items(layout: dict[str, Any], key: str) -> None:
    items = layout.get(key)
    if items is None:
        return
    if not isinstance(items, list):
        raise LayoutError(f"{key} must be a list")
    if len(items) > _MAX_ITEMS:
        raise LayoutError(f"{key} has more than {_MAX_ITEMS} entries")
    for i, item in enumerate(items):
        where = f"{key}[{i}]"
        if not isinstance(item, dict):
            raise LayoutError(f"{where} must be an object")
        _text(item, "label", where, required=True)
        _text(item, "subtitle", where)
        _text(item, "icon", where)
        if "action" in item:
            _check_action(item["action"], where)
        requires = item.get("requires", [])
        if not isinstance(requires, list) or not all(
            isinstance(r, str) for r in requires
        ):
            raise LayoutError(f"{where}.requires must be a list of tool names")


def validate_layout(layout: Any) -> dict[str, Any]:
    """Return ``layout`` if valid, else raise :class:`LayoutError`."""
    if not isinstance(layout, dict):
        raise LayoutError("the layout must be a JSON object")
    for key in ("connected_tools", "quick_launch", "environments"):
        _check_items(layout, key)
    hero = layout.get("hero", {})
    if not isinstance(hero, dict):
        raise LayoutError("hero must be an object")
    _text(hero, "eyebrow", "hero")
    _text(hero, "tagline", "hero")
    _text(layout, "footer", "layout")
    refresh = layout.get("telemetry_refresh_seconds", 5)
    if not isinstance(refresh, (int, float)) or not 1 <= refresh <= 300:
        raise LayoutError("telemetry_refresh_seconds must be between 1 and 300")
    return layout


def load_layout(path: Optional[Path] = None) -> tuple[dict[str, Any], Optional[str]]:
    """Return ``(layout, error)``; a missing or invalid file yields the defaults."""
    file = path or layout_path()
    if not file.exists():
        return default_layout(), None
    try:
        raw = file.read_text(encoding="utf-8")
        if len(raw.encode("utf-8")) > _MAX_BYTES:
            raise LayoutError("dashboard.json is larger than 64 KiB")
        layout = validate_layout(json.loads(raw))
    except json.JSONDecodeError as exc:
        return default_layout(), f"dashboard.json is not valid JSON: {exc}"
    except (LayoutError, OSError) as exc:
        return default_layout(), f"dashboard.json ignored: {exc}"
    merged = default_layout()
    merged.update(layout)
    merged["_help"] = _HELP
    return merged, None


def save_layout(layout: Any, path: Optional[Path] = None) -> dict[str, Any]:
    """Validate and atomically write ``layout``; returns what was saved."""
    validate_layout(layout)
    data = dict(layout)
    data["_help"] = _HELP
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if len(text.encode("utf-8")) > _MAX_BYTES:
        raise LayoutError("the layout is larger than 64 KiB")
    file = path or layout_path()
    file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".dashboard-", suffix=".json", dir=file.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, file)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return data


def reset_layout(path: Optional[Path] = None) -> dict[str, Any]:
    return save_layout(default_layout(), path)
