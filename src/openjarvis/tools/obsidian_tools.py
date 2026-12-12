"""Obsidian tools: find, read, write and open notes in the user's vault.

The vault is the one connected with ``jarvis connect obsidian``. Notes are
plain Markdown files, so they are read and written directly; Obsidian picks
changes up live. Creating a note or adding to one is not destructive and runs
without confirmation; replacing existing text asks first. Every write is
backed up in the shared change journal, so ``file_undo`` reverts it.
"""

from __future__ import annotations

import json
import re
import subprocess
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec
from openjarvis.tools.file_edit import (
    ChangeJournal,
    FileEditError,
    check_path,
    read_text,
    replace_exact,
    write_text_atomic,
)

_MAX_NOTE_CHARS = 8000
_MAX_MATCHES = 10
_NOTE_SUFFIXES = (".md", ".markdown")


def vault_root() -> Path:
    from openjarvis.connectors.obsidian import _load_saved_vault_path

    raw = _load_saved_vault_path()
    if not raw or not Path(raw).expanduser().is_dir():
        raise FileEditError(
            "No Obsidian vault is connected. Run: jarvis connect obsidian"
        )
    return Path(raw).expanduser().resolve()


def _notes(vault: Path) -> List[Path]:
    found = []
    for path in vault.rglob("*"):
        rel = path.relative_to(vault)
        if any(part.startswith(".") for part in rel.parts):
            continue
        if path.is_file() and path.suffix.lower() in _NOTE_SUFFIXES:
            found.append(path)
    return sorted(found)


def _with_suffix(name: str) -> str:
    return name if name.lower().endswith(_NOTE_SUFFIXES) else f"{name}.md"


def find_note(vault: Path, name: str) -> Path:
    """Resolve a note by relative path, file name or title (case-insensitive)."""
    name = str(name or "").strip().strip("[]")
    if not name:
        raise FileEditError("A note name is required.")
    direct = vault / _with_suffix(name)
    if direct.is_file():
        return check_path(direct, [vault], label=name)
    wanted = Path(_with_suffix(name)).stem.casefold()
    matches = [p for p in _notes(vault) if p.stem.casefold() == wanted]
    if not matches:
        raise FileEditError(
            f"No note named {name!r}. Use obsidian_find_notes to look for it."
        )
    if len(matches) > 1:
        options = ", ".join(str(p.relative_to(vault)) for p in matches)
        raise FileEditError(f"Several notes are named {name!r}: {options}")
    return matches[0]


def _daily_settings(vault: Path) -> tuple[str, str]:
    try:
        data = json.loads(
            (vault / ".obsidian" / "daily-notes.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        data = {}
    return str(data.get("folder", "") or ""), str(data.get("format", "") or "")


def daily_note_path(vault: Path, today: Optional[date] = None) -> Path:
    """Today's daily note, honouring the Daily notes plugin folder/format."""
    today = today or date.today()
    folder, fmt = _daily_settings(vault)
    name = today.isoformat()
    if fmt:
        # Support the common YYYY/MM/DD tokens; anything fancier (week numbers,
        # month names) falls back to Obsidian's default YYYY-MM-DD.
        converted = fmt.replace("YYYY", "%Y").replace("MM", "%m").replace("DD", "%d")
        leftover = re.sub(r"%[Ymd]", "", converted)
        if not re.search(r"[A-Za-z]", leftover):
            name = today.strftime(converted)
    return vault / folder / f"{name}.md"


def _result(tool: str, content: str, success: bool = True) -> ToolResult:
    return ToolResult(tool_name=tool, content=content, success=success)


class _ObsidianTool(BaseTool):
    is_local = True
    _confirm = False

    def __init__(self, vault: Optional[Path] = None, journal: Any = None) -> None:
        self._vault = vault
        self._journal = journal

    @property
    def vault(self) -> Path:
        if self._vault is None:
            self._vault = vault_root()
        return self._vault

    @property
    def journal(self) -> ChangeJournal:
        if self._journal is None:
            self._journal = ChangeJournal()
        return self._journal

    def _spec(self, description: str, properties: Dict[str, Any], required: List[str]):
        return ToolSpec(
            name=self.tool_id,
            description=description,
            parameters={
                "type": "object",
                "properties": properties,
                "required": required,
            },
            category="notes",
            requires_confirmation=self._confirm,
        )

    def execute(self, **params: Any) -> ToolResult:
        try:
            return _result(self.tool_id, self._run(params))
        except FileEditError as exc:
            return _result(self.tool_id, str(exc), success=False)
        except OSError as exc:
            return _result(self.tool_id, f"Vault error: {exc}", success=False)

    def _run(self, params: Dict[str, Any]) -> str:
        raise NotImplementedError

    def _rel(self, path: Path) -> str:
        return str(path.relative_to(self.vault))


_NOTE = {
    "type": "string",
    "description": "Note title or path inside the vault, e.g. 'Ideas/Trip'.",
}


@ToolRegistry.register("obsidian_find_notes")
class ObsidianFindNotesTool(_ObsidianTool):
    """Search note titles and text in the Obsidian vault (live)."""

    tool_id = "obsidian_find_notes"

    @property
    def spec(self) -> ToolSpec:
        return self._spec(
            "Search the user's Obsidian notes by title and text. Returns matching "
            "notes with a snippet. Empty query lists recent notes.",
            {"query": {"type": "string", "description": "Words to look for."}},
            [],
        )

    def _run(self, params: Dict[str, Any]) -> str:
        query = str(params.get("query", "") or "").strip()
        notes = _notes(self.vault)
        if not query:
            recent = sorted(notes, key=lambda p: p.stat().st_mtime, reverse=True)
            names = [self._rel(p) for p in recent[:_MAX_MATCHES]]
            return "Recent notes:\n" + ("\n".join(names) or "(vault is empty)")
        words = query.casefold().split()
        hits = []
        for path in notes:
            try:
                text = read_text(path)
            except FileEditError:
                continue
            haystack = f"{path.stem}\n{text}".casefold()
            if not all(word in haystack for word in words):
                continue
            line = next(
                (ln.strip() for ln in text.splitlines() if words[0] in ln.casefold()),
                "",
            )
            hits.append(f"{self._rel(path)}: {line[:160]}")
            if len(hits) >= _MAX_MATCHES:
                break
        return "\n".join(hits) or f"No notes match {query!r}."


@ToolRegistry.register("obsidian_read_note")
class ObsidianReadNoteTool(_ObsidianTool):
    """Read one note from the vault."""

    tool_id = "obsidian_read_note"

    @property
    def spec(self) -> ToolSpec:
        return self._spec(
            "Read an Obsidian note. Use 'daily' for today's daily note.",
            {"note": _NOTE},
            ["note"],
        )

    def _run(self, params: Dict[str, Any]) -> str:
        name = str(params.get("note", "") or "")
        path = (
            daily_note_path(self.vault)
            if name.strip().lower() in ("daily", "today")
            else find_note(self.vault, name)
        )
        text = read_text(path)
        if len(text) > _MAX_NOTE_CHARS:
            text = text[:_MAX_NOTE_CHARS] + "\n…[truncated]"
        return f"# {self._rel(path)}\n\n{text}"


@ToolRegistry.register("obsidian_write_note")
class ObsidianWriteNoteTool(_ObsidianTool):
    """Create a note or add to one (including today's daily note)."""

    tool_id = "obsidian_write_note"

    @property
    def spec(self) -> ToolSpec:
        return self._spec(
            "Write to the user's Obsidian vault. mode 'create' makes a new note "
            "(fails if it exists); 'append' adds text to the end of a note, "
            "creating it if needed. Use note 'daily' for today's daily note. "
            "Use Markdown. Undo with file_undo.",
            {
                "note": _NOTE,
                "text": {"type": "string", "description": "Markdown to write."},
                "mode": {
                    "type": "string",
                    "enum": ["create", "append"],
                    "description": "Default: append.",
                },
            },
            ["note", "text"],
        )

    def _target(self, name: str) -> Path:
        if name.strip().lower() in ("daily", "today"):
            return daily_note_path(self.vault)
        try:
            return find_note(self.vault, name)
        except FileEditError:
            cleaned = re.sub(r'[\\:*?"<>|]', "", name.strip().strip("[]"))
            if not cleaned:
                raise
            return check_path(self.vault / _with_suffix(cleaned), [self.vault])

    def _run(self, params: Dict[str, Any]) -> str:
        name = str(params.get("note", "") or "")
        text = str(params.get("text", "") or "").strip("\n")
        mode = str(params.get("mode", "") or "append")
        if not text:
            raise FileEditError("Nothing to write.")
        if mode not in ("create", "append"):
            raise FileEditError("mode must be create or append.")
        path = self._target(name)
        exists = path.exists()
        if mode == "create" and exists:
            raise FileEditError(
                f"{self._rel(path)} already exists; use mode 'append' or "
                "obsidian_replace_text."
            )
        current = read_text(path) if exists else ""
        separator = "\n" if current and not current.endswith("\n") else ""
        self.journal.record("modify", path)
        write_text_atomic(path, current + separator + text + "\n")
        verb = "Added to" if exists else "Created"
        return f"{verb} note {self._rel(path)}."


@ToolRegistry.register("obsidian_replace_text")
class ObsidianReplaceTextTool(_ObsidianTool):
    """Change existing text in a note (asks first)."""

    tool_id = "obsidian_replace_text"
    _confirm = True

    @property
    def spec(self) -> ToolSpec:
        return self._spec(
            "Edit an Obsidian note by replacing exact existing text (read the "
            "note first). Use new_text '' to delete it. Undo with file_undo.",
            {
                "note": _NOTE,
                "old_text": {"type": "string", "description": "Exact current text."},
                "new_text": {"type": "string", "description": "Replacement."},
                "replace_all": {"type": "boolean", "description": "Default false."},
            },
            ["note", "old_text", "new_text"],
        )

    def _run(self, params: Dict[str, Any]) -> str:
        name = str(params.get("note", "") or "")
        path = (
            daily_note_path(self.vault)
            if name.strip().lower() in ("daily", "today")
            else find_note(self.vault, name)
        )
        updated, count = replace_exact(
            read_text(path),
            str(params.get("old_text", "")),
            str(params.get("new_text", "")),
            bool(params.get("replace_all", False)),
        )
        self.journal.record("modify", path)
        write_text_atomic(path, updated)
        return f"Replaced {count} occurrence(s) in {self._rel(path)}."


@ToolRegistry.register("obsidian_open")
class ObsidianOpenTool(_ObsidianTool):
    """Open the Obsidian app, optionally at a note."""

    tool_id = "obsidian_open"

    @property
    def spec(self) -> ToolSpec:
        return self._spec(
            "Open Obsidian on the screen, showing a note (or 'daily'), or just "
            "the vault when no note is given.",
            {"note": {**_NOTE, "description": "Optional note to show."}},
            [],
        )

    def _run(self, params: Dict[str, Any]) -> str:
        name = str(params.get("note", "") or "").strip()
        url = f"obsidian://open?vault={quote(self.vault.name)}"
        shown = "the vault"
        if name:
            path = (
                daily_note_path(self.vault)
                if name.lower() in ("daily", "today")
                else find_note(self.vault, name)
            )
            if not path.exists():
                raise FileEditError(f"{self._rel(path)} does not exist yet.")
            rel = str(path.relative_to(self.vault).with_suffix(""))
            url += f"&file={quote(rel)}"
            shown = rel
        try:
            subprocess.Popen(
                ["xdg-open", url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            raise FileEditError(f"Could not open Obsidian: {exc}") from None
        return f"Opened {shown} in Obsidian."
