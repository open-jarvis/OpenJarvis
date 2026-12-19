"""Guards for the openjarvis-rust packaging split (#584 / #615).

``openjarvis_rust`` is the native PyO3 extension. It is NOT published to PyPI,
so it must not appear in the published ``desktop`` extra — listing it there
breaks ``pip install openjarvis[desktop]`` at install time. It lives in the uv
``desktop-native`` dependency group instead (excluded from wheel metadata),
which the desktop app installs from source via
``uv sync --group desktop-native``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest
import tomllib

ROOT = Path(__file__).resolve().parent.parent.parent
PYPROJECT = ROOT / "pyproject.toml"
DESKTOP_LIB_RS = ROOT / "frontend" / "src-tauri" / "src" / "lib.rs"
WINDOWS_INSTALL_PS1 = ROOT / "deploy" / "windows" / "install.ps1"
QUICKSTART_SH = ROOT / "scripts" / "quickstart.sh"
CLAUDE_RUNNER = ROOT / "src" / "openjarvis" / "agents" / "claude_code_runner"


def _pyproject() -> dict:
    return tomllib.loads(PYPROJECT.read_text())


def test_openjarvis_rust_not_in_published_desktop_extra() -> None:
    desktop = _pyproject()["project"]["optional-dependencies"]["desktop"]
    assert not any("openjarvis-rust" in dep for dep in desktop), (
        "openjarvis-rust must not be in the published `desktop` extra — it is "
        "not on PyPI, so it breaks `pip install openjarvis[desktop]`."
    )


def test_security_patch_python_floor_and_intel_mac_speech_wheels() -> None:
    from packaging.specifiers import SpecifierSet

    supported = SpecifierSet(_pyproject()["project"]["requires-python"])
    assert all(v in supported for v in ["3.11", "3.12", "3.13"])
    assert all(v not in supported for v in ["3.10", "3.14"])
    extras = _pyproject()["project"]["optional-dependencies"]
    constraint = (
        "onnxruntime<1.24; sys_platform == 'darwin' and platform_machine == 'x86_64'"
    )

    assert constraint in extras["desktop"]
    assert constraint in extras["speech"]


def test_desktop_and_speech_wheels_require_patched_setuptools() -> None:
    from packaging.requirements import Requirement

    extras = _pyproject()["project"]["optional-dependencies"]
    for extra in ("desktop", "speech", "voice"):
        requirements = {r.name: r for r in map(Requirement, extras[extra])}
        supported = requirements["setuptools"].specifier
        assert "80.10.2" not in supported
        assert "84.0.0" not in supported
        assert "84.2.1" in supported


def test_openjarvis_rust_lives_in_uv_dependency_group() -> None:
    group = _pyproject()["dependency-groups"]["desktop-native"]
    assert any("openjarvis-rust" in dep for dep in group)


def test_openjarvis_rust_has_local_uv_path_source() -> None:
    src = _pyproject()["tool"]["uv"]["sources"]["openjarvis-rust"]
    assert src["path"] == "rust/crates/openjarvis-python"


def test_desktop_app_syncs_the_native_group() -> None:
    # Otherwise the group's openjarvis_rust is never installed for the app.
    assert '"desktop-native"' in DESKTOP_LIB_RS.read_text(), (
        "the desktop app must `uv sync --group desktop-native` so the native "
        "extension is built at launch."
    )


def test_windows_installer_syncs_the_native_group() -> None:
    # The Windows source installer does not run maturin separately.
    assert (
        "& $uvExe sync --extra desktop --group desktop-native"
        in WINDOWS_INSTALL_PS1.read_text()
    ), (
        "the Windows installer must include `--group desktop-native` so "
        "openjarvis_rust is built during source install."
    )


def test_windows_installer_failure_does_not_exit_interactive_host() -> None:
    installer = WINDOWS_INSTALL_PS1.read_text(encoding="utf-8")
    write_fail = installer.split("function Write-Fail", maxsplit=1)[1].split(
        "# ---------------------------------------------------------------------------",
        maxsplit=1,
    )[0]

    assert "throw [System.InvalidOperationException]" in write_fail
    assert "exit 1" not in write_fail


def test_windows_installer_runs_ollama_setup_unattended() -> None:
    # OllamaSetup.exe is Inno Setup; the NSIS-style /S opens the wizard and
    # hangs the installer forever.
    installer = WINDOWS_INSTALL_PS1.read_text(encoding="utf-8")
    assert "'/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART'" in installer
    assert "-ArgumentList '/S'" not in installer


def test_windows_powershell_scripts_are_ascii() -> None:
    # Windows PowerShell 5.1 reads BOM-less files as ANSI, so a UTF-8 em dash
    # decodes to bytes that include a smart quote and breaks string parsing.
    for script in sorted((ROOT / "deploy" / "windows").glob("*.ps1")):
        raw = script.read_bytes()
        if raw.startswith(b"\xef\xbb\xbf"):
            continue
        offenders = [
            number
            for number, line in enumerate(raw.splitlines(), start=1)
            if not line.isascii()
        ]
        assert not offenders, (
            f"{script.name} has non-ASCII characters on lines {offenders}; "
            "use ASCII or save the file with a UTF-8 BOM."
        )


def test_quickstart_installs_web_search_dependencies() -> None:
    quickstart = QUICKSTART_SH.read_text()
    assert "--extra tools-search" in quickstart
    assert "already running on port 8000" in quickstart


def test_claude_runner_wheel_maps_only_runtime_files() -> None:
    wheel = _pyproject()["tool"]["hatch"]["build"]["targets"]["wheel"]
    force_include = wheel["force-include"]
    source = "src/openjarvis/agents/claude_code_runner"

    assert source not in force_include
    for filename in ("index.mjs", "package.json"):
        assert force_include[f"{source}/{filename}"] == (
            f"_node_modules/claude_code_runner/{filename}"
        )
        assert (CLAUDE_RUNNER / filename).is_file()
    assert f"/{source}" in wheel["exclude"]


def test_sdist_omits_desktop_binaries_and_rebuilds_runtime_wheel(tmp_path) -> None:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is required for archive-content validation")

    project = tmp_path / "project"
    project.mkdir()
    runtime_sources = (
        "src/openjarvis/__init__.py",
        "src/openjarvis/templates/data/assistant.toml",
    )
    force_include = _pyproject()["tool"]["hatch"]["build"]["targets"]["wheel"][
        "force-include"
    ]
    for relative in (
        "pyproject.toml",
        ".gitignore",
        "README.md",
        "LICENSE",
        *runtime_sources,
    ):
        destination = project / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, destination)
    for relative in force_include:
        source, destination = ROOT / relative, project / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(
                source,
                destination,
                ignore=shutil.ignore_patterns("node_modules", "__pycache__"),
            )
        else:
            shutil.copy2(source, destination)

    binary_dirs = ("desktop/src-tauri/binaries", "frontend/src-tauri/binaries")
    for relative in binary_dirs:
        directory = project / relative
        directory.mkdir(parents=True)
        (directory / "bundled-native-executable").write_bytes(b"native binary")
    # Keep buildable desktop source; only prebuilt executables are excluded.
    desktop_source = "frontend/src-tauri/src/lib.rs"
    (project / desktop_source).parent.mkdir(parents=True)
    (project / desktop_source).write_text("// desktop source\n")
    generated_assets = {
        "src/openjarvis/server/static/index.html": (
            '<script src="assets/app.js"></script>'
        ),
        "src/openjarvis/server/static/assets/app.js": "// generated frontend\n",
    }
    for relative, contents in generated_assets.items():
        asset = project / relative
        asset.parent.mkdir(parents=True, exist_ok=True)
        asset.write_text(contents)

    dist = tmp_path / "dist"
    # uv's default build creates the wheel from the newly built sdist.
    subprocess.run(
        [uv, "build", "--out-dir", str(dist)],
        cwd=project,
        env=os.environ | {"SETUPTOOLS_SCM_PRETEND_VERSION": "1.0.0"},
        check=True,
        capture_output=True,
        text=True,
        timeout=90,
    )
    with tarfile.open(next(dist.glob("*.tar.gz"))) as archive:
        source_files = {member.name.split("/", 1)[1] for member in archive.getmembers()}
    assert not any(
        name.startswith(f"{directory}/")
        for name in source_files
        for directory in binary_dirs
    )
    assert desktop_source in source_files
    assert set(runtime_sources) <= source_files
    assert set(generated_assets) <= source_files
    with zipfile.ZipFile(next(dist.glob("*.whl"))) as archive:
        wheel_files = set(archive.namelist())
    assert {source.removeprefix("src/") for source in runtime_sources} <= wheel_files
    assert {source.removeprefix("src/") for source in generated_assets} <= wheel_files
    for source, destination in force_include.items():
        if (project / source).is_file():
            assert destination in wheel_files
        else:
            for path in (project / source).rglob("*"):
                if path.is_file():
                    assert f"{destination}/{path.relative_to(project / source)}" in (
                        wheel_files
                    )
