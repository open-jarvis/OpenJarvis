from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, List

import pytest

RESOURCES = [
    {
        "type": "node",
        "node": "pve",
        "status": "online",
        "cpu": 0.25,
        "mem": 2 * 1024**3,
        "maxmem": 8 * 1024**3,
        "uptime": 90000,
    },
    {
        "type": "qemu",
        "vmid": 100,
        "name": "Windows11",
        "status": "running",
        "maxmem": 4 * 1024**3,
        "maxcpu": 4,
        "cpu": 0.1,
        "mem": 1024**3,
        "uptime": 3600,
    },
    {"type": "lxc", "vmid": 200, "name": "pihole", "status": "stopped"},
]


class FakeRunner:
    def __init__(self) -> None:
        self.commands: List[str] = []

    def __call__(self, args: List[str], **_kw: Any) -> subprocess.CompletedProcess:
        cmd = args[-1]
        self.commands.append(cmd)
        if cmd.startswith("pvesh get /cluster/resources"):
            out = json.dumps(RESOURCES)
        elif "config" in cmd:
            out = "name: Windows11\ncipassword: hunter2\nmemory: 4096"
        else:
            out = "ok"
        return subprocess.CompletedProcess(args, 0, stdout=out, stderr="")


def _tool(tmp_path: Path, allow_power: bool = False) -> Any:
    from openjarvis.tools.proxmox import ProxmoxTool

    runner = FakeRunner()
    tool = ProxmoxTool(
        host="pve.test",
        user="root",
        port=22,
        identity_file="",
        allow_power=allow_power,
        inventory_path=str(tmp_path / "INFRA.md"),
        runner=runner,
    )
    return tool, runner


def test_overview_lists_guests(tmp_path: Path) -> None:
    tool, _ = _tool(tmp_path)
    result = tool.execute(action="overview")
    assert result.success
    assert "VM 100 Windows11: running" in result.content
    assert "CT 200 pihole: stopped" in result.content


def test_vmid_must_be_numeric_and_existing(tmp_path: Path) -> None:
    tool, runner = _tool(tmp_path)
    bad = tool.execute(action="vm_status", vmid="100; rm -rf /")
    assert not bad.success
    missing = tool.execute(action="vm_status", vmid=999)
    assert not missing.success
    assert not any("rm -rf" in c for c in runner.commands)


def test_container_uses_pct(tmp_path: Path) -> None:
    tool, runner = _tool(tmp_path)
    assert tool.execute(action="vm_status", vmid=200).success
    assert runner.commands[-1] == "pct status 200 --verbose"


def test_config_redacts_secrets(tmp_path: Path) -> None:
    tool, _ = _tool(tmp_path)
    result = tool.execute(action="vm_config", vmid=100)
    assert "hunter2" not in result.content
    assert "cipassword: [masqué]" in result.content


def test_power_actions_disabled_by_default(tmp_path: Path) -> None:
    tool, runner = _tool(tmp_path)
    assert "start" not in tool.spec.parameters["properties"]["action"]["enum"]
    result = tool.execute(action="shutdown", vmid=100)
    assert not result.success
    assert not any(c.startswith("qm shutdown") for c in runner.commands)


def test_power_action_runs_and_is_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool, runner = _tool(tmp_path, allow_power=True)
    tool._log_path = tmp_path / "actions.log"
    result = tool.execute(action="reboot", vmid=100)
    assert result.success
    assert "qm reboot 100" in runner.commands
    assert "qm reboot 100" in (tmp_path / "actions.log").read_text(encoding="utf-8")


def test_refresh_inventory_keeps_manual_notes(tmp_path: Path) -> None:
    tool, _ = _tool(tmp_path)
    infra = tmp_path / "INFRA.md"
    infra.write_text(
        "# Mes notes\nRéseau maison\n\n"
        "<!-- proxmox:auto:begin -->\nold\n<!-- proxmox:auto:end -->\n",
        encoding="utf-8",
    )
    assert tool.execute(action="refresh_inventory").success
    text = infra.read_text(encoding="utf-8")
    assert "Réseau maison" in text
    assert "old" not in text
    assert "VM 100 Windows11" in text
    assert text.count("<!-- proxmox:auto:begin -->") == 1


def test_no_host_configured(tmp_path: Path) -> None:
    from openjarvis.tools.proxmox import ProxmoxTool

    tool = ProxmoxTool(
        host="",
        user="root",
        port=22,
        identity_file="",
        allow_power=False,
        inventory_path=str(tmp_path / "INFRA.md"),
        runner=FakeRunner(),
    )
    assert not tool.execute(action="overview").success
