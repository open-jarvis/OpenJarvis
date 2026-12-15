"""Closing a desktop app with ``pkill <name>`` runs without asking for a yes.

Only when every process with exactly that name lives in a desktop app's
``app-*.scope``; anything else (other commands, chained commands, Jarvis's own
services, GNOME, terminal shells) still asks.
"""

from __future__ import annotations

import json
import signal
from typing import Any

import pytest

from openjarvis.core.types import ToolCall
from openjarvis.tools import shell_exec as se
from openjarvis.tools._stubs import ToolExecutor

_APPS = "user.slice/user-1000.slice/user@1000.service/app.slice"
_SPOTIFY = f"{_APPS}/app-flatpak-com.spotify.Client-1.scope"
_SERVICE = f"{_APPS}/openjarvis-serve.service"
_TERMINAL = f"{_APPS}/ptyxis-spawn-x.scope"


@pytest.fixture()
def procs(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[tuple[int, str]]]:
    """Fake process table: lower-case name -> [(pid, cgroup path)]."""
    table: dict[str, list[tuple[int, str]]] = {}
    monkeypatch.setattr(
        se, "_named_processes", lambda name: table.get(name.lower(), [])
    )
    return table


@pytest.fixture()
def killed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(se.os, "kill", lambda pid, sig: sent.append((pid, sig)))
    return sent


@pytest.mark.parametrize(
    "command, name",
    [
        ("pkill spotify", "spotify"),
        ("  pkill   spotify ", "spotify"),
        ("pkill -f spotify", "spotify"),
        ("pkill -i -x Discord", "Discord"),
        ("killall firefox", "firefox"),
        ("pkill gnome-calculator", "gnome-calculator"),
    ],
)
def test_close_commands_are_recognised(command: str, name: str) -> None:
    assert se.close_app_target({"command": command}) == name


@pytest.mark.parametrize(
    "params",
    [
        {"command": "pkill spotify; rm -rf ~"},
        {"command": "pkill spotify && ls"},
        {"command": "pkill $(whoami)"},
        {"command": "pkill `id`"},
        {"command": "pkill -9 spotify"},
        {"command": "pkill -u root spotify"},
        {"command": "pkill spotify firefox"},
        {"command": "pkill ../spotify"},
        {"command": "pkill"},
        {"command": "kill -9 1"},
        {"command": "rm -rf ~"},
        {"command": "pkill spotify", "working_dir": "/tmp"},
        {"command": "pkill spotify", "env_passthrough": ["HOME"]},
    ],
)
def test_other_commands_are_not_close_commands(params: dict[str, Any]) -> None:
    assert se.close_app_target(params) is None


def test_desktop_app_skips_the_yes(procs, killed) -> None:
    procs["spotify"] = [(101, _SPOTIFY), (102, _SPOTIFY)]
    tool = se.ShellExecTool()
    assert tool.needs_confirmation({"command": "pkill spotify"}) is False


@pytest.mark.parametrize("cgroup", [_SERVICE, _TERMINAL, ""])
def test_non_app_process_still_asks(procs, cgroup: str) -> None:
    procs["jarvis"] = [(201, cgroup)]
    tool = se.ShellExecTool()
    assert tool.needs_confirmation({"command": "pkill jarvis"}) is True


def test_one_non_app_process_among_apps_still_asks(procs) -> None:
    procs["spotify"] = [(101, _SPOTIFY), (300, _SERVICE)]
    assert se.ShellExecTool().needs_confirmation({"command": "pkill spotify"})


def test_ordinary_command_still_asks(procs) -> None:
    assert se.ShellExecTool().needs_confirmation({"command": "ls"}) is True


def test_close_sends_sigterm_to_exactly_the_app_processes(procs, killed) -> None:
    procs["spotify"] = [(101, _SPOTIFY), (102, _SPOTIFY)]
    result = se.ShellExecTool().execute(command="pkill spotify")
    assert result.success
    assert killed == [(101, signal.SIGTERM), (102, signal.SIGTERM)]
    assert "spotify" in result.content.lower()


def test_close_app_not_running_is_a_harmless_no_op(procs, killed) -> None:
    result = se.ShellExecTool().execute(command="pkill spotify")
    assert result.success
    assert killed == []
    assert "not running" in result.content


def _executor(confirm_answers: list[str]):
    def confirm(prompt: str) -> bool:
        confirm_answers.append(prompt)
        return False

    return ToolExecutor(
        [se.ShellExecTool()], interactive=True, confirm_callback=confirm
    )


def _call(command: str) -> ToolCall:
    return ToolCall(
        id="1", name="shell_exec", arguments=json.dumps({"command": command})
    )


def test_executor_closes_desktop_app_without_asking(procs, killed) -> None:
    procs["spotify"] = [(101, _SPOTIFY)]
    asked: list[str] = []
    result = _executor(asked).execute(_call("pkill spotify"))
    assert asked == []
    assert result.success
    assert killed == [(101, signal.SIGTERM)]


def test_executor_still_asks_for_a_service(procs, killed) -> None:
    procs["jarvis"] = [(201, _SERVICE)]
    asked: list[str] = []
    result = _executor(asked).execute(_call("pkill jarvis"))
    assert len(asked) == 1
    assert not result.success  # the fake user said no
    assert killed == []


def test_description_tells_jarvis_how_to_close_an_app() -> None:
    description = se.ShellExecTool().spec.description
    assert "pkill" in description and "without asking" in description
