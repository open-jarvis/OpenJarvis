import pytest

from openjarvis.jarvis_x.desktop_control import (
    DesktopControlDisabled,
    LocalDesktopController,
)


class FakeDesktop:
    def __init__(self):
        self.actions = []

    def size(self):
        return (1920, 1080)

    def screenshot(self):
        return "fake-image"

    def click(self, x, y, *, clicks=1):
        self.actions.append(("click", x, y, clicks))

    def move_to(self, x, y, *, duration=0.0):
        self.actions.append(("move", x, y, duration))

    def write(self, text, *, interval=0.0):
        self.actions.append(("write", text, interval))

    def press(self, key):
        self.actions.append(("press", key))


def test_control_is_disabled_by_default():
    controller = LocalDesktopController()
    with pytest.raises(DesktopControlDisabled):
        controller.capture_screen()


def test_enabled_controller_captures_and_reports_screen():
    controller = LocalDesktopController(enabled=True, backend=FakeDesktop())
    assert controller.capture_screen() == "fake-image"
    status = controller.status()
    assert status.enabled is True
    assert (status.screen_width, status.screen_height) == (1920, 1080)


def test_click_checks_screen_bounds():
    backend = FakeDesktop()
    controller = LocalDesktopController(enabled=True, backend=backend)
    controller.click(100, 200)
    assert backend.actions == [("click", 100, 200, 1)]
    with pytest.raises(ValueError):
        controller.click(1920, 200)


def test_double_click_and_move_are_bounded():
    backend = FakeDesktop()
    controller = LocalDesktopController(enabled=True, backend=backend)
    controller.click(10, 20, clicks=2)
    controller.move(30, 40, duration=0.5)
    assert backend.actions == [
        ("click", 10, 20, 2),
        ("move", 30, 40, 0.5),
    ]
    with pytest.raises(ValueError):
        controller.click(10, 20, clicks=3)
    with pytest.raises(ValueError):
        controller.move(30, 40, duration=3)


def test_keyboard_input_is_length_bounded():
    backend = FakeDesktop()
    controller = LocalDesktopController(enabled=True, backend=backend)
    controller.type_text("hello")
    controller.press_key("enter")
    assert backend.actions == [("write", "hello", 0.0), ("press", "enter")]
    with pytest.raises(ValueError):
        controller.type_text("x" * 2001)
