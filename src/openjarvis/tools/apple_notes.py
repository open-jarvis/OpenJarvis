"""Executable tools for the local Apple Notes connector."""

from __future__ import annotations

import sqlite3
from typing import Any

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec


@ToolRegistry.register("notes_search")
class NotesSearchTool(BaseTool):
    """Search notes in the local Apple Notes database."""

    tool_id = "notes_search"

    @property
    def spec(self) -> ToolSpec:
        # Keep connector imports lazy to avoid connector -> tools -> connector cycles.
        from openjarvis.connectors.apple_notes import AppleNotesConnector

        return AppleNotesConnector().mcp_tools()[0]

    def execute(self, **params: Any) -> ToolResult:
        from openjarvis.connectors.apple_notes import AppleNotesConnector

        query = str(params.get("query", "")).strip()
        if not query:
            return ToolResult(
                tool_name=self.tool_id,
                content="A non-empty query is required.",
                success=False,
            )
        limit = max(1, min(int(params.get("max_results", 20)), 100))
        connector = AppleNotesConnector(db_path=str(params.get("db_path", "")))
        try:
            documents = list(connector.sync())
        except (sqlite3.Error, OSError) as exc:
            return ToolResult(
                tool_name=self.tool_id,
                content=f"Apple Notes search failed: {exc}",
                success=False,
            )
        if connector.sync_status().last_sync is None:
            return ToolResult(
                tool_name=self.tool_id,
                content="Apple Notes database is unavailable.",
                success=False,
            )

        needle = query.casefold()
        matches = []
        for doc in documents:
            if needle in (doc.title or "").casefold() or needle in (
                doc.content or ""
            ).casefold():
                snippet = (doc.content or "").strip().replace("\n", " ")[:200]
                note_id = doc.doc_id.removeprefix("apple_notes:")
                title = doc.title or "(Untitled)"
                line = f"[{note_id}] {title}"
                if snippet:
                    line += f": {snippet}"
                matches.append(line)
                if len(matches) >= limit:
                    break

        return ToolResult(
            tool_name=self.tool_id,
            content="\n".join(matches) or f"No Apple Notes matched '{query}'.",
            success=True,
            metadata={"count": len(matches)},
        )


@ToolRegistry.register("notes_get_note")
class NotesGetNoteTool(BaseTool):
    """Retrieve full text content of an Apple Note by unique ID."""

    tool_id = "notes_get_note"

    @property
    def spec(self) -> ToolSpec:
        from openjarvis.connectors.apple_notes import AppleNotesConnector

        return AppleNotesConnector().mcp_tools()[1]

    def execute(self, **params: Any) -> ToolResult:
        from openjarvis.connectors.apple_notes import AppleNotesConnector

        note_id = str(params.get("note_id", "")).strip()
        if not note_id:
            return ToolResult(
                tool_name=self.tool_id,
                content="A non-empty note_id is required.",
                success=False,
            )
        target_id = note_id.removeprefix("apple_notes:")
        connector = AppleNotesConnector(db_path=str(params.get("db_path", "")))
        try:
            documents = list(connector.sync())
        except (sqlite3.Error, OSError) as exc:
            return ToolResult(
                tool_name=self.tool_id,
                content=f"Apple Notes lookup failed: {exc}",
                success=False,
            )
        if connector.sync_status().last_sync is None:
            return ToolResult(
                tool_name=self.tool_id,
                content="Apple Notes database is unavailable.",
                success=False,
            )

        for doc in documents:
            if doc.doc_id == note_id or doc.doc_id == f"apple_notes:{target_id}":
                title = doc.title or "(Untitled)"
                body = doc.content or ""
                content = f"{title}\n\n{body}".strip()
                return ToolResult(
                    tool_name=self.tool_id,
                    content=content,
                    success=True,
                    metadata={"note_id": target_id},
                )
        return ToolResult(
            tool_name=self.tool_id,
            content=f"Note '{note_id}' not found.",
            success=False,
        )
