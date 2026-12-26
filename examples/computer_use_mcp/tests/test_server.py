"""Unit tests for input policy helpers; no real mouse or keyboard is used."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from computer_use_mcp import server


def test_control_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv(server._CONTROL_ENV, raising=False)
    with pytest.raises(PermissionError, match="Desktop input is disabled"):
        server._require_control()


def test_control_can_be_enabled_explicitly(monkeypatch):
    monkeypatch.setenv(server._CONTROL_ENV, "1")
    server._require_control()


@pytest.mark.parametrize("value", ["true", "yes", "on", "1"])
def test_truthy_control_values(monkeypatch, value):
    monkeypatch.setenv(server._CONTROL_ENV, value)
    server._require_control()


def test_unknown_hotkey_rejected(monkeypatch):
    monkeypatch.setenv(server._CONTROL_ENV, "1")
    with pytest.raises(ValueError, match="Shortcut is not allowed"):
        server.computer_hotkey(["win", "r"])


def test_restricted_key_rejected(monkeypatch):
    monkeypatch.setenv(server._CONTROL_ENV, "1")
    with pytest.raises(ValueError, match="key is not allowed"):
        server.computer_press_key("win")


def test_unknown_application_rejected(monkeypatch):
    monkeypatch.setenv(server._CONTROL_ENV, "1")
    monkeypatch.setattr(server.sys, "platform", "win32")
    with pytest.raises(ValueError, match="Application is not allowlisted"):
        server.computer_open_application("powershell")


def test_open_app_uses_fixed_command_and_no_shell(monkeypatch):
    monkeypatch.setenv(server._CONTROL_ENV, "1")
    monkeypatch.setattr(server.sys, "platform", "win32")
    popen = MagicMock()
    monkeypatch.setattr(server.subprocess, "Popen", popen)

    result = server.computer_open_application("notepad")

    popen.assert_called_once_with(["notepad.exe"], shell=False, close_fds=True)
    assert "notepad" in result


def test_text_length_limit(monkeypatch):
    monkeypatch.setenv(server._CONTROL_ENV, "1")
    with pytest.raises(ValueError, match="limited to"):
        server.computer_type_text("x" * (server._MAX_TEXT_CHARS + 1))


def test_click_rejects_out_of_bounds(monkeypatch):
    monkeypatch.setenv(server._CONTROL_ENV, "1")
    monkeypatch.setattr(server, "_screen_size", lambda: (100, 100))
    with pytest.raises(ValueError, match="inside the screen"):
        server._validate_point(100, 10)
