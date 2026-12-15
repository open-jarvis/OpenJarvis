"""Tests for release-tag and pinned nested-installer selection in install.sh (#1376)."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_INSTALL_SH = _REPO_ROOT / "scripts" / "install" / "install.sh"
_STUBS_DIR = _REPO_ROOT / "tests" / "install" / "bash" / "stubs"


def _make_stub_env(
    tmp_path: Path, *, with_release_tags: bool = True, preinstalled_tools: bool = False
) -> tuple[dict[str, str], Path]:
    home = tmp_path / "home"
    home.mkdir()
    stubs = tmp_path / "stubs"
    shutil.copytree(_STUBS_DIR, stubs)

    uv_bin_dir = tmp_path / "uv_bin"
    uv_bin_dir.mkdir()
    uv_script = f"""#!/usr/bin/env bash
echo "$@" >> "{tmp_path / 'uv.log'}"
if [[ "$1" == "venv" ]]; then
    venv_path="${{@: -1}}"
    mkdir -p "$venv_path/bin"
    printf '#!/usr/bin/env bash\\nexit 0\\n' > "$venv_path/bin/jarvis"
    chmod +x "$venv_path/bin/jarvis"
    printf '#!/usr/bin/env bash\\nexec "{sys.executable}" "$@"\\n' \\
        > "$venv_path/bin/python"
    chmod +x "$venv_path/bin/python"
fi
exit 0
"""
    if preinstalled_tools:
        uv_stub = stubs / "uv"
        uv_stub.write_text(uv_script, encoding="utf-8")
        uv_stub.chmod(0o755)
    else:
        (stubs / "uv").unlink(missing_ok=True)
        (stubs / "ollama").unlink(missing_ok=True)
        (home / ".local" / "bin").mkdir(parents=True)
        installed_uv = home / ".local" / "bin" / "uv"
        installed_uv.write_text(uv_script, encoding="utf-8")
        installed_uv.chmod(0o755)

    # Replace sh so we can verify OLLAMA_VERSION env passed to the piped installer.
    sh_log = tmp_path / "sh.log"
    sh_stub = stubs / "sh"
    ollama_dst = home / ".local" / "bin" / "ollama"
    sh_stub.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "OLLAMA_VERSION=${{OLLAMA_VERSION:-}}" >> "{sh_log}"\n'
        'if [[ -n "${OLLAMA_VERSION:-}" ]]; then\n'
        f'    mkdir -p "{ollama_dst.parent}"\n'
        f'    printf "#!/usr/bin/env bash\\nexit 0\\n" > "{ollama_dst}"\n'
        f'    chmod +x "{ollama_dst}"\n'
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    sh_stub.chmod(0o755)

    if with_release_tags:
        git_stub = stubs / "git"
        real_stub = _STUBS_DIR / "git"
        git_stub.write_text(
            f"""#!/usr/bin/env bash
echo "$@" >> "{tmp_path / 'git.log'}"
if [[ "$1" == "ls-remote" ]]; then
    printf "111\\trefs/tags/v1.0.2\\n"
    printf "222\\trefs/tags/v1.0.10\\n"
    printf "333\\trefs/tags/v1.0.11.dev4\\n"
    exit 0
fi
exec "{real_stub}" "$@"
""",
            encoding="utf-8",
        )
        git_stub.chmod(0o755)

    env = {
        "PATH": f"{stubs}:/usr/bin:/bin",
        "HOME": str(home),
        "OPENJARVIS_HOME": str(home / ".openjarvis"),
        "PYTHONPATH": str(_REPO_ROOT / "src"),
        "GIT_STUB_LOG": str(tmp_path / "git.log"),
        "CURL_STUB_LOG": str(tmp_path / "curl.log"),
        "UV_STUB_LOG": str(tmp_path / "uv.log"),
        "OLLAMA_STUB_LOG": str(tmp_path / "ollama.log"),
    }
    return env, sh_log


def test_installer_pins_uv_ollama_and_defaults_to_latest_release_tag(tmp_path: Path):
    env, sh_log = _make_stub_env(
        tmp_path, with_release_tags=True, preinstalled_tools=False
    )
    # Put ~/.local/bin after install_uv via export PATH inside install.sh,
    # while ollama is picked up by wait_for_ollama / pgrep check cleanly.
    res = subprocess.run(
        ["bash", str(_INSTALL_SH), "--no-bg-orchestrator", "--minimal"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr + res.stdout

    git_log = (tmp_path / "git.log").read_text(encoding="utf-8")
    curl_log = (tmp_path / "curl.log").read_text(encoding="utf-8")
    sh_calls = sh_log.read_text(encoding="utf-8")

    assert "clone --filter=blob:none --branch v1.0.10 " in git_log
    assert "https://astral.sh/uv/0.13.15/install.sh" in curl_log
    assert "https://ollama.com/install.sh" in curl_log
    assert "OLLAMA_VERSION=0.40.22" in sh_calls


def test_installer_main_flag_opts_into_main_branch(tmp_path: Path):
    env, _ = _make_stub_env(
        tmp_path, with_release_tags=True, preinstalled_tools=True
    )
    res = subprocess.run(
        ["bash", str(_INSTALL_SH), "--no-bg-orchestrator", "--minimal", "--main"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr + res.stdout

    git_log = (tmp_path / "git.log").read_text(encoding="utf-8")
    assert "clone --filter=blob:none --branch main " in git_log
