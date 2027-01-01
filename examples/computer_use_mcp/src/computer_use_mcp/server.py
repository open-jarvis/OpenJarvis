"""A local, opt-in MCP server for basic desktop interaction.

Screen capture is read-only and available by default. Mouse and keyboard input
require OPENJARVIS_COMPUTER_CONTROL=1 in the environment of the parent process.
No shell, arbitrary process launch, or file-management API is exposed.
"""
from __future__ import annotations

import io
import os
import platform
import subprocess
import sys
import time
from typing import Any

from mcp.server.fastmcp import FastMCP, Image

mcp = FastMCP("openjarvis-computer-use")

_CONTROL_ENV = "OPENJARVIS_COMPUTER_CONTROL"
_MAX_TEXT_CHARS = 2_000
_ALLOWED_BUTTONS = {"left", "right", "middle"}
_ALLOWED_KEYS = {
    "enter", "tab", "esc", "escape", "backspace", "delete", "home", "end",
    "pageup", "pagedown", "up", "down", "left", "right", "space", "f5",
}
_ALLOWED_HOTKEYS = {
    ("ctrl", "a"), ("ctrl", "c"), ("ctrl", "l"), ("ctrl", "s"),
    ("ctrl", "v"), ("alt", "tab"),
}
_ALLOWED_APPS: dict[str, list[str]] = {
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "paint": ["mspaint.exe"],
    "explorer": ["explorer.exe"],
}


def _pyautogui() -> Any:
    try:
        import pyautogui
    except ImportError as exc:
        raise RuntimeError(
            "pyautogui is missing. Install this example with: uv sync"
        ) from exc
    pyautogui.FAILSAFE = True
    return pyautogui


def _require_control() -> None:
    enabled = os.environ.get(_CONTROL_ENV, "").strip().lower()
    if enabled not in {"1", "true", "yes", "on"}:
        raise PermissionError(
            "Desktop input is disabled. Close OpenJarvis, set "
            f"{_CONTROL_ENV}=1 in the launching terminal, then restart it "
            "only when you intend to allow desktop control."
        )


def _screen_size() -> tuple[int, int]:
    width, height = _pyautogui().size()
    return int(width), int(height)


def _validate_point(x: int, y: int) -> tuple[int, int]:
    if isinstance(x, bool) or isinstance(y, bool):
        raise ValueError("Coordinates must be integers, not booleans.")
    if not isinstance(x, int) or not isinstance(y, int):
        raise ValueError("Coordinates must be integers.")
    width, height = _screen_size()
    if not (0 <= x < width and 0 <= y < height):
        raise ValueError(f"Coordinates must be inside the screen ({width}x{height}).")
    return x, y


def _validate_region(
    x: int, y: int, width: int, height: int
) -> tuple[int, int, int, int]:
    """Validate a crop rectangle fully contained by the primary display."""
    values = (x, y, width, height)
    if any(isinstance(value, bool) or not isinstance(value, int) for value in values):
        raise ValueError("Region coordinates and dimensions must be integers.")
    if width <= 0 or height <= 0:
        raise ValueError("Region width and height must be positive.")
    screen_width, screen_height = _screen_size()
    if x < 0 or y < 0 or x + width > screen_width or y + height > screen_height:
        raise ValueError(
            f"Region must fit inside the primary screen "
            f"({screen_width}x{screen_height})."
        )
    return x, y, width, height


@mcp.tool()
def computer_status() -> dict[str, Any]:
    """Report operating system, screen dimensions, and input-control state."""
    width, height = _screen_size()
    flag = os.environ.get(_CONTROL_ENV, "").strip().lower()
    return {
        "os": platform.platform(),
        "screen_width": width,
        "screen_height": height,
        "desktop_input_enabled": flag in {"1", "true", "yes", "on"},
        "safety": "No shell or arbitrary process execution is exposed.",
    }


@mcp.tool()
def computer_screenshot() -> Image:
    """Capture the primary desktop and return it as a PNG image."""
    screenshot = _pyautogui().screenshot()
    buffer = io.BytesIO()
    screenshot.save(buffer, format="PNG")
    return Image(data=buffer.getvalue(), format="png")


@mcp.tool()
def computer_screenshot_region(x: int, y: int, width: int, height: int) -> Image:
    """Capture only a validated rectangular region of the primary display."""
    region = _validate_region(x, y, width, height)
    screenshot = _pyautogui().screenshot(region=region)
    buffer = io.BytesIO()
    screenshot.save(buffer, format="PNG")
    return Image(data=buffer.getvalue(), format="png")


@mcp.tool()
def computer_pointer_position() -> dict[str, int]:
    """Return the current pointer coordinates (read-only)."""
    x, y = _pyautogui().position()
    return {"x": int(x), "y": int(y)}


@mcp.tool()
def computer_wait(seconds: float = 1.0) -> str:
    """Wait for a UI transition; duration is limited to 0.1–10 seconds."""
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise ValueError("seconds must be a number between 0.1 and 10.")
    if not 0.1 <= seconds <= 10:
        raise ValueError("seconds must be between 0.1 and 10.")
    time.sleep(float(seconds))
    return f"Waited {seconds:.1f} second(s)."


@mcp.tool()
def computer_click(x: int, y: int, button: str = "left", clicks: int = 1) -> str:
    """Click a screen coordinate. Requires desktop input to be enabled."""
    _require_control()
    point = _validate_point(x, y)
    if button not in _ALLOWED_BUTTONS:
        allowed = ", ".join(sorted(_ALLOWED_BUTTONS))
        raise ValueError(f"button must be one of: {allowed}")
    if isinstance(clicks, bool) or clicks not in {1, 2}:
        raise ValueError("clicks must be 1 or 2.")
    _pyautogui().click(point[0], point[1], clicks=clicks, button=button)
    return f"Clicked at ({point[0]}, {point[1]}) with {button} button."


@mcp.tool()
def computer_move_mouse(x: int, y: int) -> str:
    """Move the pointer without clicking. Requires desktop input to be enabled."""
    _require_control()
    point = _validate_point(x, y)
    _pyautogui().moveTo(point[0], point[1])
    return f"Moved pointer to ({point[0]}, {point[1]})."


@mcp.tool()
def computer_drag(
    start_x: int, start_y: int, end_x: int, end_y: int, duration: float = 0.5
) -> str:
    """Drag the left mouse button between two screen coordinates."""
    _require_control()
    start = _validate_point(start_x, start_y)
    end = _validate_point(end_x, end_y)
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        raise ValueError("duration must be a number between 0.1 and 5.0 seconds.")
    if not 0.1 <= duration <= 5.0:
        raise ValueError("duration must be between 0.1 and 5.0 seconds.")
    pyautogui = _pyautogui()
    pyautogui.moveTo(start[0], start[1])
    pyautogui.dragTo(end[0], end[1], duration=float(duration), button="left")
    return f"Dragged from {start} to {end}."


@mcp.tool()
def computer_type_text(text: str) -> str:
    """Paste Unicode text into the currently focused field (maximum 2,000 chars)."""
    _require_control()
    if not isinstance(text, str) or not text:
        raise ValueError("text must be a non-empty string.")
    if len(text) > _MAX_TEXT_CHARS:
        raise ValueError(f"Text is limited to {_MAX_TEXT_CHARS} characters per call.")
    try:
        import pyperclip
    except ImportError as exc:
        raise RuntimeError(
            "pyperclip is missing; reinstall the optional package."
        ) from exc

    previous_clipboard: str | None
    try:
        previous_clipboard = pyperclip.paste()
    except Exception:
        previous_clipboard = None
    pyperclip.copy(text)
    try:
        _pyautogui().hotkey("ctrl", "v")
        time.sleep(0.35)
    finally:
        # Do not leave the prompt text in the clipboard after it was pasted.
        # Restore the prior clipboard text when it was readable; otherwise
        # clear the clipboard rather than retaining newly typed content.
        try:
            pyperclip.copy(previous_clipboard if previous_clipboard is not None else "")
        except Exception:
            pass
    return f"Typed {len(text)} characters into the focused field."


@mcp.tool()
def computer_press_key(key: str) -> str:
    """Press one allowlisted navigation or editing key."""
    _require_control()
    normalized = key.strip().lower()
    if normalized not in _ALLOWED_KEYS:
        allowed = ", ".join(sorted(_ALLOWED_KEYS))
        raise ValueError(f"key is not allowed. Choose from: {allowed}")
    _pyautogui().press(normalized)
    return f"Pressed {normalized}."


@mcp.tool()
def computer_hotkey(keys: list[str]) -> str:
    """Press one allowlisted shortcut: Ctrl+A/C/L/S/V or Alt+Tab."""
    _require_control()
    normalized = tuple(part.strip().lower() for part in keys)
    if normalized not in _ALLOWED_HOTKEYS:
        allowed = [" + ".join(chord) for chord in sorted(_ALLOWED_HOTKEYS)]
        raise ValueError(f"Shortcut is not allowed. Choose from: {', '.join(allowed)}")
    _pyautogui().hotkey(*normalized)
    return f"Pressed {'+'.join(normalized)}."


@mcp.tool()
def computer_scroll(amount: int, x: int | None = None, y: int | None = None) -> str:
    """Scroll by -10..10 wheel steps, optionally at a screen coordinate."""
    _require_control()
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise ValueError("amount must be an integer.")
    if amount < -10 or amount > 10 or amount == 0:
        raise ValueError("amount must be an integer from -10 to 10, excluding 0.")
    if (x is None) != (y is None):
        raise ValueError("Provide both x and y, or neither.")
    pyautogui = _pyautogui()
    if x is None:
        pyautogui.scroll(amount)
    else:
        point = _validate_point(x, y)  # type: ignore[arg-type]
        pyautogui.moveTo(point[0], point[1])
        pyautogui.scroll(amount)
    return f"Scrolled {amount} step(s)."


@mcp.tool()
def computer_open_application(name: str) -> str:
    """Open one allowlisted Windows app: Notepad, Calculator, Paint, or Explorer."""
    _require_control()
    if sys.platform != "win32":
        raise RuntimeError(
            "computer_open_application currently supports native Windows only."
        )
    normalized = name.strip().lower()
    command = _ALLOWED_APPS.get(normalized)
    if command is None:
        raise ValueError(
            f"Application is not allowlisted. Choose from: {', '.join(_ALLOWED_APPS)}"
        )
    subprocess.Popen(command, shell=False, close_fds=True)
    return f"Launched {normalized}."


@mcp.tool()
def computer_focus_window(title_contains: str) -> str:
    """Focus a window by a unique, case-insensitive substring of its title."""
    _require_control()
    if sys.platform != "win32":
        raise RuntimeError(
            "computer_focus_window currently supports native Windows only."
        )
    query = title_contains.strip().casefold()
    if not query:
        raise ValueError("title_contains must not be empty.")
    try:
        import pygetwindow
    except ImportError as exc:
        raise RuntimeError(
            "pygetwindow is missing; reinstall the optional package."
        ) from exc
    matches = [
        window for window in pygetwindow.getAllWindows()
        if query in (window.title or "").casefold()
    ]
    if len(matches) != 1:
        if not matches:
            raise ValueError(f"No window title matched {title_contains!r}.")
        titles = [window.title for window in matches]
        raise ValueError(
            "More than one window matched; use a more specific title: "
            f"{titles}"
        )
    matches[0].activate()
    return f"Focused window: {matches[0].title}"


@mcp.tool()
def computer_list_windows() -> list[str]:
    """List visible window titles without reading window contents."""
    if sys.platform != "win32":
        raise RuntimeError(
            "computer_list_windows currently supports native Windows only."
        )
    try:
        import pygetwindow
    except ImportError as exc:
        raise RuntimeError(
            "pygetwindow is missing; reinstall the optional package."
        ) from exc
    return [title for title in pygetwindow.getAllTitles() if title.strip()]


def main() -> None:
    """Run the MCP server over stdio for OpenJarvis discovery."""
    import argparse

    parser = argparse.ArgumentParser(
        description="OpenJarvis Windows Computer Use MCP server"
    )
    parser.add_argument(
        "--enable-control",
        action="store_true",
        help="Enable mouse and keyboard tools for this server process.",
    )
    args = parser.parse_args()
    if args.enable_control:
        os.environ[_CONTROL_ENV] = "1"
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
