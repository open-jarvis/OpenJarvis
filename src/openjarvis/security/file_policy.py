"""File sensitivity policy — block access to secrets, credentials, and keys."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Iterator, List, Union

DEFAULT_SENSITIVE_PATTERNS: frozenset[str] = frozenset(
    {
        ".env",
        ".env.*",
        "*.env",
        ".secret",
        "*.secrets",
        "credentials.*",
        "*.pem",
        "*.key",
        "*.p12",
        "*.pfx",
        "*.jks",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
        "id_ecdsa_sk",
        "id_ed25519_sk",
        "*.kdbx",
        ".npmrc",
        ".pypirc",
        ".htpasswd",
        ".pgpass",
        ".netrc",
        ".git-credentials",
        "credentials",
        "shadow",
        "gshadow",
        "pass.txt",
        "password.txt",
        "passwords.txt",
    }
)


def get_workspace_roots() -> tuple[Path, ...]:
    """Resolve the configured indexing workspace roots.

    When OPENJARVIS_WORKSPACE is unset, the current working directory is the
    fail-closed default. This prevents memory indexing from becoming an
    arbitrary-filesystem read primitive.
    """
    workspace = os.environ.get("OPENJARVIS_WORKSPACE", "").strip()
    candidates = (
        workspace.split(os.pathsep)
        if workspace
        else (str(Path.cwd()),)
    )
    roots: list[Path] = []
    for candidate in candidates:
        candidate = candidate.strip()
        if not candidate:
            continue
        try:
            root = Path(candidate).expanduser().resolve(strict=False)
        except (OSError, RuntimeError):
            continue
        if root not in roots:
            roots.append(root)
    return tuple(roots)


def is_path_within_workspace(
    path: Union[str, Path],
    roots: Iterable[Union[str, Path]] | None = None,
) -> bool:
    """Whether a resolved path is contained by an allowed workspace root."""
    try:
        target = Path(path).expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        return False
    workspace_roots = (
        tuple(Path(root).expanduser().resolve(strict=False) for root in roots)
        if roots is not None
        else get_workspace_roots()
    )
    return any(
        target == root or root in target.parents
        for root in workspace_roots
    )


def is_sensitive_file(path: Union[str, Path]) -> bool:
    """Return ``True`` if *path* matches a sensitive file pattern.

    Checks the original path, symlink targets, and resolved path against
    ``DEFAULT_SENSITIVE_PATTERNS``. A symlink must not bypass the policy by
    hiding a sensitive name anywhere in its chain.
    Uses the Rust implementation when available, falls back to Python.
    """
    try:
        from openjarvis._rust_bridge import get_rust_module

        _rust = get_rust_module()
        check = _rust.is_sensitive_file
    except ImportError:
        check = _is_sensitive_file_py

    return any(check(str(candidate)) for candidate in _paths_for_policy(Path(path)))


def _paths_for_policy(path: Path) -> Iterator[Path]:
    """Keep sensitive names that full resolution would discard."""
    yield path
    candidate = path
    for _ in range(40):
        try:
            target = candidate.readlink()
        except OSError:
            break
        candidate = target if target.is_absolute() else candidate.parent / target
        yield candidate

    try:
        # Also resolve symlinks in parent directories and normalize the target.
        yield path.resolve(strict=False)
    except (OSError, RuntimeError):
        # Missing files and loops retain the checks above. The filesystem
        # operation will report its own error when a path is not usable.
        return


def _is_sensitive_file_py(path_str: str) -> bool:
    """Pure-Python fallback for sensitive file detection."""
    import fnmatch

    # Compare case-insensitively: on macOS and Windows ".ENV" or "Id_Rsa" name
    # the same file as ".env" / "id_rsa". The patterns are all lowercase.
    p = Path(path_str)
    name = p.name.lower()
    # Match both the literal name and its Win32-compatible basename. NTFS
    # streams and trailing dots/spaces must not hide a credential filename.
    alias = name.partition(":")[0].rstrip(" .")
    full = str(p).lower()
    for pattern in DEFAULT_SENSITIVE_PATTERNS:
        if any(fnmatch.fnmatchcase(value, pattern) for value in (name, alias, full)):
            return True
    return False


def filter_sensitive_paths(paths: Iterable[Union[str, Path]]) -> List[Path]:
    """Return only non-sensitive paths from *paths*."""
    return [Path(p) for p in paths if not is_sensitive_file(p)]


__all__ = [
    "DEFAULT_SENSITIVE_PATTERNS",
    "filter_sensitive_paths",
    "get_workspace_roots",
    "is_sensitive_file",
    "is_path_within_workspace",
]
