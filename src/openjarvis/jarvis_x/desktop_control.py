"""Opt-in local desktop observation and control for JARVIS X.

Window discovery uses read-only Windows APIs. Input remains bounded and the
whole desktop interface stays disabled unless the user explicitly opts in.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import os
from dataclasses import dataclass
from typing import Any, Callable, Protocol


class DesktopBackend(Protocol):
    def size(self) -> tuple[int, int]: ...
    def screenshot(self) -> Any: ...
    def click(self, x: int, y: int, *, clicks: int = 1) -> None: ...
    def move_to(self, x: int, y: int, *, duration: float = 0.0) -> None: ...
    def write(self, text: str, *, interval: float = 0.0) -> None: ...
    def press(self, key: str) -> None: ...


@dataclass(frozen=True, slots=True)
class DesktopStatus:
    enabled: bool
    platform: str
    screen_width: int | None = None
    screen_height: int | None = None


@dataclass(frozen=True, slots=True)
class WindowInfo:
    """Minimal visible-window information; no window contents are collected."""
    title: str
    x: int
    y: int
    width: int
    height: int


class DesktopControlDisabled(RuntimeError):
    """Raised when desktop control has not been explicitly enabled."""


class DesktopControlUnavailable(RuntimeError):
    """Raised when the optional desktop backend is unavailable."""


def _windows_visible_windows() -> list[WindowInfo]:
    """Enumerate visible, titled windows using read-only Win32 APIs."""
    if os.name != "nt":
        raise DesktopControlUnavailable("Window discovery is currently Windows-only.")
    user32 = ctypes.windll.user32
    results: list[WindowInfo] = []
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    @callback_type
    def visit(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        title_buffer = ctypes.create_unicode_buffer(min(length + 1, 1025))
        user32.GetWindowTextW(hwnd, title_buffer, len(title_buffer))
        title = title_buffer.value.strip()
        if not title:
            return True
        rect = ctypes.wintypes.RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            width, height = rect.right - rect.left, rect.bottom - rect.top
            if width > 0 and height > 0:
                results.append(WindowInfo(title, rect.left, rect.top, width, height))
        return True

    user32.EnumWindows(visit, 0)
    return results


class LocalDesktopController:
    """Bounded desktop operations, disabled unless explicitly opted in."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        backend: DesktopBackend | None = None,
        window_provider: Callable[[], list[WindowInfo]] | None = None,
    ):
        self._enabled = enabled
        self._backend = backend
        self._window_provider = window_provider

    def _require_backend(self) -> DesktopBackend:
        if not self._enabled:
            raise DesktopControlDisabled(
                "Desktop control is disabled. Enable it explicitly in local settings."
            )
        if self._backend is None:
            if os.name != "nt":
                raise DesktopControlUnavailable("The default desktop backend is Windows-only.")
            try:
                import pyautogui
            except ImportError as exc:
                raise DesktopControlUnavailable(
                    "Install the optional 'computer' dependencies to enable desktop control."
                ) from exc
            self._backend = pyautogui
        return self._backend

    def status(self) -> DesktopStatus:
        if not self._enabled:
            return DesktopStatus(False, os.name)
        backend = self._require_backend()
        width, height = backend.size()
        return DesktopStatus(True, os.name, int(width), int(height))

    def list_windows(self) -> list[WindowInfo]:
        """List visible titled windows without capturing their contents."""
        if not self._enabled:
            raise DesktopControlDisabled(
                "Desktop control is disabled. Enable it explicitly in local settings."
            )
        provider = self._window_provider or _windows_visible_windows
        return provider()

    def capture_screen(self) -> Any:
        """Return a screenshot image from the current desktop."""
        return self._require_backend().screenshot()

    def click(self, x: int, y: int, *, clicks: int = 1) -> None:
        backend = self._require_backend()
        self._validate_position(backend, x, y)
        if not 1 <= clicks <= 2:
            raise ValueError("clicks must be 1 or 2.")
        backend.click(int(x), int(y), clicks=clicks)

    def move(self, x: int, y: int, *, duration: float = 0.0) -> None:
        backend = self._require_backend()
        self._validate_position(backend, x, y)
        if not 0 <= duration <= 2:
            raise ValueError("duration must be between 0 and 2 seconds.")
        backend.move_to(int(x), int(y), duration=float(duration))

    def type_text(self, text: str, *, interval: float = 0.0) -> None:
        backend = self._require_backend()
        if not isinstance(text, str) or len(text) > 2000:
            raise ValueError("text must be a string of at most 2000 characters.")
        if not 0 <= interval <= 0.2:
            raise ValueError("interval must be between 0 and 0.2 seconds.")
        backend.write(text, interval=float(interval))

    def press_key(self, key: str) -> None:
        backend = self._require_backend()
        if not isinstance(key, str) or not key or len(key) > 24:
            raise ValueError("key must be a non-empty key name of at most 24 characters.")
        backend.press(key)

    @staticmethod
    def _validate_position(backend: DesktopBackend, x: int, y: int) -> None:
        if isinstance(x, bool) or isinstance(y, bool) or not isinstance(x, int) or not isinstance(y, int):
            raise ValueError("screen coordinates must be integers.")
        width, height = backend.size()
        if not (0 <= x < width and 0 <= y < height):
            raise ValueError(f"coordinates must be inside the screen ({width}x{height}).")


__all__ = [
    "DesktopControlDisabled",
    "DesktopControlUnavailable",
    "DesktopStatus",
    "LocalDesktopController",
    "WindowInfo",
]
