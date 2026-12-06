"""ssh_exec — run shell commands on the user's own machines over SSH.

This is the deliberate counterpart to the ``proxmox`` tool. Where ``proxmox``
only runs fixed, read-mostly command templates, ``ssh_exec`` runs *free-form*
commands, so the assistant can actually do work on the user's hardware
(copy a file, inspect a service, extract something, restart an app) instead of
handing the user a script to paste by hand.

The user owns every machine reached here. Safety is not "forbid everything" —
it is three concrete things:

* a **host allowlist** (``[tools.ssh_exec]`` ``hosts``): the tool can only
  reach machines the user listed, by a short name;
* a **catastrophic-command guard** (``guard = true``, the default): a small set
  of patterns that would wipe a disk or the system are refused, since a local
  model sometimes hallucinates. It is deliberately narrow and can be turned off;
* a **full action log** at ``~/.openjarvis/ssh_exec.log``: every command, host,
  exit code and a slice of the output.

Connection reuses the exact ``ssh`` invocation that already works from the
user's terminal (BatchMode, ``~/.ssh/config`` aliases), so there is nothing
new that can silently stop working.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from openjarvis.core.paths import get_config_dir
from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

# Patterns that would destroy a disk or the whole system. Narrow on purpose:
# this is a net against a hallucinating model, not a sandbox. Each is matched
# against the raw command string (case-insensitive, whitespace-normalised).
_CATASTROPHIC: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("wipe the root filesystem", re.compile(r"\brm\b[^\n|;&]*\s-[a-z]*r[a-z]*f[a-z]*\s+(/|/\*|~/?|\$HOME/?)(\s|$)")),
    ("wipe the root filesystem", re.compile(r"\brm\b[^\n|;&]*\s-[a-z]*f[a-z]*r[a-z]*\s+(/|/\*|~/?|\$HOME/?)(\s|$)")),
    ("format a filesystem", re.compile(r"\bmkfs(\.\w+)?\b")),
    ("erase a disk's signatures", re.compile(r"\bwipefs\b")),
    ("overwrite a block device", re.compile(r"\bdd\b[^\n]*\bof=\s*/dev/(sd|nvme|vd|hd|mmcblk|disk)")),
    ("write straight to a disk device", re.compile(r">\s*/dev/(sd|nvme|vd|hd|mmcblk|disk)")),
    ("fork bomb", re.compile(r":\s*\(\s*\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:")),
    ("recursively chmod/chown the whole system", re.compile(r"\bch(mod|own)\b[^\n]*\s-\S*R\S*\s[^\n]*?\s(/|/\*)(\s|$)")),
    ("re-partition a disk non-interactively", re.compile(r"\b(sgdisk|parted)\b[^\n]*(--zap-all|-s\b)")),
    ("zero out a whole disk", re.compile(r"\bshred\b[^\n]*/dev/(sd|nvme|vd|hd|mmcblk|disk)")),
    # Windows equivalents — the local PC host runs through cmd.exe, so the
    # guard must mean something there too. Narrow on purpose: these never
    # match ordinary commands like ``explorer`` or ``start``.
    ("format a drive", re.compile(r"\bformat\b[^\n]*\s[a-z]:", re.IGNORECASE)),
    ("recursively delete a whole drive", re.compile(r"\bdel\b[^\n]*\s/s\b[^\n]*\s[a-z]:\\?(\s|\"|$)", re.IGNORECASE)),
    ("recursively remove a whole drive", re.compile(r"\b(rd|rmdir)\b[^\n]*\s/s\b[^\n]*\s[a-z]:\\?(\s|\"|$)", re.IGNORECASE)),
    ("wipe a disk with diskpart", re.compile(r"\bdiskpart\b[^\n]*\bclean\b", re.IGNORECASE)),
    ("recursively delete a whole drive", re.compile(r"\bRemove-Item\b[^\n]*-Recurse\b[^\n]*\s[a-z]:\\?(\s|\"|$)", re.IGNORECASE)),
)


def _settings() -> Any:
    from openjarvis.core.config import load_config

    return load_config().tools.ssh_exec


def guard_reason(command: str) -> Optional[str]:
    """Return why *command* is refused by the guard, or ``None`` if it passes."""
    flat = " ".join(command.split())
    for reason, pattern in _CATASTROPHIC:
        if pattern.search(flat):
            return reason
    return None


@ToolRegistry.register("ssh_exec")
class SshExecTool(BaseTool):
    """Run a shell command on one of the user's own machines over SSH."""

    tool_id = "ssh_exec"

    def __init__(
        self,
        hosts: Optional[List[Any]] = None,
        guard: Optional[bool] = None,
        timeout: Optional[int] = None,
        runner: Any = None,
    ) -> None:
        cfg = None
        if hosts is None or guard is None or timeout is None:
            try:
                cfg = _settings()
            except Exception:  # noqa: BLE001 — fall back to explicit args
                cfg = None
        raw_hosts = hosts if hosts is not None else list(getattr(cfg, "hosts", []) or [])
        self._hosts: Dict[str, Dict[str, Any]] = {}
        for h in raw_hosts:
            entry = self._normalise_host(h)
            if entry:
                self._hosts[entry["name"]] = entry
        self._guard = guard if guard is not None else bool(getattr(cfg, "guard", True))
        self._timeout = int(timeout if timeout is not None else getattr(cfg, "timeout", 60))
        self._log_path = get_config_dir() / "ssh_exec.log"
        self._runner = runner or subprocess.run

    @staticmethod
    def _normalise_host(h: Any) -> Optional[Dict[str, Any]]:
        if isinstance(h, dict):
            name = str(h.get("name", "")).strip()
            dest = str(h.get("dest", "")).strip()
            port = int(h.get("port", 0) or 0)
            identity = str(h.get("identity_file", "")).strip()
            desc = str(h.get("description", "")).strip()
            local = bool(h.get("local", False))
        else:  # SshHostConfig dataclass
            name = str(getattr(h, "name", "")).strip()
            dest = str(getattr(h, "dest", "")).strip()
            port = int(getattr(h, "port", 0) or 0)
            identity = str(getattr(h, "identity_file", "")).strip()
            desc = str(getattr(h, "description", "")).strip()
            local = bool(getattr(h, "local", False))
        if not name:
            return None
        # A dest of "local"/"localhost" is also accepted as the local marker,
        # so the PC can be declared without remembering the flag name.
        if dest.lower() in {"local", "localhost"}:
            local = True
        return {
            "name": name,
            "dest": dest or name,
            "port": port,
            "identity_file": identity,
            "description": desc,
            "local": local,
        }

    # -- spec -----------------------------------------------------------------

    @property
    def spec(self) -> ToolSpec:
        if self._hosts:
            listing = "; ".join(
                f"{n}"
                + (f" ({e['description']})" if e["description"] else "")
                + (" [this PC, local]" if e["local"] else "")
                for n, e in self._hosts.items()
            )
            host_desc = f"Allowed machines: {listing}."
        else:
            host_desc = "No machines are configured yet ([tools.ssh_exec] hosts)."
        return ToolSpec(
            name="ssh_exec",
            description=(
                "Run a shell command on one of the user's own machines and return "
                "its output. Remote machines go over SSH; a host marked as the "
                "local PC runs the command directly on this machine (so you can "
                "open a folder, launch an app, or run a script here yourself "
                "instead of telling the user to do it by hand). Use this to "
                "actually do the work (inspect, copy, extract, restart, open), "
                "not to hand the user commands to paste. " + host_desc
            ),
            parameters={
                "type": "object",
                "properties": {
                    "host": {
                        "type": "string",
                        "enum": list(self._hosts) or None,
                        "description": "Which machine to run on (one of the allowed names).",
                    },
                    "command": {
                        "type": "string",
                        "description": "The shell command to run on that machine.",
                    },
                },
                "required": ["host", "command"],
            },
            category="system",
            timeout_seconds=float(self._timeout + 20),
        )

    # -- execution ------------------------------------------------------------

    def execute(self, **params: Any) -> ToolResult:
        host = str(params.get("host", "")).strip()
        command = str(params.get("command", "")).strip()
        if not self._hosts:
            return self._fail(
                "No machines configured. Add [[tools.ssh_exec.hosts]] entries in config.toml."
            )
        if not host:
            return self._fail(f"Which machine? Allowed: {', '.join(self._hosts)}.")
        entry = self._hosts.get(host)
        if entry is None:
            return self._fail(
                f"Unknown machine '{host}'. Allowed: {', '.join(self._hosts)}."
            )
        if not command:
            return self._fail("No command given.")
        if self._guard:
            reason = guard_reason(command)
            if reason is not None:
                self._log(host, command, "BLOCKED", f"guard: {reason}")
                return self._fail(
                    f"Refused: this command would {reason}. The safety guard blocked "
                    "it. If you are sure, the user can run it themselves or turn off "
                    "[tools.ssh_exec] guard."
                )
        try:
            if entry["local"]:
                code, out = self._local(entry, command)
            else:
                code, out = self._ssh(entry, command)
        except _SshError as exc:
            self._log(host, command, "ERROR", str(exc))
            return self._fail(str(exc))
        self._log(host, command, str(code), out)
        body = out if out.strip() else "(no output)"
        if code != 0:
            return self._fail(f"Exit code {code} on {host}:\n{body}")
        return self._ok(body)

    # -- helpers --------------------------------------------------------------

    def _local(self, entry: Dict[str, Any], command: str) -> Tuple[int, str]:
        """Run *command* on THIS machine through the native shell.

        The point is the same as the SSH path: let the assistant actually do
        the work on the user's PC (open a folder, launch an app, run a script)
        instead of handing over instructions. On Windows this is ``cmd.exe``,
        so ordinary commands (``explorer``, ``start``, ``dir``) work as typed.
        """
        if os.name == "nt":
            args: List[str] = ["cmd.exe", "/c", command]
        else:
            args = ["/bin/sh", "-c", command]
        try:
            proc = self._runner(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout,
            )
        except FileNotFoundError as exc:
            raise _SshError("local shell not found on this machine.") from exc
        except subprocess.TimeoutExpired as exc:
            raise _SshError(
                f"the command did not finish within {self._timeout}s on "
                f"{entry['name']} (this PC)."
            ) from exc
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        return proc.returncode, out

    def _ssh(self, entry: Dict[str, Any], command: str) -> Tuple[int, str]:
        args: List[str] = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=8",
        ]
        if entry["port"]:
            args += ["-p", str(int(entry["port"]))]
        if entry["identity_file"]:
            args += ["-i", str(Path(entry["identity_file"]).expanduser())]
        args += [entry["dest"], command]
        try:
            proc = self._runner(
                args,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout,
            )
        except FileNotFoundError as exc:
            raise _SshError("ssh client not found on this machine.") from exc
        except subprocess.TimeoutExpired as exc:
            raise _SshError(
                f"{entry['name']} did not answer within {self._timeout}s."
            ) from exc
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        return proc.returncode, out

    def _log(self, host: str, command: str, code: str, output: str) -> None:
        try:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            with self._log_path.open("a", encoding="utf-8") as fh:
                stamp = time.strftime("%Y-%m-%d %H:%M:%S")
                cmd = " ".join(command.split())
                fh.write(
                    f"{stamp}\t{host}\t[{code}]\t{cmd[:300]}\t"
                    f"{' '.join(output.split())[:200]}\n"
                )
        except OSError:
            pass

    def _ok(self, content: str) -> ToolResult:
        return ToolResult(tool_name="ssh_exec", success=True, content=content)

    def _fail(self, content: str) -> ToolResult:
        return ToolResult(tool_name="ssh_exec", success=False, content=content)


class _SshError(Exception):
    pass
