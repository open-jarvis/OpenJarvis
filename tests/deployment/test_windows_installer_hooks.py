"""Guard the Windows installer hooks that stop the bundled Ollama."""

from __future__ import annotations

import base64
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WINDOWS = ROOT / "frontend/src-tauri/windows"
SMOKE_TEST = ROOT / "frontend/src-tauri/scripts/verify-windows-install.ps1"
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell.exe")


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


@pytest.mark.skipif(POWERSHELL is None, reason="PowerShell is unavailable")
@pytest.mark.parametrize("existing", ["install", "twin"])
def test_installer_smoke_test_preserves_existing_directories(tmp_path, existing):
    install = tmp_path / "Open Jarvis [nsis] O'Brien"
    twin = tmp_path / "Open Jarvis nsis O'Brien"
    directory = install if existing == "install" else twin
    directory.mkdir()
    sentinel = directory / "ollama.exe"
    sentinel.write_bytes(b"original file")
    other_file = directory / "owner-data.txt"
    other_file.write_text("keep", encoding="utf-8")

    # These paths only have to exist. The safety check must run before
    # the script attempts to start an installer or create its log directory.
    placeholder = tmp_path / "never-run.txt"
    placeholder.touch()
    log_dir = tmp_path / "logs"
    result = subprocess.run(
        [
            POWERSHELL,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(SMOKE_TEST),
            "-Format",
            "nsis",
            "-V1",
            str(placeholder),
            "-V2",
            str(placeholder),
            "-Stage",
            str(tmp_path),
            "-Sidecar",
            str(placeholder),
            "-V2Version",
            "1.0.2",
            "-InstallDir",
            str(install),
            "-LogDir",
            str(log_dir),
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )

    assert result.returncode != 0
    assert f"Smoke-test {existing} directory already exists" in result.stderr
    assert sentinel.read_bytes() == b"original file"
    assert other_file.read_text(encoding="utf-8") == "keep"
    assert not log_dir.exists()
