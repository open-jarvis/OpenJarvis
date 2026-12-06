"""ftp — browse and transfer files over FTP on the user's own devices.

Built for the recurring need to reach a networked device with FTP (a PS4, a NAS,
a box) and actually copy or extract a file, instead of handing the user a script
to paste. Credentials come from the shared coffre by name (so nothing is typed
in clear) or directly as arguments; anonymous FTP works with neither.

Downloads and uploads stay inside the user's allowed directories
(``[security] allowed_dirs``), so the tool can't scatter files anywhere.
"""

from __future__ import annotations

import ftplib
import os
from pathlib import Path
from typing import Any, List, Optional, Tuple

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.security import vault
from openjarvis.tools._paths import resolve_allowed_dirs
from openjarvis.tools._stubs import BaseTool, ToolSpec


@ToolRegistry.register("ftp")
class FtpTool(BaseTool):
    """List, download and upload files over FTP."""

    tool_id = "ftp"

    def __init__(self, allowed_dirs: Optional[List[str]] = None) -> None:
        self._allowed_dirs_arg = allowed_dirs

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="ftp",
            description=(
                "Browse and transfer files over FTP on the user's own devices "
                "(PS4, NAS, box...). action=list: list a remote directory; "
                "action=download: fetch a remote file into the user's folder; "
                "action=upload: send a local file to the device. Give host (and "
                "port if not 21). For login, either pass user/password, or "
                "credential=<name> to take them from the coffre, or leave empty for "
                "anonymous."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "download", "upload"],
                    },
                    "host": {"type": "string", "description": "FTP host or IP."},
                    "port": {"type": "integer", "description": "FTP port (default 21)."},
                    "path": {
                        "type": "string",
                        "description": "Remote path (dir to list, or file to get/put).",
                    },
                    "local_path": {
                        "type": "string",
                        "description": "Local file path (download target / upload source), inside an allowed folder.",
                    },
                    "user": {"type": "string", "description": "FTP user (optional)."},
                    "password": {"type": "string", "description": "FTP password (optional)."},
                    "credential": {
                        "type": "string",
                        "description": "Coffre entry name; uses <NAME>_USER/<NAME>_PASS, or <NAME>_PASS with 'user'.",
                    },
                    "passive": {"type": "boolean", "description": "Passive mode (default true)."},
                },
                "required": ["action", "host"],
            },
            category="network",
            timeout_seconds=90.0,
        )

    # -- execution ------------------------------------------------------------

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action", "")).strip()
        host = str(params.get("host", "")).strip()
        if not host:
            return self._fail("An FTP host is required.")
        try:
            user, password = self._credentials(params)
        except vault.VaultError as exc:
            return self._fail(str(exc))

        port = int(params.get("port") or 21)
        passive = params.get("passive")
        passive = True if passive is None else bool(passive)
        try:
            ftp = ftplib.FTP()
            ftp.connect(host, port, timeout=30)
            ftp.login(user or "anonymous", password or "anonymous@")
            ftp.set_pasv(passive)
        except (ftplib.all_errors, OSError) as exc:
            return self._fail(f"FTP connection failed: {exc}")

        try:
            if action == "list":
                return self._list(ftp, str(params.get("path", ".") or "."))
            if action == "download":
                return self._download(
                    ftp, str(params.get("path", "")), params.get("local_path")
                )
            if action == "upload":
                return self._upload(
                    ftp, str(params.get("path", "")), params.get("local_path")
                )
            return self._fail(f"Unknown action: {action}")
        except (ftplib.all_errors, OSError) as exc:
            return self._fail(f"FTP error: {exc}")
        finally:
            try:
                ftp.quit()
            except (ftplib.all_errors, OSError):
                try:
                    ftp.close()
                except OSError:
                    pass

    # -- helpers --------------------------------------------------------------

    def _credentials(self, params: dict) -> Tuple[str, str]:
        user = str(params.get("user", "") or "")
        password = str(params.get("password", "") or "")
        cred = str(params.get("credential", "") or "").strip()
        if cred:
            # Prefer <NAME>_USER/<NAME>_PASS; fall back to <NAME>_PASS + given user.
            cu = vault.get(f"{cred}_USER")
            cp = vault.get(f"{cred}_PASS")
            if cp is None and cu is None:
                cp = vault.require(cred)  # a bare entry holding the password
            if not vault.is_open():
                raise vault.VaultLocked(
                    "The coffre is locked — open it (Coffre GPG) or pass user/password."
                )
            user = cu if cu is not None else user
            password = cp if cp is not None else password
        return user, password

    def _list(self, ftp: ftplib.FTP, path: str) -> ToolResult:
        lines: List[str] = []
        try:
            ftp.retrlines(f"LIST {path}", lines.append)
        except ftplib.error_perm as exc:
            return self._fail(f"Cannot list {path}: {exc}")
        body = "\n".join(lines) if lines else "(empty)"
        return self._ok(f"{path}:\n{body}")

    def _download(self, ftp: ftplib.FTP, remote: str, local: Any) -> ToolResult:
        if not remote:
            return self._fail("A remote file path is required for download.")
        try:
            target = self._resolve_local(local, default_name=os.path.basename(remote))
        except _PathError as exc:
            return self._fail(str(exc))
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("wb") as fh:
            ftp.retrbinary(f"RETR {remote}", fh.write)
        size = target.stat().st_size
        return self._ok(f"Downloaded {remote} -> {target} ({size} bytes).")

    def _upload(self, ftp: ftplib.FTP, remote: str, local: Any) -> ToolResult:
        if not remote:
            return self._fail("A remote destination path is required for upload.")
        try:
            source = self._resolve_local(local, must_exist=True)
        except _PathError as exc:
            return self._fail(str(exc))
        with source.open("rb") as fh:
            ftp.storbinary(f"STOR {remote}", fh)
        return self._ok(f"Uploaded {source} -> {remote}.")

    def _resolve_local(
        self, local: Any, default_name: str = "", must_exist: bool = False
    ) -> Path:
        allowed = resolve_allowed_dirs(self._allowed_dirs_arg)
        if not allowed:
            # Unrestricted policy: allow anywhere the user configured that way.
            if not local:
                raise _PathError("A local_path is required.")
            return Path(str(local)).expanduser()
        roots = [Path(d).expanduser().resolve() for d in allowed]
        if local:
            p = Path(str(local)).expanduser()
            if not p.is_absolute():
                p = roots[0] / p
            p = p.resolve()
        else:
            if not default_name:
                raise _PathError("A local_path is required.")
            p = (roots[0] / default_name).resolve()
        if not any(_within(p, root) for root in roots):
            raise _PathError(
                "local_path must be inside an allowed folder: " + ", ".join(allowed)
            )
        if must_exist and not p.exists():
            raise _PathError(f"Local file not found: {p}")
        return p

    def _ok(self, content: str) -> ToolResult:
        return ToolResult(tool_name="ftp", success=True, content=content)

    def _fail(self, content: str) -> ToolResult:
        return ToolResult(tool_name="ftp", success=False, content=content)


class _PathError(Exception):
    pass


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False
