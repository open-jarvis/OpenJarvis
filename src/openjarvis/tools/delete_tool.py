"""Delete emails, files, folders, notes and calendar events, with permission.

Nothing is deleted unless the user approves that exact deletion:
``prepare_approval`` looks every item up, builds a question the user can judge
("Invoice" from Anna, not a message ID) and binds the action to those items.
``execute`` on its own always refuses, so no code path can skip the question.

Emails and files go to the Trash, never a permanent delete.
"""

from __future__ import annotations

from dataclasses import dataclass
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools import file_edit
from openjarvis.tools._stubs import BaseTool, ToolSpec
from openjarvis.tools.file_edit import ChangeJournal, FileEditError
from openjarvis.tools.user_approval import ApprovalRequest

# Every item is named in the question, which may be read out loud.
MAX_ITEMS = 10
_MAX_LABEL = 80
_MAX_FOLDER_COUNT = 10_000
# Bigger files are not copied to the undo journal; the Trash keeps them.
_MAX_JOURNAL_BYTES = 50_000_000


class DeleteError(Exception):
    """A refused request, with a message meant for the model."""


@dataclass(slots=True)
class _Item:
    label: str
    delete: Callable[[], None]
    undoable: bool = False


def _clean(text: Any, limit: int = 0) -> str:
    """One printable line, so a subject can't fake or hide part of the question."""
    flat = " ".join(str(text or "").split())
    flat = "".join(c for c in flat if c.isprintable()).replace('"', "'")
    return flat[: limit - 1] + "…" if limit and len(flat) > limit else flat


def _short_path(path: Path) -> str:
    home = Path.home()
    shown = f"~/{path.relative_to(home)}" if path.is_relative_to(home) else path
    return _clean(shown)


@ToolRegistry.register("delete")
class DeleteTool(BaseTool):
    """Delete emails, files, notes or events after the user approves."""

    tool_id = "delete"
    is_local = True

    def __init__(
        self,
        roots: Optional[List[Path]] = None,
        vault: Optional[Path] = None,
        journal: Optional[ChangeJournal] = None,
    ) -> None:
        self._roots = roots
        self._vault = vault
        self._journal = journal

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description=(
                "Delete emails, files, folders, Obsidian notes or calendar "
                "events. Look the items up first, then call this directly: the "
                "user is asked for permission automatically. Emails and files go "
                "to the Trash."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": ["email", "file", "note", "calendar_event"],
                        "description": "What to delete; 'file' includes folders.",
                    },
                    "items": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Message IDs, file paths, note names or Event IDs "
                            f"(max {MAX_ITEMS})."
                        ),
                    },
                    "calendar_id": {
                        "type": "string",
                        "description": "Calendar of the events (default: primary).",
                    },
                },
                "required": ["kind", "items"],
            },
            category="productivity",
            requires_confirmation=True,
            requires_user_approval=True,
            timeout_seconds=120.0,
            required_capabilities=["file:write", "network:fetch"],
        )

    def execute(self, **params: Any) -> ToolResult:
        return ToolResult(
            tool_name=self.tool_id,
            content="Nothing was deleted: the user has to approve this first.",
            success=False,
        )

    def prepare_approval(self, **params: Any) -> ApprovalRequest:
        kind = str(params.get("kind", "") or "")
        raw = params.get("items")
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list):
            raise DeleteError("`items` must be a list.")
        names = list(dict.fromkeys(str(i).strip() for i in raw if str(i).strip()))
        if not names:
            raise DeleteError("`items` is empty. Look up what to delete first.")
        if len(names) > MAX_ITEMS:
            raise DeleteError(f"At most {MAX_ITEMS} items can be deleted at once.")

        if kind == "email":
            items, noun = self._emails(names), "email"
        elif kind == "file":
            items, noun = [self._file(n) for n in names], "item"
        elif kind == "note":
            items, noun = [self._note(n) for n in names], "note"
        elif kind == "calendar_event":
            calendar = str(params.get("calendar_id", "") or "").strip() or "primary"
            items, noun = self._events(names, calendar), "calendar event"
        else:
            raise DeleteError("`kind` must be email, file, note or calendar_event.")

        count = f"{len(items)} {noun}{'s' if len(items) != 1 else ''}"
        listed = "; ".join(item.label for item in items)
        question = (
            f"Delete {count} from Google Calendar: {listed}?"
            if kind == "calendar_event"
            else f"Move {count} to the Trash: {listed}?"
        )
        return ApprovalRequest(question, lambda: self._delete_all(items))

    def _delete_all(self, items: List[_Item]) -> ToolResult:
        lines, failed = [], 0
        for item in items:
            try:
                item.delete()
                undo = " (file_undo restores it)" if item.undoable else ""
                lines.append(f"Deleted {item.label}{undo}")
            except Exception as exc:  # noqa: BLE001 - report it, do the rest
                failed += 1
                lines.append(f"NOT deleted {item.label}: {exc}")
        return ToolResult(
            tool_name=self.tool_id, content="\n".join(lines), success=failed == 0
        )

    # -- files and notes -----------------------------------------------------

    def _file(self, name: str) -> _Item:
        roots = self._roots if self._roots is not None else file_edit.writable_roots()
        path = file_edit.resolve_user_path(name, roots)
        if any(root.is_relative_to(path) for root in roots):
            raise DeleteError(f"{path} is one of the main folders; I won't delete it.")
        if not path.exists():
            raise DeleteError(f"{path} does not exist.")
        label = f'"{_short_path(path)}"'
        if path.is_dir():
            count = 0
            for child in path.rglob("*"):
                count += not child.is_dir()
                if count >= _MAX_FOLDER_COUNT:
                    break
            more = " or more" if count >= _MAX_FOLDER_COUNT else ""
            label = f"the folder {label} with {count}{more} files inside"
        return self._path_item(path, label)

    def _note(self, name: str) -> _Item:
        from openjarvis.tools.obsidian_tools import find_note, vault_root

        vault = self._vault if self._vault is not None else vault_root()
        path = find_note(vault, name)
        return self._path_item(path, f'"{_clean(path.relative_to(vault))}"')

    def _path_item(self, path: Path, label: str) -> _Item:
        stat = path.stat()
        approved = (stat.st_dev, stat.st_ino)
        undoable = path.is_file() and stat.st_size <= _MAX_JOURNAL_BYTES

        def delete() -> None:
            now = path.stat()
            if (now.st_dev, now.st_ino) != approved:
                raise FileEditError("it was replaced after you were asked.")
            if undoable:
                if self._journal is None:
                    self._journal = ChangeJournal()
                self._journal.record("trash", path)
            file_edit.trash(path)

        return _Item(label, delete, undoable)

    # -- Google --------------------------------------------------------------

    def _google(self, fn: Callable[..., Any], credentials: str, *args: Any) -> Any:
        from openjarvis.connectors.google_auth import call_with_refresh
        from openjarvis.tools.google_live import _google_error

        try:
            return call_with_refresh(fn, credentials, *args)
        except Exception as exc:  # noqa: BLE001
            raise DeleteError(_google_error(self.tool_id, exc).content) from None

    def _emails(self, ids: List[str]) -> List[_Item]:
        from openjarvis.connectors.gmail import (
            GmailConnector,
            _gmail_api_get_message,
            _gmail_api_trash_message,
        )
        from openjarvis.tools.google_live import _headers

        connector = GmailConnector()
        if not connector.is_connected():
            raise DeleteError("Gmail is not connected. Run: jarvis connect gmail")
        credentials = connector._credentials_path

        def item(msg_id: str) -> _Item:
            msg: Dict[str, Any] = self._google(
                _gmail_api_get_message, credentials, msg_id
            )
            headers = _headers(msg)
            name, address = parseaddr(headers["From"])
            subject = _clean(headers["Subject"], _MAX_LABEL) or "(no subject)"
            sender = _clean(name or address, _MAX_LABEL) or "unknown sender"

            def trash() -> None:
                self._google(_gmail_api_trash_message, credentials, msg_id)
                from openjarvis.snapshot.service import request_refresh

                request_refresh("inbox")

            return _Item(f'"{subject}" from {sender}', trash)

        return [item(msg_id) for msg_id in ids]

    def _events(self, ids: List[str], calendar_id: str) -> List[_Item]:
        from openjarvis.connectors.gcalendar import (
            GCalendarConnector,
            _gcal_api_event_delete,
            _gcal_api_event_get,
        )
        from openjarvis.tools.google_live import _spoken_when

        connector = GCalendarConnector()
        if not connector.is_connected():
            raise DeleteError(
                "Google Calendar is not connected. Run: jarvis connect gcalendar"
            )
        credentials = connector._credentials_path

        def item(event_id: str) -> _Item:
            event: Dict[str, Any] = self._google(
                _gcal_api_event_get, credentials, calendar_id, event_id
            )
            if event.get("status") == "cancelled":
                raise DeleteError(f"Event {event_id} is already deleted.")
            title = _clean(event.get("summary"), _MAX_LABEL) or "(no title)"
            label = f'"{title}" on {_clean(_spoken_when(event))}'
            if event.get("recurrence"):
                label += " and every repeat of it"

            def delete() -> None:
                self._google(_gcal_api_event_delete, credentials, calendar_id, event_id)
                from openjarvis.snapshot.service import request_refresh

                request_refresh("calendar")

            return _Item(label, delete)

        return [item(event_id) for event_id in ids]


__all__ = ["DeleteTool", "DeleteError", "MAX_ITEMS"]
