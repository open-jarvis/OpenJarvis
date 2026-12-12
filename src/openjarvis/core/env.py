"""Lightweight ``.env`` loader for OpenJarvis.

Loads environment variables from ``.env`` files (such as ``~/.openjarvis/.env``
and the current working directory's ``.env``) without overriding variables that
are already exported in ``os.environ``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Optional

from openjarvis.core.paths import get_config_dir


def _parse_env_file(path: Path) -> dict[str, str]:
    """Parse ``KEY=VALUE`` pairs from a dotenv file without external deps."""
    parsed: dict[str, str] = {}
    try:
        raw_lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return parsed

    for raw_line in raw_lines:
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].strip()
        parsed[key] = value
    return parsed


def default_env_paths() -> list[Path]:
    """Return candidate ``.env`` files in precedence order (first wins)."""
    candidates: list[Path] = []
    cwd_env = Path.cwd() / ".env"
    candidates.append(cwd_env)

    # Repo root (useful when running editable installs from another cwd).
    repo_env = Path(__file__).resolve().parents[3] / ".env"
    if repo_env != cwd_env:
        candidates.append(repo_env)

    config_env = get_config_dir() / ".env"
    if config_env not in candidates:
        candidates.append(config_env)

    return candidates


def load_env_files(
    paths: Optional[Iterable[Path | str]] = None,
    *,
    override: bool = False,
) -> list[Path]:
    """Load key/value pairs from existing ``.env`` files into ``os.environ``.

    Uses ``python-dotenv`` when installed and falls back to the built-in
    parser otherwise. Never overwrites existing environment variables unless
    ``override=True``.
    """
    loaded: list[Path] = []
    target_paths = (
        [Path(p) for p in paths] if paths is not None else default_env_paths()
    )

    try:
        from dotenv import dotenv_values  # type: ignore[import-not-found]
    except ImportError:
        dotenv_values = None  # type: ignore[assignment]

    for env_path in target_paths:
        if not env_path.is_file():
            continue
        if dotenv_values is not None:
            values = {
                k: v for k, v in dotenv_values(env_path).items() if k and v is not None
            }
        else:
            values = _parse_env_file(env_path)
        for key, value in values.items():
            if override or not os.environ.get(key):
                os.environ[key] = value
        loaded.append(env_path)

    return loaded


__all__ = ["default_env_paths", "load_env_files"]
