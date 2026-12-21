"""Apply-patch tool — apply unified diff patches to files."""

from __future__ import annotations

import os
import re
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._paths import resolve_allowed_dirs
from openjarvis.tools._stubs import BaseTool, ToolSpec
from openjarvis.tools.file_write import (
    _open_directory_chain,
    _reject_symlink_components,
)

# ---------------------------------------------------------------------------
# Hunk / patch parsing helpers
# ---------------------------------------------------------------------------

_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@dataclass
class _Hunk:
    """A single hunk from a unified diff."""

    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: List[str] = field(default_factory=list)


def _parse_patch(patch_text: str) -> tuple[Optional[str], List[_Hunk], bool]:
    """Parse a unified diff string into a target path, list of hunks, and creation flag.

    Returns
    -------
    (path, hunks, is_creation)
        *path* is extracted from the ``+++ b/...`` header if present, or
        ``None`` if no header is found.  *hunks* is a list of ``_Hunk``
        objects.  *is_creation* indicates an explicit ``/dev/null`` source.

    Raises
    ------
    ValueError
        If the patch text contains no valid hunks or is malformed.
    """
    lines = patch_text.splitlines(keepends=True)
    target_path: Optional[str] = None
    hunks: List[_Hunk] = []
    current_hunk: Optional[_Hunk] = None
    is_dev_null_source = False

    for raw_line in lines:
        line = raw_line.rstrip("\n\r")

        # Check source path from --- header
        if line.startswith("--- "):
            source_part = line[4:].strip().split("\t")[0].strip()
            if source_part.startswith(("a/", "b/")):
                source_part = source_part[2:]
            if source_part in ("/dev/null", "dev/null"):
                is_dev_null_source = True
            continue

        # Detect target path from +++ header
        if line.startswith("+++ "):
            path_part = line[4:].strip().split("\t")[0].strip()
            # Strip leading b/ or a/ prefix (git-style)
            if path_part.startswith(("b/", "a/")):
                path_part = path_part[2:]
            # Ignore /dev/null (file deletion)
            if path_part not in ("/dev/null", "dev/null"):
                target_path = path_part
            continue

        # Hunk header
        m = _HUNK_HEADER_RE.match(line)
        if m:
            current_hunk = _Hunk(
                old_start=int(m.group(1)),
                old_count=int(m.group(2)) if m.group(2) is not None else 1,
                new_start=int(m.group(3)),
                new_count=int(m.group(4)) if m.group(4) is not None else 1,
            )
            hunks.append(current_hunk)
            continue

        # Hunk body lines: context, additions, removals
        if current_hunk is not None:
            if line.startswith((" ", "+", "-")):
                current_hunk.lines.append(line)
            elif line == "\\ No newline at end of file":
                # Informational — skip
                continue
            # Blank line inside a hunk counts as context (space-prefixed)
            # but some diffs omit the leading space for empty context lines.
            elif line == "":
                current_hunk.lines.append(" ")

    if not hunks:
        raise ValueError("No hunks found in patch")

    return target_path, hunks, is_dev_null_source


def _apply_hunks(original: str, hunks: List[_Hunk], eol: Optional[str] = None) -> str:
    """Apply parsed hunks to the original file content.

    Raises
    ------
    ValueError
        If a context or removal line does not match the original file.
    """
    if eol is None:
        eol = "\r\n" if "\r\n" in original else "\n"

    orig_lines = original.splitlines(keepends=True)
    # Normalise: ensure every line ends with newline for matching purposes
    # (we'll reconstruct exactly later)

    # We work in 1-indexed line numbers to match diff convention.
    # offset tracks cumulative shift from insertions/removals.
    offset = 0

    for hunk_idx, hunk in enumerate(hunks):
        # Position in orig_lines (0-indexed).
        # Empty old ranges describe an insertion boundary after old_start
        # lines. Other ranges identify their first line using 1-based numbers.
        pos = (hunk.old_start if hunk.old_count == 0 else hunk.old_start - 1) + offset
        new_lines: List[str] = []
        check_pos = pos

        for diff_line in hunk.lines:
            tag = diff_line[0]
            content = diff_line[1:]

            if tag == " ":
                # Context line — must match original
                if check_pos >= len(orig_lines):
                    raise ValueError(
                        f"Hunk {hunk_idx + 1}: context line beyond end of file"
                        f" (line {check_pos + 1})"
                    )
                orig_content = orig_lines[check_pos].rstrip("\n\r")
                if orig_content != content:
                    raise ValueError(
                        f"Hunk {hunk_idx + 1}: context mismatch at"
                        f" line {check_pos + 1}:"
                        f" expected {content!r},"
                        f" got {orig_content!r}"
                    )
                new_lines.append(orig_lines[check_pos])
                check_pos += 1

            elif tag == "-":
                # Removal — verify the line matches before removing
                if check_pos >= len(orig_lines):
                    raise ValueError(
                        f"Hunk {hunk_idx + 1}: removal line beyond end of file"
                        f" (line {check_pos + 1})"
                    )
                orig_content = orig_lines[check_pos].rstrip("\n\r")
                if orig_content != content:
                    raise ValueError(
                        f"Hunk {hunk_idx + 1}: removal mismatch at"
                        f" line {check_pos + 1}:"
                        f" expected {content!r},"
                        f" got {orig_content!r}"
                    )
                check_pos += 1
                # Do NOT append — line is removed

            elif tag == "+":
                # Addition
                new_lines.append(content + eol)

        # Splice the new lines into orig_lines
        consumed = check_pos - pos
        orig_lines[pos : pos + consumed] = new_lines
        offset += len(new_lines) - consumed

    return "".join(orig_lines)


def _read_existing_nofollow(
    path: Path,
) -> tuple[str, os.stat_result | None, int | None, int | None]:
    """Read an existing regular file without following symlinks."""
    parent_fd = _open_directory_chain(path.parent, create=False)
    if parent_fd is not None:
        read_fd: int | None = None
        try:
            st = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
            if stat.S_ISLNK(st.st_mode):
                raise RuntimeError(f"Refusing to follow symlink: {path}")
            if not stat.S_ISREG(st.st_mode):
                raise RuntimeError(f"Not a regular file: {path}")

            flags = os.O_RDONLY
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            if hasattr(os, "O_CLOEXEC"):
                flags |= os.O_CLOEXEC
            read_fd = os.open(path.name, flags, dir_fd=parent_fd)
            actual = os.fstat(read_fd)
            if stat.S_ISLNK(actual.st_mode) or not stat.S_ISREG(actual.st_mode):
                raise RuntimeError(f"Refusing to open non-regular file: {path}")

            duplicate_fd = os.dup(read_fd)
            try:
                with os.fdopen(
                    duplicate_fd,
                    "r",
                    encoding="utf-8",
                    newline="",
                ) as handle:
                    original = handle.read()
            except BaseException:
                raise
            return original, actual, read_fd, parent_fd
        except BaseException:
            if read_fd is not None:
                os.close(read_fd)
            os.close(parent_fd)
            raise

    # Portable fallback; the lstat/resolve checks above still apply.
    if path.is_symlink():
        raise RuntimeError(f"Refusing to follow symlink: {path}")
    _reject_symlink_components(path)
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    read_fd = os.open(str(path), flags)
    st = os.fstat(read_fd)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        os.close(read_fd)
        raise RuntimeError(f"Refusing to open non-regular file: {path}")
    try:
        with os.fdopen(
            os.dup(read_fd),
            "r",
            encoding="utf-8",
            newline="",
        ) as handle:
            original = handle.read()
    except BaseException:
        os.close(read_fd)
        raise
    return original, st, read_fd, None


def _close_apply_resources(read_fd: int | None, parent_fd: int | None) -> None:
    if read_fd is not None:
        try:
            os.close(read_fd)
        except OSError:
            pass
    if parent_fd is not None:
        try:
            os.close(parent_fd)
        except OSError:
            pass


def _create_backup_nofollow(
    path: Path,
    parent_fd: int | None,
    read_fd: int | None,
    original_stat: os.stat_result | None,
) -> str:
    bak = Path(str(path) + ".bak")
    _reject_symlink_components(bak)
    if parent_fd is None and read_fd is not None and original_stat is not None:
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        backup_fd = os.open(str(bak), flags, stat.S_IMODE(original_stat.st_mode))
        try:
            if not stat.S_ISREG(os.fstat(backup_fd).st_mode):
                raise RuntimeError(f"Refusing to open non-regular backup: {bak}")
            os.fchmod(backup_fd, stat.S_IMODE(original_stat.st_mode))
            os.lseek(read_fd, 0, os.SEEK_SET)
            remaining = original_stat.st_size
            while remaining > 0:
                chunk = os.read(read_fd, min(1024 * 1024, remaining))
                if not chunk:
                    break
                view = memoryview(chunk)
                while view:
                    written = os.write(backup_fd, view)
                    view = view[written:]
                remaining -= len(chunk)
        except BaseException:
            os.close(backup_fd)
            raise
        os.close(backup_fd)
        return str(bak)
    if parent_fd is None or read_fd is None or original_stat is None:
        shutil.copy2(str(path), str(bak))
        return str(bak)

    bak_name = bak.name
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    backup_fd = os.open(
        bak_name,
        flags,
        stat.S_IMODE(original_stat.st_mode),
        dir_fd=parent_fd,
    )
    try:
        if not stat.S_ISREG(os.fstat(backup_fd).st_mode):
            raise RuntimeError(f"Refusing to open non-regular backup: {bak}")
        os.fchmod(backup_fd, stat.S_IMODE(original_stat.st_mode))
        os.lseek(read_fd, 0, os.SEEK_SET)
        remaining = original_stat.st_size
        while remaining > 0:
            chunk = os.read(read_fd, min(1024 * 1024, remaining))
            if not chunk:
                break
            view = memoryview(chunk)
            while view:
                written = os.write(backup_fd, view)
                view = view[written:]
            remaining -= len(chunk)
    except BaseException:
        os.close(backup_fd)
        raise
    os.close(backup_fd)
    return str(bak)


def _write_existing_nofollow(
    path: Path,
    parent_fd: int | None,
    original_stat: os.stat_result | None,
    patched: str,
) -> None:
    if parent_fd is None:
        _reject_symlink_components(path)
        flags = os.O_WRONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        fd = os.open(str(path), flags)
        try:
            actual = os.fstat(fd)
            if not stat.S_ISREG(actual.st_mode):
                raise RuntimeError(f"Refusing to open non-regular file: {path}")
            if original_stat is not None and (actual.st_dev, actual.st_ino) != (
                original_stat.st_dev,
                original_stat.st_ino,
            ):
                raise RuntimeError(
                    f"File changed while patch was being prepared: {path}"
                )
            if original_stat is not None and (
                actual.st_size,
                getattr(actual, "st_mtime_ns", 0),
                getattr(actual, "st_ctime_ns", 0),
            ) != (
                original_stat.st_size,
                getattr(original_stat, "st_mtime_ns", 0),
                getattr(original_stat, "st_ctime_ns", 0),
            ):
                raise RuntimeError(
                    f"File changed while patch was being prepared: {path}"
                )
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            with os.fdopen(
                fd,
                "w",
                encoding="utf-8",
                newline="",
            ) as handle:
                fd = -1
                handle.write(patched)
                handle.flush()
        except BaseException:
            if fd >= 0:
                os.close(fd)
            raise
        return

    flags = os.O_WRONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    fd = os.open(path.name, flags, dir_fd=parent_fd)
    try:
        actual = os.fstat(fd)
        if not stat.S_ISREG(actual.st_mode):
            raise RuntimeError(f"Refusing to open non-regular file: {path}")
        if (
            actual.st_size,
            getattr(actual, "st_mtime_ns", 0),
            getattr(actual, "st_ctime_ns", 0),
        ) != (
            original_stat.st_size,
            getattr(original_stat, "st_mtime_ns", 0),
            getattr(original_stat, "st_ctime_ns", 0),
        ):
            raise RuntimeError(f"File changed while patch was being prepared: {path}")
        if (actual.st_dev, actual.st_ino) != (
            original_stat.st_dev,
            original_stat.st_ino,
        ):
            raise RuntimeError(f"File changed while patch was being prepared: {path}")
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        with os.fdopen(
            fd,
            "w",
            encoding="utf-8",
            newline="",
        ) as handle:
            fd = -1
            handle.write(patched)
            handle.flush()
    except BaseException:
        if fd >= 0:
            os.close(fd)
        raise


def _write_new_nofollow(
    path: Path,
    parent_fd: int | None,
    patched: str,
) -> None:
    if parent_fd is None:
        _reject_symlink_components(path)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        fd = os.open(str(path), flags, 0o666)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise RuntimeError(f"Refusing to open non-regular file: {path}")
            with os.fdopen(
                fd,
                "w",
                encoding="utf-8",
                newline="",
            ) as handle:
                fd = -1
                handle.write(patched)
                handle.flush()
        except BaseException:
            if fd >= 0:
                os.close(fd)
            raise
        return

    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    fd = os.open(path.name, flags, 0o666, dir_fd=parent_fd)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RuntimeError(f"Refusing to open non-regular file: {path}")
        with os.fdopen(
            fd,
            "w",
            encoding="utf-8",
            newline="",
        ) as handle:
            fd = -1
            handle.write(patched)
            handle.flush()
    except BaseException:
        if fd >= 0:
            os.close(fd)
        raise


# ---------------------------------------------------------------------------
# ApplyPatchTool
# ---------------------------------------------------------------------------


@ToolRegistry.register("apply_patch")
class ApplyPatchTool(BaseTool):
    """Apply a unified diff patch to a file."""

    tool_id = "apply_patch"

    def __init__(self, allowed_dirs: Optional[List[str]] = None) -> None:
        self._allowed_dirs = [
            Path(d).expanduser().resolve() for d in resolve_allowed_dirs(allowed_dirs)
        ]

    def _is_path_allowed(self, path: Path) -> bool:
        if not self._allowed_dirs:
            return True
        resolved = path.resolve()
        return any(
            resolved == d or resolved.is_relative_to(d) for d in self._allowed_dirs
        )

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="apply_patch",
            description=(
                "Apply a unified diff patch to a file."
                " Supports standard unified diff format with"
                " context lines, additions, and removals."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "patch": {
                        "type": "string",
                        "description": ("The unified diff patch text to apply."),
                    },
                    "path": {
                        "type": "string",
                        "description": (
                            "Target file path. If omitted, auto-detected"
                            " from the patch +++ header."
                        ),
                    },
                    "backup": {
                        "type": "boolean",
                        "description": (
                            "Create a .bak backup before applying (default: true)."
                        ),
                    },
                },
                "required": ["patch"],
            },
            category="filesystem",
            required_capabilities=["file:write"],
        )

    def execute(self, **params: Any) -> ToolResult:
        patch_text = params.get("patch", "")
        if not patch_text:
            return ToolResult(
                tool_name="apply_patch",
                content="No patch provided.",
                success=False,
            )

        # Parse the patch
        try:
            header_path, hunks, is_creation = _parse_patch(patch_text)
        except ValueError as exc:
            return ToolResult(
                tool_name="apply_patch",
                content=f"Malformed patch: {exc}",
                success=False,
            )

        # Determine target path
        target = params.get("path") or header_path
        if not target:
            return ToolResult(
                tool_name="apply_patch",
                content=(
                    "No target path provided and could not"
                    " auto-detect from patch header."
                ),
                success=False,
            )

        path = Path(target)
        if not path.is_absolute() and self._allowed_dirs:
            path = self._allowed_dirs[0] / path

        # Block sensitive files
        from openjarvis.security.file_policy import is_sensitive_file

        if is_sensitive_file(path):
            return ToolResult(
                tool_name="apply_patch",
                content=f"Access denied: {target} is a sensitive file.",
                success=False,
            )

        try:
            _reject_symlink_components(path)
        except RuntimeError as exc:
            return ToolResult(
                tool_name="apply_patch",
                content=f"Access denied: {exc}",
                success=False,
            )

        path = path.resolve()
        try:
            from openjarvis.tools.file_write import _managed_memory_file_blocked

            if _managed_memory_file_blocked(path):
                return ToolResult(
                    tool_name="apply_patch",
                    content=(
                        "Access denied: persona/memory files cannot be changed "
                        "from scheduled or channel/shared context."
                    ),
                    success=False,
                )
        except Exception:
            return ToolResult(
                tool_name="apply_patch",
                content="Access denied: could not verify persona/memory file policy.",
                success=False,
            )
        if not self._is_path_allowed(path):
            return ToolResult(
                tool_name="apply_patch",
                content=f"Access denied: {target} is outside allowed directories.",
                success=False,
            )

        # Check file exists and keep stable dir/file descriptors for the use.
        file_existed = path.exists()
        read_fd: int | None = None
        parent_fd: int | None = None
        original_stat: os.stat_result | None = None
        try:
            if file_existed and is_creation:
                return ToolResult(
                    tool_name="apply_patch",
                    content=f"Cannot create file: {target} already exists.",
                    success=False,
                )
            if not file_existed:
                empty_source = hunks[0].old_start == 0 and hunks[0].old_count == 0
                if not is_creation and not empty_source:
                    return ToolResult(
                        tool_name="apply_patch",
                        content=f"File not found: {target}",
                        success=False,
                    )
                original = ""
            else:
                if not path.is_file():
                    return ToolResult(
                        tool_name="apply_patch",
                        content=f"Not a file: {target}",
                        success=False,
                    )

                # Read through dirfd/O_NOFOLLOW and retain the inode identity
                # until the write, which rejects replacement/race changes.
                try:
                    original, original_stat, read_fd, parent_fd = (
                        _read_existing_nofollow(path)
                    )
                except (OSError, UnicodeDecodeError, RuntimeError) as exc:
                    return ToolResult(
                        tool_name="apply_patch",
                        content=f"Cannot read file: {exc}",
                        success=False,
                    )

            # Detect newline convention
            if original:
                eol = "\r\n" if "\r\n" in original else "\n"
            else:
                eol = "\r\n" if "\r\n" in patch_text else "\n"
            if "\\ No newline at end of file" in patch_text:
                eol = ""

            # Apply hunks
            try:
                patched = _apply_hunks(original, hunks, eol=eol)
            except ValueError as exc:
                return ToolResult(
                    tool_name="apply_patch",
                    content=f"Patch failed: {exc}",
                    success=False,
                )

            # Backup (only if file existed previously)
            backup = params.get("backup", True)
            backup_path: Optional[str] = None
            if backup and file_existed:
                try:
                    backup_path = _create_backup_nofollow(
                        path,
                        parent_fd,
                        read_fd,
                        original_stat,
                    )
                except (OSError, RuntimeError) as exc:
                    return ToolResult(
                        tool_name="apply_patch",
                        content=f"Backup failed: {exc}",
                        success=False,
                    )

            # Ensure parent directories through dirfds where supported.
            try:
                if parent_fd is None:
                    parent_fd = _open_directory_chain(
                        path.parent,
                        create=True,
                    )
                if parent_fd is None:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    _reject_symlink_components(path)
            except (OSError, RuntimeError) as exc:
                return ToolResult(
                    tool_name="apply_patch",
                    content=f"Cannot create directories: {exc}",
                    success=False,
                )

            # Write through the retained existing-file fd or an exclusive
            # no-symlink create for new files.
            try:
                if file_existed:
                    _write_existing_nofollow(
                        path,
                        parent_fd,
                        original_stat,
                        patched,
                    )
                else:
                    if parent_fd is None:
                        parent_fd = _open_directory_chain(
                            path.parent,
                            create=True,
                        )
                    _write_new_nofollow(path, parent_fd, patched)
            except (OSError, RuntimeError) as exc:
                return ToolResult(
                    tool_name="apply_patch",
                    content=f"Write failed: {exc}",
                    success=False,
                )

            metadata: dict[str, Any] = {
                "path": str(path.resolve()),
                "hunks_applied": len(hunks),
            }
            if backup_path:
                metadata["backup_path"] = backup_path

            return ToolResult(
                tool_name="apply_patch",
                content=f"Patch applied successfully ({len(hunks)} hunk(s)).",
                success=True,
                metadata=metadata,
            )
        finally:
            _close_apply_resources(read_fd, parent_fd)


__all__ = ["ApplyPatchTool"]
