"""File write tool — write content to files with path validation."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any, List, Optional

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._paths import resolve_allowed_dirs
from openjarvis.tools._stubs import BaseTool, ToolSpec

# Maximum file size to write (10 MB)
_MAX_SIZE_BYTES = 10_485_760
_MANAGED_MEMORY_FILE_NAMES = frozenset({"memory.md", "user.md", "soul.md"})


def _managed_memory_file_blocked(path: Path) -> bool:
    """Whether a persona/memory file write is unauthorized in this lane."""
    try:
        resolved = path.resolve(strict=False)
    except Exception:
        resolved = path
    if (
        resolved.name.lower() not in _MANAGED_MEMORY_FILE_NAMES
        and path.name.lower() not in _MANAGED_MEMORY_FILE_NAMES
    ):
        return False
    try:
        from openjarvis.tools.request_context import (
            get_explicit_memory_action,
            get_requester_id,
            is_explicit_memory_write,
            is_scheduled_lane,
            is_shared_personal_principal,
        )

        if is_scheduled_lane():
            return True
        if not is_explicit_memory_write() or get_explicit_memory_action() not in {
            "store",
            "correct",
        }:
            return True
        requester_id = str(get_requester_id() or "").strip()
        if requester_id and is_shared_personal_principal(requester_id):
            return True
        return bool(requester_id and ":user:" in requester_id)
    except Exception:
        return True


def _reject_symlink_components(path: Path) -> None:
    """Reject symlinks in every existing component of *path*.

    This is an initial fail-fast check; the actual write re-opens the
    directory chain with dirfds and O_NOFOLLOW so a later symlink swap cannot
    turn the check into a use of a different file.
    """
    absolute = Path(os.path.abspath(str(path)))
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
            raise RuntimeError(f"Refusing to follow symlink: {current}")
        if index < len(parts) - 1 and not stat.S_ISDIR(mode):
            raise RuntimeError(f"Path component is not a directory: {current}")


def _open_directory_chain(directory: Path, *, create: bool) -> int | None:
    """Open a directory chain relative to dirfds with O_NOFOLLOW.

    Returns ``None`` on platforms or Python builds that cannot support dirfd
    operations.  Callers retain the lstat/resolve fallback in that case.
    """
    if os.name == "nt":
        return None
    if not hasattr(os, "O_DIRECTORY") or not hasattr(os, "O_NOFOLLOW"):
        return None
    if not hasattr(os, "supports_dir_fd"):
        return None
    if os.mkdir not in os.supports_dir_fd or os.stat not in os.supports_dir_fd:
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
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                component = os.stat(part, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError as exc:
                raise RuntimeError(
                    f"Parent directory does not exist: {absolute}"
                ) from exc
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


def _write_regular_file_nofollow(
    path: Path,
    content: str,
    *,
    append: bool,
    create_dirs: bool,
) -> int:
    """Write or append through a stable directory fd and no-symlink file open."""
    parent_fd = _open_directory_chain(path.parent, create=create_dirs)
    if parent_fd is not None:
        flags = os.O_WRONLY | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        if append:
            flags |= os.O_APPEND
        else:
            flags |= os.O_TRUNC
        try:
            fd = os.open(path.name, flags, 0o666, dir_fd=parent_fd)
            try:
                actual = os.fstat(fd)
                if not stat.S_ISREG(actual.st_mode):
                    raise RuntimeError(f"Refusing to open non-regular file: {path}")
                open_mode = "a" if append else "w"
                with os.fdopen(
                    fd,
                    open_mode,
                    encoding="utf-8",
                    newline="",
                ) as handle:
                    fd = -1
                    handle.write(content)
                    handle.flush()
                    size = os.fstat(handle.fileno()).st_size
                return size
            except BaseException:
                if fd >= 0:
                    os.close(fd)
                raise
        finally:
            os.close(parent_fd)

    # Portable fallback: re-check the final component before ordinary open.
    if path.is_symlink():
        raise RuntimeError(f"Refusing to follow symlink: {path}")
    _reject_symlink_components(path)
    if create_dirs:
        path.parent.mkdir(parents=True, exist_ok=True)
        _reject_symlink_components(path)
    # On platforms without dirfd support, use os.open with O_NOFOLLOW where
    # available and verify the opened object is a regular file.
    flags = os.O_WRONLY | os.O_CREAT
    if append:
        flags |= os.O_APPEND
    else:
        flags |= os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    fd = os.open(str(path), flags, 0o666)
    try:
        actual = os.fstat(fd)
        if not stat.S_ISREG(actual.st_mode):
            raise RuntimeError(f"Refusing to open non-regular file: {path}")
        open_mode = "a" if append else "w"
        with os.fdopen(
            fd,
            open_mode,
            encoding="utf-8",
            newline="",
        ) as handle:
            fd = -1
            handle.write(content)
            handle.flush()
            size = os.fstat(handle.fileno()).st_size
        return size
    except BaseException:
        if fd >= 0:
            os.close(fd)
        raise


@ToolRegistry.register("file_write")
class FileWriteTool(BaseTool):
    """Write content to files with optional directory restrictions."""

    tool_id = "file_write"

    def __init__(
        self,
        allowed_dirs: Optional[List[str]] = None,
    ) -> None:
        self._allowed_dirs = [
            Path(d).expanduser().resolve() for d in resolve_allowed_dirs(allowed_dirs)
        ]

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="file_write",
            description=("Write content to a file. Supports write and append modes."),
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Path to the file to write.",
                    },
                    "content": {
                        "type": "string",
                        "description": "Content to write to the file.",
                    },
                    "mode": {
                        "type": "string",
                        "description": (
                            "Write mode: 'write' (overwrite/create)"
                            " or 'append' (append to existing)."
                            " Default: 'write'."
                        ),
                    },
                    "create_dirs": {
                        "type": "boolean",
                        "description": (
                            "Create parent directories if they"
                            " don't exist. Default: false."
                        ),
                    },
                },
                "required": ["path", "content"],
            },
            category="filesystem",
            required_capabilities=["file:write"],
        )

    def _is_path_allowed(self, path: Path) -> bool:
        """Check if path is within allowed directories."""
        if not self._allowed_dirs:
            return True
        resolved = path.resolve(strict=False)
        return any(
            resolved == d or resolved.is_relative_to(d) for d in self._allowed_dirs
        )

    def execute(self, **params: Any) -> ToolResult:
        file_path = params.get("path", "")
        if not file_path:
            return ToolResult(
                tool_name="file_write",
                content="No path provided.",
                success=False,
            )

        content = params.get("content")
        if content is None:
            return ToolResult(
                tool_name="file_write",
                content="No content provided.",
                success=False,
            )

        mode = params.get("mode", "write")
        if mode not in ("write", "append"):
            return ToolResult(
                tool_name="file_write",
                content=f"Invalid mode: {mode!r}. Use 'write' or 'append'.",
                success=False,
            )

        create_dirs = params.get("create_dirs", False)

        path = Path(file_path)
        if not path.is_absolute() and self._allowed_dirs:
            # A relative name means "inside the sandbox", not the process cwd.
            path = self._allowed_dirs[0] / path

        if _managed_memory_file_blocked(path):
            return ToolResult(
                tool_name="file_write",
                content=(
                    "Access denied: persona/memory files cannot be written "
                    "from scheduled or channel context."
                ),
                success=False,
            )

        # Block sensitive files (secrets, credentials, keys)
        from openjarvis.security.file_policy import is_sensitive_file

        if is_sensitive_file(path):
            return ToolResult(
                tool_name="file_write",
                content=f"Access denied: {file_path} is a sensitive file.",
                success=False,
            )

        if not self._is_path_allowed(path):
            return ToolResult(
                tool_name="file_write",
                content=f"Access denied: {file_path} is outside allowed directories.",
                success=False,
            )

        try:
            _reject_symlink_components(path)
        except RuntimeError as exc:
            return ToolResult(
                tool_name="file_write",
                content=f"Access denied: {exc}",
                success=False,
            )

        # Check content size before writing
        content_bytes = content.encode("utf-8")
        if len(content_bytes) > _MAX_SIZE_BYTES:
            return ToolResult(
                tool_name="file_write",
                content=(
                    f"Content too large: {len(content_bytes)} bytes"
                    f" (max {_MAX_SIZE_BYTES})."
                ),
                success=False,
            )

        if not create_dirs:
            if not path.parent.exists():
                return ToolResult(
                    tool_name="file_write",
                    content=(
                        f"Parent directory does not exist: {path.parent}."
                        " Set create_dirs=true to create it."
                    ),
                    success=False,
                )

        try:
            size = _write_regular_file_nofollow(
                path,
                content,
                append=(mode == "append"),
                create_dirs=create_dirs,
            )
        except PermissionError as exc:
            return ToolResult(
                tool_name="file_write",
                content=f"Permission denied: {exc}",
                success=False,
            )
        except (OSError, RuntimeError) as exc:
            return ToolResult(
                tool_name="file_write",
                content=f"Write error: {exc}",
                success=False,
            )

        return ToolResult(
            tool_name="file_write",
            content=f"Successfully wrote to {file_path}",
            success=True,
            metadata={"path": str(path.resolve()), "size_bytes": size},
        )


__all__ = ["FileWriteTool"]
