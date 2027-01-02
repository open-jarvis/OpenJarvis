"""JARVIS X desktop tools, guarded by explicit local opt-in and tool permissions."""
from __future__ import annotations

import base64
import io
import os
from typing import Any

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.jarvis_x.desktop_control import (
    DesktopControlDisabled,
    DesktopControlUnavailable,
    LocalDesktopController,
)
from openjarvis.tools._stubs import BaseTool, ToolSpec


def _default_controller() -> LocalDesktopController:
    """Build a controller; desktop control is opt-in and off by default."""
    enabled = os.environ.get("JARVIS_X_DESKTOP_ENABLED", "").strip().lower() in {
        "1", "true", "yes", "on"
    }
    return LocalDesktopController(enabled=enabled)


_controller = _default_controller()


def set_desktop_controller(controller: LocalDesktopController) -> None:
    """Inject a controller for the application or deterministic tests."""
    global _controller
    _controller = controller


@ToolRegistry.register("jarvis_x_desktop_status")
class DesktopStatusTool(BaseTool):
    tool_id = "jarvis_x_desktop_status"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description="Report whether JARVIS X desktop control is enabled and the screen dimensions. Does not interact with the desktop.",
            parameters={"type": "object", "properties": {}},
            category="computer",
            timeout_seconds=5.0,
        )

    def execute(self, **params: Any) -> ToolResult:
        try:
            status = _controller.status()
            return ToolResult(
                tool_name=self.tool_id,
                content=(
                    f"Desktop enabled: {status.enabled}; platform: {status.platform}; "
                    f"screen: {status.screen_width}x{status.screen_height}"
                    if status.enabled
                    else f"Desktop control is disabled; platform: {status.platform}."
                ),
                success=True,
                metadata={
                    "enabled": status.enabled,
                    "platform": status.platform,
                    "screen_width": status.screen_width,
                    "screen_height": status.screen_height,
                },
            )
        except (DesktopControlDisabled, DesktopControlUnavailable) as exc:
            return ToolResult(tool_name=self.tool_id, content=str(exc), success=False)


@ToolRegistry.register("jarvis_x_desktop_screenshot")
class DesktopScreenshotTool(BaseTool):
    tool_id = "jarvis_x_desktop_screenshot"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description="Capture the current desktop screen as an image. Requires JARVIS_X_DESKTOP_ENABLED=1.",
            parameters={"type": "object", "properties": {}},
            category="computer",
            timeout_seconds=10.0,
            required_capabilities=["computer:observe"],
        )

    def execute(self, **params: Any) -> ToolResult:
        try:
            image = _controller.capture_screen()
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
            return ToolResult(
                tool_name=self.tool_id,
                content="Desktop screenshot captured. Image data is attached in metadata.",
                success=True,
                metadata={"image_base64": encoded, "image_format": "png"},
            )
        except (DesktopControlDisabled, DesktopControlUnavailable) as exc:
            return ToolResult(tool_name=self.tool_id, content=str(exc), success=False)
        except Exception as exc:
            return ToolResult(
                tool_name=self.tool_id,
                content=f"Could not capture desktop screenshot: {exc}",
                success=False,
            )


@ToolRegistry.register("jarvis_x_list_windows")
class DesktopWindowsTool(BaseTool):
    tool_id = "jarvis_x_list_windows"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description="List visible desktop window titles and bounds. Does not read window contents or change focus.",
            parameters={"type": "object", "properties": {}},
            category="computer",
            timeout_seconds=5.0,
            required_capabilities=["computer:observe"],
        )

    def execute(self, **params: Any) -> ToolResult:
        try:
            windows = _controller.list_windows()
            rows = [
                {"title": item.title, "x": item.x, "y": item.y,
                 "width": item.width, "height": item.height}
                for item in windows
            ]
            return ToolResult(
                tool_name=self.tool_id,
                content=f"Found {len(rows)} visible titled window(s).",
                success=True,
                metadata={"windows": rows},
            )
        except (DesktopControlDisabled, DesktopControlUnavailable) as exc:
            return ToolResult(tool_name=self.tool_id, content=str(exc), success=False)


@ToolRegistry.register("jarvis_x_desktop_action")
class DesktopActionTool(BaseTool):
    tool_id = "jarvis_x_desktop_action"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description=(
                "Perform one bounded local desktop action: click, move, type, or press_key. "
                "Desktop control must be explicitly enabled. Every action requires user confirmation."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["click", "move", "type", "press_key"],
                    },
                    "x": {"type": "integer"},
                    "y": {"type": "integer"},
                    "clicks": {"type": "integer", "enum": [1, 2]},
                    "duration": {"type": "number"},
                    "text": {"type": "string", "maxLength": 2000},
                    "interval": {"type": "number"},
                    "key": {"type": "string", "maxLength": 24},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
            category="computer",
            requires_confirmation=True,
            timeout_seconds=10.0,
            required_capabilities=["computer:control"],
        )

    def execute(self, **params: Any) -> ToolResult:
        action = params.get("action")
        try:
            if action == "click":
                _controller.click(params["x"], params["y"], clicks=params.get("clicks", 1))
                detail = f"Clicked at ({params['x']}, {params['y']})."
            elif action == "move":
                _controller.move(
                    params["x"], params["y"], duration=params.get("duration", 0.0)
                )
                detail = f"Moved pointer to ({params['x']}, {params['y']})."
            elif action == "type":
                _controller.type_text(
                    params.get("text", ""), interval=params.get("interval", 0.0)
                )
                detail = "Typed the supplied text."
            elif action == "press_key":
                _controller.press_key(params["key"])
                detail = f"Pressed key '{params['key']}'."
            else:
                return ToolResult(
                    tool_name=self.tool_id,
                    content="Unsupported desktop action.",
                    success=False,
                )
            return ToolResult(tool_name=self.tool_id, content=detail, success=True)
        except (KeyError, TypeError, ValueError, DesktopControlDisabled, DesktopControlUnavailable) as exc:
            return ToolResult(
                tool_name=self.tool_id,
                content=f"Desktop action was not performed: {exc}",
                success=False,
            )


__all__ = [
    "DesktopActionTool",
    "DesktopScreenshotTool",
    "DesktopStatusTool",
    "DesktopWindowsTool",
    "set_desktop_controller",
]
