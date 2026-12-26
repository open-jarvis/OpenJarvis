"""Executable tools for the local Apple Contacts connector."""

from __future__ import annotations

import sqlite3
from typing import Any

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec


@ToolRegistry.register("contacts_search")
class ContactsSearchTool(BaseTool):
    """Search contacts in the local Apple Contacts database."""

    tool_id = "contacts_search"

    @property
    def spec(self) -> ToolSpec:
        # Keep connector imports lazy to avoid connector -> tools -> connector cycles.
        from openjarvis.connectors.apple_contacts import AppleContactsConnector

        return AppleContactsConnector().mcp_tools()[0]

    def execute(self, **params: Any) -> ToolResult:
        from openjarvis.connectors.apple_contacts import (
            _SEARCH_QUERY,
            AppleContactsConnector,
            _build_name,
        )

        query = str(params.get("query", "")).strip()
        if not query:
            return ToolResult(
                tool_name=self.tool_id,
                content="A non-empty query is required.",
                success=False,
            )
        limit = max(1, min(int(params.get("max_results", 20)), 100))
        connector = AppleContactsConnector(db_path=str(params.get("db_path", "")))
        db_paths = connector._all_db_paths()
        if not db_paths:
            return ToolResult(
                tool_name=self.tool_id,
                content="Apple Contacts database is unavailable.",
                success=False,
            )

        pattern = f"%{query}%"
        seen_ids: set[str] = set()
        entries: list[str] = []
        opened = False
        for path in db_paths:
            conn = connector._open_db(path)
            if conn is None:
                continue
            opened = True
            try:
                rows = conn.execute(
                    _SEARCH_QUERY,
                    (pattern, pattern, pattern, pattern, pattern, limit),
                ).fetchall()
                for row in rows:
                    pk = row[0]
                    first, middle, last = row[1] or "", row[2] or "", row[3] or ""
                    org, job_title, dept = row[4] or "", row[5] or "", row[6] or ""
                    nickname = row[7] or ""
                    unique_id = row[9] or str(pk)
                    if unique_id in seen_ids:
                        continue
                    seen_ids.add(unique_id)
                    meta = {
                        "name": _build_name(first, middle, last, org),
                        "organization": org,
                        "job_title": job_title,
                        "department": dept,
                        "nickname": nickname,
                        "unique_id": unique_id,
                    }
                    content = connector._build_content(conn, pk, meta)
                    entries.append(f"[{unique_id}]\n{content}")
                    if len(entries) >= limit:
                        break
            except sqlite3.Error as exc:
                return ToolResult(
                    tool_name=self.tool_id,
                    content=f"Apple Contacts search failed: {exc}",
                    success=False,
                )
            finally:
                conn.close()
            if len(entries) >= limit:
                break

        if not opened:
            return ToolResult(
                tool_name=self.tool_id,
                content="Apple Contacts database is unavailable.",
                success=False,
            )
        return ToolResult(
            tool_name=self.tool_id,
            content="\n\n".join(entries) or f"No Apple Contacts matched '{query}'.",
            success=True,
            metadata={"count": len(entries)},
        )


@ToolRegistry.register("contacts_get_contact")
class ContactsGetContactTool(BaseTool):
    """Retrieve full details for a single Apple Contact by unique ID."""

    tool_id = "contacts_get_contact"

    @property
    def spec(self) -> ToolSpec:
        from openjarvis.connectors.apple_contacts import AppleContactsConnector

        return AppleContactsConnector().mcp_tools()[1]

    def execute(self, **params: Any) -> ToolResult:
        from openjarvis.connectors.apple_contacts import AppleContactsConnector

        contact_id = str(params.get("contact_id", "")).strip()
        if not contact_id:
            return ToolResult(
                tool_name=self.tool_id,
                content="A non-empty contact_id is required.",
                success=False,
            )
        target_id = contact_id.removeprefix("apple_contacts:")
        connector = AppleContactsConnector(db_path=str(params.get("db_path", "")))
        if not connector.is_connected():
            return ToolResult(
                tool_name=self.tool_id,
                content="Apple Contacts database is unavailable.",
                success=False,
            )

        try:
            for doc in connector.sync():
                if (
                    doc.doc_id == contact_id
                    or doc.doc_id == f"apple_contacts:{target_id}"
                ):
                    return ToolResult(
                        tool_name=self.tool_id,
                        content=doc.content,
                        success=True,
                        metadata={"contact_id": target_id},
                    )
        except sqlite3.Error as exc:
            return ToolResult(
                tool_name=self.tool_id,
                content=f"Apple Contacts lookup failed: {exc}",
                success=False,
            )
        if connector.sync_status().last_sync is None:
            return ToolResult(
                tool_name=self.tool_id,
                content="Apple Contacts database is unavailable.",
                success=False,
            )
        return ToolResult(
            tool_name=self.tool_id,
            content=f"Contact '{contact_id}' not found.",
            success=False,
        )
