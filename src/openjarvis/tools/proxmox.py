"""Proxmox VE tool — inspect a Proxmox host and run safe power actions.

The tool talks to the host over SSH with the user's existing key (BatchMode, no
password prompt). It never runs free-form commands: every action maps to a
fixed command template, and VM/CT ids are validated as integers. Destructive
operations (delete, config changes, hard stop) are not exposed at all. Power
actions (start, shutdown, reboot) are only available when
``[tools.proxmox].allow_power = true`` and every one is appended to an action
log.

``refresh_inventory`` rewrites the generated block of the infrastructure notes
file (``INFRA.md``) that the prompt builder injects into the system prompt, so
the agent knows the installation without having to ask.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from openjarvis.core.paths import get_config_dir
from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

READ_ACTIONS = (
    "overview",
    "vm_status",
    "vm_config",
    "storage",
    "tasks",
    "host_logs",
    "gpus",
    "refresh_inventory",
)
POWER_ACTIONS = ("start", "shutdown", "reboot")

AUTO_BEGIN = "<!-- proxmox:auto:begin -->"
AUTO_END = "<!-- proxmox:auto:end -->"

# Config keys whose values may hold secrets (cloud-init passwords, SSH keys…).
_SECRET_KEY_RE = re.compile(r"^(cipassword|sshkeys|.*password.*|.*token.*)\s*:", re.I)

_INFRA_TEMPLATE = (
    "# Installation\n\n"
    "Notes libres sur l'installation (réseau, machines, habitudes). "
    "Le bloc entre les marqueurs ci-dessous est régénéré par "
    "`proxmox refresh_inventory` : ne pas l'éditer à la main.\n\n"
    f"{AUTO_BEGIN}\n{AUTO_END}\n"
)


def _settings() -> Any:
    from openjarvis.core.config import load_config

    return load_config().tools.proxmox


@ToolRegistry.register("proxmox")
class ProxmoxTool(BaseTool):
    """Inspect a Proxmox VE host and start/stop/reboot its guests."""

    tool_id = "proxmox"

    def __init__(
        self,
        host: Optional[str] = None,
        user: Optional[str] = None,
        port: Optional[int] = None,
        identity_file: Optional[str] = None,
        allow_power: Optional[bool] = None,
        inventory_path: Optional[str] = None,
        runner: Any = None,
    ) -> None:
        cfg = None
        if None in (host, user, port, identity_file, allow_power, inventory_path):
            try:
                cfg = _settings()
            except Exception:  # noqa: BLE001 — fall back to explicit args
                cfg = None
        self._host = host if host is not None else getattr(cfg, "host", "")
        self._user = user if user is not None else getattr(cfg, "user", "root")
        self._port = port if port is not None else getattr(cfg, "port", 22)
        self._identity = (
            identity_file
            if identity_file is not None
            else getattr(cfg, "identity_file", "")
        )
        self._allow_power = (
            allow_power
            if allow_power is not None
            else bool(getattr(cfg, "allow_power", False))
        )
        inv = (
            inventory_path
            if inventory_path is not None
            else getattr(cfg, "inventory_path", "")
        )
        self._inventory_path = Path(inv or get_config_dir() / "INFRA.md").expanduser()
        self._log_path = get_config_dir() / "proxmox_actions.log"
        self._runner = runner or subprocess.run

    # -- spec -----------------------------------------------------------------

    @property
    def spec(self) -> ToolSpec:
        actions = list(READ_ACTIONS) + (
            list(POWER_ACTIONS) if self._allow_power else []
        )
        power_note = (
            " start/shutdown/reboot change a guest's power state: only use them "
            "when the user asked for it."
            if self._allow_power
            else ""
        )
        return ToolSpec(
            name="proxmox",
            description=(
                "Inspect the user's Proxmox VE server: overview of VMs/containers "
                "with CPU/RAM, one guest's status or config, storage, recent tasks, "
                "host warnings/errors, GPUs, and refresh_inventory to update the "
                "installation notes." + power_note
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": actions,
                        "description": "What to do.",
                    },
                    "vmid": {
                        "type": "integer",
                        "description": (
                            "Guest id (e.g. 100) for vm_status, vm_config and "
                            "power actions."
                        ),
                    },
                },
                "required": ["action"],
            },
            category="system",
            timeout_seconds=90.0,
        )

    # -- execution ------------------------------------------------------------

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action", "overview"))
        if not self._host:
            return self._fail(
                "No Proxmox host configured. Set [tools.proxmox] host in config.toml."
            )
        try:
            if action == "overview":
                return self._ok(self._overview_text())
            if action == "vm_status":
                vmid, kind = self._guest(params)
                return self._ok(self._ssh(f"{kind} status {vmid} --verbose"))
            if action == "vm_config":
                vmid, kind = self._guest(params)
                return self._ok(self._redact(self._ssh(f"{kind} config {vmid}")))
            if action == "storage":
                return self._ok(self._ssh("pvesm status"))
            if action == "tasks":
                node = self._node()
                out = self._ssh(
                    f"pvesh get /nodes/{node}/tasks --limit 15 --output-format json"
                )
                return self._ok(self._format_tasks(out))
            if action == "host_logs":
                return self._ok(
                    self._ssh("journalctl -p warning -n 40 --no-pager -o short-iso")
                )
            if action == "gpus":
                return self._ok(self._ssh("lspci -nn | grep -iE 'vga|3d|display'"))
            if action == "refresh_inventory":
                return self._ok(self._refresh_inventory())
            if action in POWER_ACTIONS:
                if not self._allow_power:
                    return self._fail(
                        "Power actions are disabled ([tools.proxmox] allow_power)."
                    )
                vmid, kind = self._guest(params)
                out = self._ssh(f"{kind} {action} {vmid}", timeout=180)
                self._log_action(action, vmid, kind, out)
                status = self._ssh(f"{kind} status {vmid}")
                return self._ok(f"{action} {vmid} done.\n{out}\n{status}".strip())
        except _ProxmoxError as exc:
            return self._fail(str(exc))
        return self._fail(f"Unknown action: {action}")

    # -- helpers --------------------------------------------------------------

    def _ssh(self, command: str, timeout: float = 60) -> str:
        args: List[str] = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=8",
            "-p",
            str(int(self._port)),
        ]
        if self._identity:
            args += ["-i", str(Path(self._identity).expanduser())]
        args += [f"{self._user}@{self._host}", command]
        try:
            proc = self._runner(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except FileNotFoundError as exc:
            raise _ProxmoxError("ssh client not found on this machine.") from exc
        except subprocess.TimeoutExpired as exc:
            raise _ProxmoxError(f"Proxmox did not answer within {timeout}s.") from exc
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise _ProxmoxError(f"Command failed ({proc.returncode}): {err[:500]}")
        return (proc.stdout or "").strip()

    def _resources(self) -> List[Dict[str, Any]]:
        out = self._ssh("pvesh get /cluster/resources --output-format json")
        try:
            data = json.loads(out)
        except json.JSONDecodeError as exc:
            raise _ProxmoxError("Unexpected answer from pvesh.") from exc
        return data if isinstance(data, list) else []

    def _node(self) -> str:
        nodes = [r for r in self._resources() if r.get("type") == "node"]
        if not nodes:
            raise _ProxmoxError("No Proxmox node found.")
        node = str(nodes[0].get("node", ""))
        if not re.fullmatch(r"[A-Za-z0-9._-]+", node):
            raise _ProxmoxError("Unexpected node name.")
        return node

    def _guest(self, params: Dict[str, Any]) -> tuple[int, str]:
        raw = params.get("vmid")
        try:
            vmid = int(str(raw).strip())
        except (TypeError, ValueError) as exc:
            raise _ProxmoxError("A numeric vmid is required (e.g. 100).") from exc
        if vmid < 100 or vmid > 999_999_999:
            raise _ProxmoxError(f"Invalid vmid: {vmid}")
        for res in self._resources():
            if res.get("vmid") == vmid:
                return vmid, "pct" if res.get("type") == "lxc" else "qm"
        raise _ProxmoxError(f"No VM or container with id {vmid}.")

    def _overview_text(self) -> str:
        res = self._resources()
        lines: List[str] = []
        for node in (r for r in res if r.get("type") == "node"):
            lines.append(
                f"Node {node.get('node')}: {node.get('status')}, "
                f"CPU {_pct(node.get('cpu'))}, "
                f"RAM {_gib(node.get('mem'))}/{_gib(node.get('maxmem'))} GiB, "
                f"uptime {_dur(node.get('uptime'))}"
            )
        guests = sorted(
            (r for r in res if r.get("type") in ("qemu", "lxc")),
            key=lambda r: r.get("vmid", 0),
        )
        for g in guests:
            kind = "CT" if g.get("type") == "lxc" else "VM"
            line = (
                f"{kind} {g.get('vmid')} {g.get('name')}: {g.get('status')}, "
                f"RAM max {_gib(g.get('maxmem'))} GiB, {g.get('maxcpu')} vCPU"
            )
            if g.get("status") == "running":
                line += (
                    f", CPU {_pct(g.get('cpu'))}, RAM {_gib(g.get('mem'))} GiB, "
                    f"up {_dur(g.get('uptime'))}"
                )
            lines.append(line)
        for st in (r for r in res if r.get("type") == "storage"):
            if st.get("maxdisk"):
                lines.append(
                    f"Storage {st.get('storage')}: "
                    f"{_gib(st.get('disk'))}/{_gib(st.get('maxdisk'))} GiB used"
                )
        return "\n".join(lines) or "(no resources)"

    def _refresh_inventory(self) -> str:
        overview = self._overview_text()
        gpus = self._ssh("lspci -nn | grep -iE 'vga|3d|display' || true")
        passthrough = self._ssh(
            "grep -H '^hostpci' /etc/pve/qemu-server/*.conf 2>/dev/null | sort -u"
            " || true"
        )
        bridges = self._ssh(
            "ip -br -4 a | grep -E '^vmbr' || true",
        )
        version = self._ssh("pveversion")
        stamp = time.strftime("%Y-%m-%d %H:%M")
        block = (
            f"{AUTO_BEGIN}\n"
            f"## Proxmox {self._host} (mis à jour {stamp})\n"
            f"{version}\n\n"
            f"{overview}\n\n"
            f"GPU de l'hôte :\n{gpus or '(aucun)'}\n\n"
            f"Passthrough PCI :\n{passthrough or '(aucun)'}\n\n"
            f"Ponts réseau :\n{bridges or '(aucun)'}\n"
            f"{AUTO_END}"
        )
        path = self._inventory_path
        path.parent.mkdir(parents=True, exist_ok=True)
        text = path.read_text(encoding="utf-8") if path.exists() else _INFRA_TEMPLATE
        pattern = re.compile(re.escape(AUTO_BEGIN) + r".*?" + re.escape(AUTO_END), re.S)
        if pattern.search(text):
            text = pattern.sub(lambda _m: block, text, count=1)
        else:
            text = text.rstrip() + "\n\n" + block + "\n"
        path.write_text(text, encoding="utf-8")
        return f"Inventory written to {path}.\n\n{block}"

    @staticmethod
    def _format_tasks(raw: str) -> str:
        try:
            tasks = json.loads(raw)
        except json.JSONDecodeError:
            return raw
        lines = []
        for t in tasks:
            when = time.strftime(
                "%Y-%m-%d %H:%M", time.localtime(int(t.get("starttime", 0)))
            )
            lines.append(
                f"{when} {t.get('type')} {t.get('id') or ''} "
                f"by {t.get('user')}: {t.get('status', 'running')}"
            )
        return "\n".join(lines) or "(no recent tasks)"

    @staticmethod
    def _redact(config_text: str) -> str:
        out = []
        for line in config_text.splitlines():
            if _SECRET_KEY_RE.match(line):
                key = line.split(":", 1)[0]
                out.append(f"{key}: [masqué]")
            else:
                out.append(line)
        return "\n".join(out)

    def _log_action(self, action: str, vmid: int, kind: str, output: str) -> None:
        try:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            with self._log_path.open("a", encoding="utf-8") as fh:
                stamp = time.strftime("%Y-%m-%d %H:%M:%S")
                fh.write(
                    f"{stamp}\t{self._host}\t{kind} {action} {vmid}\t"
                    f"{output.strip()[:200]}\n"
                )
        except OSError:
            pass

    def _ok(self, content: str) -> ToolResult:
        return ToolResult(tool_name="proxmox", success=True, content=content)

    def _fail(self, content: str) -> ToolResult:
        return ToolResult(tool_name="proxmox", success=False, content=content)


class _ProxmoxError(Exception):
    pass


def _gib(value: Any) -> str:
    try:
        return f"{float(value) / 1024**3:.1f}"
    except (TypeError, ValueError):
        return "?"


def _pct(value: Any) -> str:
    try:
        return f"{float(value) * 100:.0f}%"
    except (TypeError, ValueError):
        return "?"


def _dur(value: Any) -> str:
    try:
        secs = int(value)
    except (TypeError, ValueError):
        return "?"
    days, rem = divmod(secs, 86400)
    hours = rem // 3600
    return f"{days}j {hours}h" if days else f"{hours}h"
