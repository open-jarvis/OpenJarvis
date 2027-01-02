import base64
import io

import pytest

from openjarvis.jarvis_x.desktop_control import LocalDesktopController, WindowInfo
from openjarvis.security.capabilities import canonical_tool_capabilities
from openjarvis.tools.jarvis_x_desktop import (
    DesktopActionTool,
    DesktopScreenshotTool,
    DesktopStatusTool,
    DesktopWindowsTool,
    set_desktop_controller,
)


class FakeImage:
    def save(self, buffer, format):
        assert format == "PNG"
        buffer.write(b"fake-png")


class FakeDesktop:
    def __init__(self):
        self.actions = []

    def size(self):
        return (1280, 720)

    def screenshot(self):
        return FakeImage()

    def click(self, x, y, *, clicks=1):
        self.actions.append(("click", x, y, clicks))

    def move_to(self, x, y, *, duration=0.0):
        self.actions.append(("move", x, y, duration))

    def write(self, text, *, interval=0.0):
        self.actions.append(("write", text, interval))

    def press(self, key):
        self.actions.append(("press", key))


@pytest.fixture(autouse=True)
def reset_controller():
    set_desktop_controller(LocalDesktopController(enabled=False))
    yield
    set_desktop_controller(LocalDesktopController(enabled=False))


def test_status_reports_disabled_without_touching_desktop():
    result = DesktopStatusTool().execute()
    assert result.success
    assert result.metadata["enabled"] is False


def test_screenshot_returns_encoded_png():
    set_desktop_controller(
        LocalDesktopController(enabled=True, backend=FakeDesktop())
    )
    result = DesktopScreenshotTool().execute()
    assert result.success
    assert base64.b64decode(result.metadata["image_base64"]) == b"fake-png"


def test_screenshot_is_blocked_when_disabled():
    result = DesktopScreenshotTool().execute()
    assert not result.success
    assert "disabled" in result.content.lower()


def test_action_tool_is_confirmation_gated_and_executes_with_injected_backend():
    tool = DesktopActionTool()
    assert tool.spec.requires_confirmation is True
    assert "computer:control" in tool.spec.required_capabilities

    backend = FakeDesktop()
    set_desktop_controller(LocalDesktopController(enabled=True, backend=backend))
    result = tool.execute(action="click", x=100, y=200)
    assert result.success
    assert backend.actions == [("click", 100, 200, 1)]


def test_action_tool_rejects_invalid_coordinates_and_unknown_action():
    backend = FakeDesktop()
    set_desktop_controller(LocalDesktopController(enabled=True, backend=backend))
    invalid = DesktopActionTool().execute(action="click", x=1280, y=10)
    unknown = DesktopActionTool().execute(action="launch_program")
    assert not invalid.success
    assert not unknown.success
    assert backend.actions == []


def test_desktop_tools_have_canonical_capability_inventory():
    assert canonical_tool_capabilities(DesktopActionTool()) == ["computer:control"]
    assert canonical_tool_capabilities(DesktopScreenshotTool()) == ["computer:observe"]
    assert canonical_tool_capabilities(DesktopStatusTool()) == []


def test_action_tool_does_not_run_when_desktop_is_disabled():
    result = DesktopActionTool().execute(action="press_key", key="enter")
    assert not result.success
    assert "disabled" in result.content.lower()



def test_window_tool_lists_only_metadata_and_requires_observation_capability():
    windows = [WindowInfo("Editor", 10, 20, 800, 600)]
    set_desktop_controller(
        LocalDesktopController(enabled=True, window_provider=lambda: windows)
    )
    tool = DesktopWindowsTool()
    assert "computer:observe" in tool.spec.required_capabilities
    result = tool.execute()
    assert result.success
    assert result.metadata["windows"] == [
        {"title": "Editor", "x": 10, "y": 20, "width": 800, "height": 600}
    ]
    assert canonical_tool_capabilities(tool) == ["computer:observe"]


def test_window_discovery_is_disabled_by_default():
    result = DesktopWindowsTool().execute()
    assert not result.success
    assert "disabled" in result.content.lower()
