"""Unit tests for input policy helpers; no real mouse or keyboard is used."""

from __future__ import annotations

from unittest.mock import MagicMock, PropertyMock, patch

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



def test_main_enable_control_flag_is_process_local(monkeypatch):
    monkeypatch.delenv(server._CONTROL_ENV, raising=False)
    monkeypatch.setattr(server.sys, "argv", ["computer-use", "--enable-control"])
    run = MagicMock()
    monkeypatch.setattr(server.mcp, "run", run)

    server.main()

    assert server.os.environ[server._CONTROL_ENV] == "1"
    run.assert_called_once_with(transport="stdio")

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


def test_region_validation_accepts_in_bounds_region(monkeypatch):
    monkeypatch.setattr(server, "_screen_size", lambda: (100, 80))
    assert server._validate_region(10, 20, 50, 30) == (10, 20, 50, 30)


@pytest.mark.parametrize(
    "region",
    [(90, 10, 20, 10), (0, 70, 10, 20), (-1, 0, 10, 10), (0, 0, 0, 1)],
)
def test_region_validation_rejects_invalid_regions(monkeypatch, region):
    monkeypatch.setattr(server, "_screen_size", lambda: (100, 80))
    with pytest.raises(ValueError):
        server._validate_region(*region)


def test_region_validation_rejects_boolean_coordinates(monkeypatch):
    monkeypatch.setattr(server, "_screen_size", lambda: (100, 80))
    with pytest.raises(ValueError, match="integers"):
        server._validate_region(True, 0, 10, 10)


def test_computer_wait_rejects_unbounded_duration(monkeypatch):
    with pytest.raises(ValueError, match="between 0.1 and 10"):
        server.computer_wait(30)


def test_computer_wait_uses_bounded_sleep(monkeypatch):
    sleep = MagicMock()
    monkeypatch.setattr(server.time, "sleep", sleep)
    result = server.computer_wait(0.5)
    sleep.assert_called_once_with(0.5)
    assert "0.5" in result


def test_pointer_position_is_read_only(monkeypatch):
    fake_gui = MagicMock()
    fake_gui.position.return_value = (15, 25)
    monkeypatch.setattr(server, "_pyautogui", lambda: fake_gui)
    assert server.computer_pointer_position() == {"x": 15, "y": 25}
