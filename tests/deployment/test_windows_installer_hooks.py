"""Guard the Windows installer hooks that stop the bundled Ollama."""

from __future__ import annotations

import base64
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WINDOWS = ROOT / "frontend/src-tauri/windows"


def script_text() -> str:
    return (
        (WINDOWS / "stop-bundled-ollama.ps1")
        .read_text(encoding="utf-8")
        .replace("\r\n", "\n")
    )


def msi_command() -> str:
    wxs = (WINDOWS / "stop-bundled-ollama.wxs").read_text(encoding="utf-8")
    return re.search(r'ExeCommand="([^"]*)"', wxs).group(1)


def test_msi_embeds_the_current_stop_script():
    encoded = re.search(r"-EncodedCommand (\S+)$", msi_command()).group(1)
    assert base64.b64decode(encoded).decode("utf-16-le") == script_text()


def test_install_folder_is_never_part_of_a_command_line():
    # The folder is passed as the working directory; a name with quotes or
    # brackets must never reach PowerShell or MSI formatting as text.
    assert re.findall(r"\[[^\]]+\]", msi_command()) == ["[System64Folder]"]
    nsis_exec = [
        line
        for line in (WINDOWS / "hooks.nsh").read_text(encoding="utf-8").splitlines()
        if "nsExec::" in line
    ]
    assert nsis_exec and all("$INSTDIR" not in line for line in nsis_exec)
