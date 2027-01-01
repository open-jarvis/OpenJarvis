"""Opt-in local desktop control adapter for JARVIS X.

This module is deliberately not registered as an agent tool yet. A caller must
explicitly enable it and integrate its operations with the application's
permission/approval flow before exposing controls to an AI agent.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Protocol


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


class DesktopControlDisabled(RuntimeError):
    """Raised when desktop control has not been explicitly enabled."""


class DesktopControlUnavailable(RuntimeError):
    """Raised when the optional desktop backend is unavailable."""


class LocalDesktopController:
    """Bounded desktop operations, disabled unless explicitly opted in.

    The default backend uses PyAutoGUI, imported lazily so headless systems and
    installations without the optional dependency can still import OpenJarvis.
    """

    def __init__(self, *, enabled: bool = False, backend: DesktopBackend | None = None):
        self._enabled = enabled
        self._backend = backend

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
]
