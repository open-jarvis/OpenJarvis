"""Secure file and directory creation helpers.

All OpenJarvis data files under ``~/.openjarvis/`` should be created
through these helpers to ensure consistent, restrictive permissions.
"""

from __future__ import annotations

import json
import os
import secrets
import stat
import tempfile
from pathlib import Path
from typing import Any


def _reject_symlink_components(path: Path) -> None:
    absolute = path if path.is_absolute() else Path.cwd() / path
    absolute = Path(os.path.abspath(str(absolute)))
    if os.name == "nt":
        current = Path(absolute.anchor)
        parts = absolute.parts[1:] if absolute.anchor else absolute.parts
    else:
        current = Path("/")
        parts = absolute.parts[1:]
    for index, part in enumerate(parts):
        if not part:
            continue
        current = current / part
        try:
            mode = os.lstat(current).st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(mode):
            raise RuntimeError(f"Refusing to follow symlink in path: {current}")
        if index < len(parts) - 1 and not stat.S_ISDIR(mode):
            raise RuntimeError(f"Path component is not a directory: {current}")


def _open_directory_chain(directory: Path) -> int | None:
    """Open an absolute directory chain relative to dirfds with O_NOFOLLOW."""
    if os.name == "nt":
        return None
    if not hasattr(os, "O_DIRECTORY") or not hasattr(os, "O_NOFOLLOW"):
        return None
    if not hasattr(os, "supports_dir_fd") or os.open not in os.supports_dir_fd:
        return None
    absolute = Path(os.path.abspath(str(directory)))
    if not absolute.is_absolute():
        return None
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in absolute.parts[1:]:
            if not part:
                continue
            try:
                os.mkdir(part, mode=0o700, dir_fd=fd)
            except FileExistsError:
                pass
            try:
                component = os.stat(part, dir_fd=fd, follow_symlinks=False)
            except OSError as exc:
                raise RuntimeError(f"Could not inspect path component: {part}") from exc
            if stat.S_ISLNK(component.st_mode):
                raise RuntimeError(f"Refusing to follow symlink in path: {absolute}")
            if not stat.S_ISDIR(component.st_mode):
                raise RuntimeError(f"Path component is not a directory: {part}")
            next_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


def secure_mkdir(path: Path, mode: int = 0o700) -> Path:
    """Create a directory with restrictive permissions.

    Creates parent directories as needed, then sets *mode* on the
    target directory (even if it already exists).
    """
    fd = _open_directory_chain(path)
    if fd is not None:
        try:
            os.fchmod(fd, mode)
        finally:
            os.close(fd)
        return path
    _reject_symlink_components(path)
    path.mkdir(parents=True, exist_ok=True)
    if not path.is_dir():
        raise RuntimeError(f"Refusing to open non-directory path: {path}")
    os.chmod(path, mode)
    return path


def secure_create(path: Path, mode: int = 0o600) -> Path:
    """Ensure a file exists with restrictive permissions.

    Creates the parent directory with ``0o700`` if needed, touches the
    file if it doesn't exist, and sets *mode* on it.
    """
    secure_mkdir(path.parent, mode=0o700)
    parent_fd = _open_directory_chain(path.parent)
    if parent_fd is not None:
        name = path.name
        try:
            st = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            st = None
        if st is not None:
            if stat.S_ISLNK(st.st_mode):
                os.close(parent_fd)
                raise RuntimeError(f"Refusing to follow symlink: {path}")
            if not stat.S_ISREG(st.st_mode):
                os.close(parent_fd)
                raise RuntimeError(f"Refusing to open non-regular file: {path}")
        flags = os.O_WRONLY | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(name, flags, mode, dir_fd=parent_fd)
        except OSError as exc:
            os.close(parent_fd)
            raise RuntimeError(f"Refusing unsafe file open: {path}") from exc
        try:
            actual = os.fstat(fd)
            if not stat.S_ISREG(actual.st_mode):
                raise RuntimeError(f"Refusing to open non-regular file: {path}")
            os.fchmod(fd, mode)
        finally:
            os.close(fd)
            os.close(parent_fd)
        return path
    _reject_symlink_components(path)
    if path.is_symlink():
        raise RuntimeError(f"Refusing to follow symlink: {path}")
    if not path.exists():
        path.touch()
    elif not path.is_file():
        raise RuntimeError(f"Refusing to open non-regular file: {path}")
    os.chmod(path, mode)
    return path


def secure_write_text(
    path: Path,
    content: str,
    *,
    mode: int = 0o600,
    encoding: str = "utf-8",
) -> Path:
    """Atomically replace *path* with owner-only text content.

    The temporary file is created in the destination directory so
    :func:`os.replace` remains atomic. Permissions are restricted before
    secret bytes are written, then re-applied after replacement for platforms
    whose replace semantics preserve the destination's prior mode.
    """
    secure_mkdir(path.parent, mode=0o700)
    parent_fd = _open_directory_chain(path.parent)
    if parent_fd is not None:
        name = path.name
        try:
            st = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            st = None
        if st is not None:
            if stat.S_ISLNK(st.st_mode):
                os.close(parent_fd)
                raise RuntimeError(f"Refusing to follow symlink: {path}")
            if not stat.S_ISREG(st.st_mode):
                os.close(parent_fd)
                raise RuntimeError(f"Refusing to replace non-regular file: {path}")
        temp_name = f".{name}.{secrets.token_hex(8)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(temp_name, flags, mode, dir_fd=parent_fd)
        try:
            os.fchmod(fd, mode)
            with os.fdopen(fd, "w", encoding=encoding) as handle:
                fd = -1
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            temp_path = Path(path.parent) / temp_name
            try:
                os.replace(
                    temp_name,
                    name,
                    src_dir_fd=parent_fd,
                    dst_dir_fd=parent_fd,
                )
            except TypeError:
                os.replace(temp_path, path)
        except BaseException:
            if fd >= 0:
                os.close(fd)
            try:
                os.unlink(temp_name, dir_fd=parent_fd)
            except FileNotFoundError:
                pass
            raise
        finally:
            os.close(parent_fd)
        return path
    _reject_symlink_components(path)
    if path.is_symlink():
        raise RuntimeError(f"Refusing to follow symlink: {path}")
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    temporary_path = Path(temporary_name)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding=encoding) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
        os.chmod(path, mode)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        temporary_path.unlink(missing_ok=True)
        raise
    return path


def secure_write_json(path: Path, payload: Any, *, mode: int = 0o600) -> Path:
    """Atomically persist JSON with restrictive permissions."""
    return secure_write_text(
        path,
        json.dumps(payload, indent=2),
        mode=mode,
        encoding="utf-8",
    )
