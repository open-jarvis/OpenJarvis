"""ssh_exec runs free-form commands on allowlisted machines, with a guard."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from openjarvis.tools.ssh_exec import SshExecTool, guard_reason


class FakeProc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def make_tool(runner, guard=True):
    hosts = [
        {"name": "pve", "dest": "root@192.168.1.184", "description": "Proxmox host"},
        {"name": "vm100", "dest": "vm100", "description": "Windows"},
    ]
    return SshExecTool(hosts=hosts, guard=guard, timeout=30, runner=runner)


def test_runs_command_on_allowlisted_host():
    calls = []

    def runner(args, **kw):
        calls.append(args)
        return FakeProc(stdout="Linux pve 6.8\n")

    tool = make_tool(runner)
    res = tool.execute(host="pve", command="uname -a")
    assert res.success
    assert "Linux pve" in res.content
    # Reused the terminal-style ssh invocation with the configured dest.
    assert calls[0][0] == "ssh"
    assert "root@192.168.1.184" in calls[0]
    assert calls[0][-1] == "uname -a"


def test_unknown_host_is_refused_without_running():
    ran = []
    tool = make_tool(lambda *a, **k: ran.append(a) or FakeProc())
    res = tool.execute(host="router", command="reboot")
    assert not res.success
    assert "Unknown machine" in res.content
    assert ran == []


def test_guard_blocks_catastrophic_command_without_running():
    ran = []
    tool = make_tool(lambda *a, **k: ran.append(a) or FakeProc())
    res = tool.execute(host="pve", command="rm -rf /")
    assert not res.success
    assert "Refused" in res.content
    assert ran == []


def test_guard_can_be_turned_off():
    ran = []

    def runner(args, **kw):
        ran.append(args)
        return FakeProc(stdout="done")

    tool = make_tool(runner, guard=False)
    res = tool.execute(host="pve", command="mkfs.ext4 /dev/sdz1")
    assert res.success
    assert ran  # it actually ran


def test_nonzero_exit_is_reported_as_failure():
    tool = make_tool(lambda *a, **k: FakeProc(returncode=2, stderr="boom"))
    res = tool.execute(host="vm100", command="dir X:")
    assert not res.success
    assert "Exit code 2" in res.content
    assert "boom" in res.content


def test_timeout_is_reported():
    def runner(args, **kw):
        raise subprocess.TimeoutExpired(cmd=args, timeout=30)

    res = make_tool(runner).execute(host="pve", command="sleep 999")
    assert not res.success
    assert "did not answer" in res.content


def test_port_and_identity_passed_through():
    calls = []

    def runner(args, **kw):
        calls.append(args)
        return FakeProc(stdout="ok")

    tool = SshExecTool(
        hosts=[{"name": "box", "dest": "u@h", "port": 2222, "identity_file": "~/.ssh/k"}],
        guard=True,
        timeout=10,
        runner=runner,
    )
    tool.execute(host="box", command="echo hi")
    args = calls[0]
    assert "-p" in args and "2222" in args
    assert "-i" in args


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /",
        "rm -rf /*",
        "sudo rm -fr ~/",
        "mkfs.ext4 /dev/sda1",
        "wipefs -a /dev/sdb",
        "dd if=/dev/zero of=/dev/sda bs=1M",
        "echo x > /dev/sda",
        ":(){ :|:& };:",
        "chmod -R 777 /",
        "shred -n 3 /dev/nvme0n1",
    ],
)
def test_guard_patterns(command):
    assert guard_reason(command) is not None


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /home/casim/tmp/build",
        "ls -la /",
        "systemctl restart nginx",
        "cp /etc/hosts /tmp/hosts.bak",
        "dd if=game.iso of=/home/casim/out.iso",
        "docker ps -a",
    ],
)
def test_guard_allows_normal_commands(command):
    assert guard_reason(command) is None


def test_no_hosts_configured_is_a_clear_message():
    tool = SshExecTool(hosts=[], guard=True, timeout=10, runner=lambda *a, **k: FakeProc())
    res = tool.execute(host="pve", command="ls")
    assert not res.success
    assert "No machines configured" in res.content


# --- local PC host ---------------------------------------------------------


def _local_tool(runner, guard=True):
    hosts = [
        {"name": "pc", "dest": "local", "description": "this Windows PC",
         "local": True},
        {"name": "vm104", "dest": "vm104", "description": "Linux"},
    ]
    return SshExecTool(hosts=hosts, guard=guard, timeout=30, runner=runner)


def test_local_host_runs_through_a_local_shell_not_ssh():
    calls = []

    def runner(args, **kw):
        calls.append(args)
        return FakeProc(stdout="ok\n")

    tool = _local_tool(runner)
    res = tool.execute(host="pc", command="echo ok")
    assert res.success
    assert "ok" in res.content
    # Never goes through ssh for a local host.
    assert calls[0][0] != "ssh"
    assert calls[0][-1] == "echo ok"


def test_local_marker_via_dest_localhost():
    tool = _local_tool(lambda *a, **k: FakeProc())
    # dest "local" flips the host to local even if the flag were omitted.
    assert tool._hosts["pc"]["local"] is True


def test_remote_host_still_uses_ssh():
    calls = []
    tool = _local_tool(lambda args, **k: calls.append(args) or FakeProc(stdout="x"))
    res = tool.execute(host="vm104", command="uname -a")
    assert res.success
    assert calls[0][0] == "ssh"


def test_local_guard_blocks_windows_catastrophe():
    ran = []
    tool = _local_tool(lambda *a, **k: ran.append(a) or FakeProc())
    for bad in ["format C:", "del /s /q C:\\", "rd /s /q D:\\"]:
        res = tool.execute(host="pc", command=bad)
        assert not res.success, bad
        assert "Refused" in res.content, bad
    assert ran == []


def test_local_allows_opening_explorer():
    """The guard must not block ordinary 'open a folder / app' commands."""
    assert guard_reason(r"explorer C:\Users\casim\Documents") is None
    assert guard_reason('start "" notepad.exe') is None
    assert guard_reason(r"dir C:\Users") is None
