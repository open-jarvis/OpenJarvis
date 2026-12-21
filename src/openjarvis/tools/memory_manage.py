"""Manage persistent agent memory (MEMORY.md)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openjarvis.core.paths import get_config_dir
from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

#: Shown when a channel user's request tries to mutate a shared global file.
SHARED_FILE_WRITE_REFUSAL = (
    "Shared memory files are read-only for channel users. Personal memory is "
    "saved only when the user explicitly asks (e.g. 'remember that ...')."
)
EXPLICIT_MEMORY_WRITE_REFUSAL = (
    "Persistent memory writes require a server-verified explicit memory command."
)


def shared_file_write_blocked() -> bool:
    """Whether the current request is a channel user's (``<channel>:user:<id>``).

    ``MEMORY.md`` / ``USER.md`` are single global files injected into every
    requester's system prompt, so a model-initiated write on behalf of one
    channel user would silently become permanent memory for all of them.
    Requests outside a request context (CLI, tests) and non-channel principals
    (``rest:local``, managed agents) are unaffected.
    """
    from openjarvis.tools.request_context import (
        get_execution_lane,
        get_requester_id,
        is_request_context_active,
        is_shared_personal_principal,
    )

    if get_execution_lane() == "scheduled":
        return True
    requester_id = str(get_requester_id() or "").strip()
    if requester_id and is_shared_personal_principal(requester_id):
        return True
    return is_request_context_active() and ":user:" in requester_id


def private_persona_read_blocked() -> bool:
    """Whether a live request may read global MEMORY.md/USER.md persona data."""
    try:
        from openjarvis.tools.request_context import (
            get_execution_lane,
            get_requester_id,
            is_request_context_active,
            is_shared_personal_principal,
            is_synthetic_principal,
        )

        if not is_request_context_active():
            return False
        if get_execution_lane() == "scheduled":
            return True
        requester_id = str(get_requester_id() or "").strip()
        if not requester_id:
            return True
        if is_shared_personal_principal(requester_id) or is_synthetic_principal(
            requester_id
        ):
            return True
        return requester_id != "rest:local"
    except Exception:
        return True


def explicit_memory_write_blocked() -> bool:
    """Whether the current operation lacks a server-verified explicit marker."""
    try:
        from openjarvis.tools.request_context import is_explicit_memory_write

        return not is_explicit_memory_write()
    except Exception:
        return True


def explicit_memory_action_blocked(
    action: str,
    entry: str = "",
    new_entry: str = "",
) -> bool:
    """Whether the action is outside the server-verified memory command."""
    try:
        from openjarvis.tools.request_context import (
            get_explicit_memory_action,
            get_explicit_memory_fact,
        )

        authorized_action = get_explicit_memory_action()
        authorized_fact = get_explicit_memory_fact()
    except Exception:
        return True
    if action in {"add", "update"}:
        if authorized_action not in {"store", "correct"}:
            return True
        candidate = str(new_entry or entry or "").strip()
        if authorized_fact:
            normalized_fact = " ".join(authorized_fact.lower().split())
            normalized_candidate = " ".join(candidate.lower().split())
            if normalized_candidate != normalized_fact:
                return True
        return False
    if action == "remove":
        return authorized_action not in {"forget", "forget_bulk"}
    return True


@ToolRegistry.register("memory_manage")
class MemoryManageTool(BaseTool):
    """Manage persistent agent memory (MEMORY.md)."""

    def __init__(self, memory_path: Path | str | None = None) -> None:
        if memory_path is None:
            memory_path = get_config_dir() / "MEMORY.md"
        self._memory_path = Path(memory_path).expanduser()

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="memory_manage",
            description=(
                "Read, add, update, or remove entries in persistent agent memory."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["read", "add", "update", "remove"],
                        "description": "Action to perform on memory.",
                    },
                    "entry": {
                        "type": "string",
                        "description": (
                            "The memory entry content (for add/update/remove)."
                        ),
                    },
                    "new_entry": {
                        "type": "string",
                        "description": (
                            "Replacement content (for update action only)."
                        ),
                    },
                },
                "required": ["action"],
            },
            category="memory",
        )

    def execute(self, **params: Any) -> ToolResult:
        action = params.get("action", "read")
        entry = params.get("entry", "")
        new_entry = params.get("new_entry", "")
        if action == "read" and private_persona_read_blocked():
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=(
                    "Private/global memory profile access is not authorized "
                    "for this requester."
                ),
            )
        if action in ("add", "update", "remove") and shared_file_write_blocked():
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=SHARED_FILE_WRITE_REFUSAL,
            )
        if action in ("add", "update", "remove") and explicit_memory_action_blocked(
            action,
            entry=entry,
            new_entry=new_entry,
        ):
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=EXPLICIT_MEMORY_WRITE_REFUSAL,
            )
        if action == "read":
            return self._read()
        elif action == "add":
            return self._add(entry)
        elif action == "update":
            return self._update(entry, new_entry)
        elif action == "remove":
            return self._remove(entry)
        return ToolResult(
            tool_name=self.spec.name,
            success=False,
            content=f"Unknown action: {action}",
        )

    def _read(self) -> ToolResult:
        content = ""
        if self._memory_path.exists():
            content = self._memory_path.read_text(encoding="utf-8")
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=content or "(empty)",
        )

    def _add(self, entry: str) -> ToolResult:
        if not entry:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="Entry cannot be empty.",
            )
        self._memory_path.parent.mkdir(parents=True, exist_ok=True)
        existing = (
            self._memory_path.read_text(encoding="utf-8")
            if self._memory_path.exists()
            else ""
        )
        self._memory_path.write_text(
            existing.rstrip() + f"\n- {entry}\n", encoding="utf-8"
        )
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=f"Added: {entry}",
        )

    def _update(self, old: str, new: str) -> ToolResult:
        if not self._memory_path.exists():
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="Memory file does not exist.",
            )
        text = self._memory_path.read_text(encoding="utf-8")
        if old not in text:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Entry not found: {old}",
            )
        self._memory_path.write_text(text.replace(old, new, 1), encoding="utf-8")
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=f"Updated: {old} -> {new}",
        )

    def _remove(self, entry: str) -> ToolResult:
        if not self._memory_path.exists():
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="Memory file does not exist.",
            )
        text = self._memory_path.read_text(encoding="utf-8")
        lines = text.split("\n")
        new_lines = [ln for ln in lines if entry not in ln]
        if len(new_lines) == len(lines):
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Entry not found: {entry}",
            )
        self._memory_path.write_text("\n".join(new_lines), encoding="utf-8")
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=f"Removed: {entry}",
        )
