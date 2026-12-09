"""File-editing tools with folder limits, confirmation and undo.

Unlike ``file_write`` these only touch ``[files] writable_dirs`` (default
~/Documents and ~/Desktop), never hidden files or folders or anything the
sensitive-file policy covers, and every change first saves a backup to a
journal so ``file_undo`` can put it back. Changes ask for confirmation.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

MAX_TEXT_BYTES = 1_000_000
_MAX_LIST_ENTRIES = 200


class FileEditError(Exception):
    """A request the tool refuses, with a message meant for the model."""


def _files_config() -> Any:
    from openjarvis.core.config import load_config

    return load_config().files


def writable_roots(config: Any = None) -> List[Path]:
    cfg = config or _files_config()
    return [Path(os.path.expanduser(d)).resolve() for d in cfg.writable_dirs if d]


def check_path(path: Path, roots: List[Path], *, label: str = "") -> Path:
    """Resolve ``path`` and refuse anything outside ``roots``.

    Hidden components (``.git``, ``.obsidian``, ``.bashrc`` ...) and files
    the sensitive-file policy covers are refused too.
    """
    from openjarvis.security.file_policy import is_sensitive_file

    resolved = path.expanduser().resolve()
    root = next((r for r in roots if resolved == r or resolved.is_relative_to(r)), None)
    shown = label or str(path)
    if root is None:
        allowed = ", ".join(str(r) for r in roots) or "(none configured)"
        raise FileEditError(f"{shown} is outside the folders I may change: {allowed}")
    if any(part.startswith(".") for part in resolved.relative_to(root).parts):
        raise FileEditError(f"{shown} is a hidden file or inside a hidden folder.")
    if is_sensitive_file(resolved):
        raise FileEditError(f"{shown} looks like a secrets file; I won't touch it.")
    return resolved


def resolve_user_path(raw: str, roots: List[Path]) -> Path:
    raw = str(raw or "").strip()
    if not raw:
        raise FileEditError("A path is required.")
    path = Path(os.path.expanduser(raw))
    if not path.is_absolute():
        if not roots:
            raise FileEditError("No writable folders are configured.")
        path = roots[0] / path
    return check_path(path, roots, label=raw)


def read_text(path: Path) -> str:
    if not path.is_file():
        raise FileEditError(f"{path} does not exist or is not a file.")
    if path.stat().st_size > MAX_TEXT_BYTES:
        raise FileEditError(f"{path} is larger than {MAX_TEXT_BYTES} bytes.")
    data = path.read_bytes()
    if b"\x00" in data:
        raise FileEditError(f"{path} is not a text file.")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise FileEditError(f"{path} is not UTF-8 text.") from None


def write_text_atomic(path: Path, text: str) -> None:
    if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
        raise FileEditError(f"Content is larger than {MAX_TEXT_BYTES} bytes.")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(text, encoding="utf-8")
    if path.exists():
        shutil.copymode(path, tmp)
    os.replace(tmp, path)


def replace_exact(text: str, old: str, new: str, replace_all: bool) -> tuple[str, int]:
    if not old:
        raise FileEditError("old_text must not be empty.")
    count = text.count(old)
    if count == 0:
        raise FileEditError(
            "old_text was not found. Read the file first and copy the exact text, "
            "including spacing and line breaks."
        )
    if count > 1 and not replace_all:
        raise FileEditError(
            f"old_text appears {count} times. Include more surrounding text to "
            "pick one, or set replace_all to true."
        )
    return text.replace(old, new), count


def trash(path: Path) -> None:
    """Move to the desktop Trash (recoverable), never a hard delete."""
    try:
        subprocess.run(
            ["gio", "trash", str(path)], check=True, capture_output=True, timeout=20
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise FileEditError(f"Could not move {path} to the Trash: {exc}") from None


class ChangeJournal:
    """Backups of every change, newest last, so changes can be undone."""

    _lock = threading.Lock()

    def __init__(self, backup_dir: str = "", max_entries: int = 200) -> None:
        if not backup_dir:
            cfg = _files_config()
            backup_dir, max_entries = cfg.backup_dir, cfg.max_backups
        self.dir = Path(os.path.expanduser(backup_dir))
        self.max_entries = max_entries
        self.index = self.dir / "journal.json"

    def _load(self) -> List[Dict[str, Any]]:
        try:
            return json.loads(self.index.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def _save(self, entries: List[Dict[str, Any]]) -> None:
        for old in entries[: max(0, len(entries) - self.max_entries)]:
            if old.get("backup"):
                Path(old["backup"]).unlink(missing_ok=True)
        entries = entries[-self.max_entries :]
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        self.index.write_text(json.dumps(entries, indent=1), encoding="utf-8")

    def record(
        self, action: str, path: Path, *, destination: Optional[Path] = None
    ) -> None:
        """Call *before* changing ``path``."""
        with self._lock:
            entries = self._load()
            entry: Dict[str, Any] = {
                "id": uuid.uuid4().hex[:12],
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "action": action,
                "path": str(path),
                "backup": None,
                "undone": False,
            }
            if destination is not None:
                entry["destination"] = str(destination)
            if path.is_file() and action != "move":
                self.dir.mkdir(parents=True, exist_ok=True)
                os.chmod(self.dir, 0o700)
                backup = self.dir / f"{entry['id']}.bak"
                shutil.copy2(path, backup)
                entry["backup"] = str(backup)
            elif action != "move":
                entry["action"] = "create"
            entries.append(entry)
            self._save(entries)

    def undo(self, path: Optional[Path] = None) -> str:
        with self._lock:
            entries = self._load()
            for entry in reversed(entries):
                if entry["undone"]:
                    continue
                targets = {entry["path"], entry.get("destination")}
                if path is not None and str(path) not in targets:
                    continue
                message = self._revert(entry)
                entry["undone"] = True
                self._save(entries)
                return message
        where = f" for {path}" if path is not None else ""
        raise FileEditError(f"There is no change to undo{where}.")

    def _revert(self, entry: Dict[str, Any]) -> str:
        target = Path(entry["path"])
        action = entry["action"]
        if action == "create":
            if target.exists():
                trash(target)
            return f"Undid creating {target} (moved it to the Trash)."
        if action == "move":
            destination = Path(entry["destination"])
            if target.exists():
                raise FileEditError(f"Cannot move back: {target} exists again.")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(destination), str(target))
            return f"Moved {destination} back to {target}."
        backup = Path(entry["backup"] or "")
        if not backup.is_file():
            raise FileEditError("The backup for that change is gone.")
        if action == "trash" and target.exists():
            raise FileEditError(f"Cannot restore: a new {target} exists.")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(backup, target)
        return f"Restored {target} as it was before {entry['time']}."


def _result(tool: str, content: str, success: bool = True) -> ToolResult:
    return ToolResult(tool_name=tool, content=content, success=success)


class _FileTool(BaseTool):
    is_local = True
    _confirm = True

    def __init__(self, roots: Optional[List[Path]] = None, journal: Any = None):
        self._roots = roots
        self._journal = journal

    @property
    def roots(self) -> List[Path]:
        if self._roots is None:
            self._roots = writable_roots()
        return self._roots

    @property
    def journal(self) -> ChangeJournal:
        if self._journal is None:
            self._journal = ChangeJournal()
        return self._journal

    def _spec(self, description: str, properties: Dict[str, Any], required: List[str]):
        folders = ", ".join(str(r) for r in self.roots) or "none"
        return ToolSpec(
            name=self.tool_id,
            description=f"{description} Allowed folders: {folders}.",
            parameters={
                "type": "object",
                "properties": properties,
                "required": required,
            },
            category="filesystem",
            requires_confirmation=self._confirm,
            required_capabilities=["file:write"] if self._confirm else ["file:read"],
        )

    def execute(self, **params: Any) -> ToolResult:
        try:
            return _result(self.tool_id, self._run(params))
        except FileEditError as exc:
            return _result(self.tool_id, str(exc), success=False)
        except OSError as exc:
            return _result(self.tool_id, f"File error: {exc}", success=False)

    def _run(self, params: Dict[str, Any]) -> str:
        raise NotImplementedError


_PATH = {"type": "string", "description": "File path; relative = first folder."}


@ToolRegistry.register("files_list")
class FilesListTool(_FileTool):
    """List a folder inside the writable folders."""

    tool_id = "files_list"
    _confirm = False

    @property
    def spec(self) -> ToolSpec:
        return self._spec(
            "List the files and folders in a directory.",
            {"path": {"type": "string", "description": "Folder; default first."}},
            [],
        )

    def _run(self, params: Dict[str, Any]) -> str:
        raw = str(params.get("path", "") or "")
        folder = resolve_user_path(raw, self.roots) if raw else self.roots[0]
        if not folder.is_dir():
            raise FileEditError(f"{folder} is not a folder.")
        lines = []
        for child in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
            if child.name.startswith("."):
                continue
            if len(lines) >= _MAX_LIST_ENTRIES:
                lines.append("…more entries not shown")
                break
            kind = "dir " if child.is_dir() else f"{child.stat().st_size:>8}B"
            lines.append(f"{kind}  {child.name}")
        return f"{folder}:\n" + ("\n".join(lines) or "(empty)")


@ToolRegistry.register("file_save")
class FileSaveTool(_FileTool):
    """Create, overwrite or append to a text file (backed up first)."""

    tool_id = "file_save"

    @property
    def spec(self) -> ToolSpec:
        return self._spec(
            "Write a text file. mode 'create' makes a new file (fails if it "
            "exists), 'append' adds to the end, 'overwrite' replaces the whole "
            "file. Prefer file_replace_text for small edits. Undo with file_undo.",
            {
                "path": _PATH,
                "content": {"type": "string", "description": "Text to write."},
                "mode": {
                    "type": "string",
                    "enum": ["create", "append", "overwrite"],
                    "description": "Default: create.",
                },
            },
            ["path", "content"],
        )

    def _run(self, params: Dict[str, Any]) -> str:
        path = resolve_user_path(params.get("path", ""), self.roots)
        content = str(params.get("content", ""))
        mode = str(params.get("mode", "") or "create")
        if mode not in ("create", "append", "overwrite"):
            raise FileEditError("mode must be create, append or overwrite.")
        if path.is_dir():
            raise FileEditError(f"{path} is a folder.")
        exists = path.exists()
        if mode == "create" and exists:
            raise FileEditError(
                f"{path} already exists. Use mode 'append' or 'overwrite', or "
                "file_replace_text."
            )
        if mode == "append" and exists:
            current = read_text(path)
            separator = "" if not current or current.endswith("\n") else "\n"
            new_text = current + separator + content
        else:
            if exists:
                read_text(path)  # refuse to overwrite binary files
            new_text = content
        self.journal.record("modify", path)
        write_text_atomic(path, new_text)
        if not exists:
            return f"Created {path}."
        return f"{'Appended to' if mode == 'append' else 'Overwrote'} {path}."


@ToolRegistry.register("file_replace_text")
class FileReplaceTextTool(_FileTool):
    """Replace exact text in a text file (backed up first)."""

    tool_id = "file_replace_text"

    @property
    def spec(self) -> ToolSpec:
        return self._spec(
            "Edit a text file by replacing exact text. Read the file first; "
            "old_text must match exactly and be unique unless replace_all is "
            "true. Undo with file_undo.",
            {
                "path": _PATH,
                "old_text": {"type": "string", "description": "Exact current text."},
                "new_text": {"type": "string", "description": "Replacement text."},
                "replace_all": {"type": "boolean", "description": "Default false."},
            },
            ["path", "old_text", "new_text"],
        )

    def _run(self, params: Dict[str, Any]) -> str:
        path = resolve_user_path(params.get("path", ""), self.roots)
        text = read_text(path)
        updated, count = replace_exact(
            text,
            str(params.get("old_text", "")),
            str(params.get("new_text", "")),
            bool(params.get("replace_all", False)),
        )
        self.journal.record("modify", path)
        write_text_atomic(path, updated)
        return f"Replaced {count} occurrence(s) in {path}."


@ToolRegistry.register("file_move")
class FileMoveTool(_FileTool):
    """Move or rename a file or folder within the writable folders."""

    tool_id = "file_move"

    @property
    def spec(self) -> ToolSpec:
        return self._spec(
            "Move or rename a file or folder. Never overwrites. Undo with file_undo.",
            {
                "path": _PATH,
                "destination": {
                    "type": "string",
                    "description": "New path (or an existing folder to move into).",
                },
            },
            ["path", "destination"],
        )

    def _run(self, params: Dict[str, Any]) -> str:
        source = resolve_user_path(params.get("path", ""), self.roots)
        if not source.exists():
            raise FileEditError(f"{source} does not exist.")
        if source in self.roots:
            raise FileEditError("I won't move a top-level allowed folder.")
        destination = resolve_user_path(params.get("destination", ""), self.roots)
        if destination.is_dir():
            destination = check_path(destination / source.name, self.roots)
        if destination.exists():
            raise FileEditError(f"{destination} already exists.")
        self.journal.record("move", source, destination=destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(destination))
        return f"Moved {source} to {destination}."


@ToolRegistry.register("file_trash")
class FileTrashTool(_FileTool):
    """Move a file to the Trash (recoverable)."""

    tool_id = "file_trash"

    @property
    def spec(self) -> ToolSpec:
        return self._spec(
            "Delete a file by moving it to the Trash (recoverable; folders are "
            "not allowed). Undo with file_undo.",
            {"path": _PATH},
            ["path"],
        )

    def _run(self, params: Dict[str, Any]) -> str:
        path = resolve_user_path(params.get("path", ""), self.roots)
        if not path.is_file():
            raise FileEditError(f"{path} is not a file (folders can't be trashed).")
        self.journal.record("trash", path)
        trash(path)
        return f"Moved {path} to the Trash."


@ToolRegistry.register("file_undo")
class FileUndoTool(_FileTool):
    """Revert the most recent change made by the file or note tools."""

    tool_id = "file_undo"

    @property
    def spec(self) -> ToolSpec:
        return self._spec(
            "Undo the most recent file or note change made by Jarvis (optionally "
            "only for one path). Call again to undo older changes.",
            {"path": {"type": "string", "description": "Optional file path."}},
            [],
        )

    def _run(self, params: Dict[str, Any]) -> str:
        raw = str(params.get("path", "") or "").strip()
        path = None
        if raw:
            path = Path(os.path.expanduser(raw))
            if not path.is_absolute() and self.roots:
                path = self.roots[0] / path
            path = path.resolve()
        return self.journal.undo(path)
