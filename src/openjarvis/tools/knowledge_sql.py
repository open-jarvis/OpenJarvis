"""KnowledgeSQLTool — read-only SQL queries against the KnowledgeStore.

Allows agents to run SELECT queries for aggregation, counting, ranking,
and filtering operations that BM25 search cannot handle.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any, Optional

from openjarvis.connectors.store import KnowledgeStore
from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

_MAX_ROWS = 50
_MAX_PROGRESS_STEPS = 100

# Write keywords are matched on word boundaries (mirroring db_query.py) so that
# a read-only SELECT is not rejected just because a column/alias/literal happens
# to contain one as a substring (e.g. "deleted_at", "created_at").
_FORBIDDEN_RE = re.compile(
    r"\b(DROP|DELETE|INSERT|UPDATE|ALTER|CREATE|TRUNCATE|ATTACH)\b",
    re.IGNORECASE,
)

# String literals are stripped before the keyword scan so that data mentioning
# a write keyword (e.g. WHERE content LIKE '%delete%') is not rejected. A write
# "hidden" in a literal still cannot execute: the query must start with SELECT
# and sqlite3 refuses multi-statement strings.
_STRING_LITERAL_RE = re.compile(r"'[^']*'")

_SCHEMA_DESCRIPTION = (
    "Table: knowledge_chunks\n"
    "Columns: id, content, source, doc_type, doc_id, title, author, "
    "participants, timestamp, thread_id, url, metadata, chunk_index, "
    "created_at, deleted_at (NULL for active rows)"
)


@ToolRegistry.register("knowledge_sql")
class KnowledgeSQLTool(BaseTool):
    """Run read-only SQL against the knowledge store for aggregation queries."""

    tool_id = "knowledge_sql"
    is_local = False

    def __init__(self, store: Optional[KnowledgeStore] = None) -> None:
        self._store = store

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="knowledge_sql",
            description=(
                "Run a read-only SQL SELECT query against the knowledge_chunks table. "
                "Use for counting, ranking, aggregation, and filtering. "
                f"{_SCHEMA_DESCRIPTION}"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "SQL SELECT query. Only SELECT statements allowed. "
                            "Example: SELECT author, COUNT(*) as n "
                            "FROM knowledge_chunks "
                            "WHERE source='imessage' GROUP BY author "
                            "ORDER BY n DESC LIMIT 10"
                        ),
                    },
                },
                "required": ["query"],
            },
            category="knowledge",
        )

    def execute(self, **params: Any) -> ToolResult:
        try:
            from openjarvis.tools.request_context import require_requester_id

            namespace = require_requester_id()
        except Exception as exc:
            return ToolResult(
                tool_name="knowledge_sql",
                content=str(exc),
                success=False,
            )

        if self._store is None:
            # Built with no arguments (the server, ``jarvis ask`` and the SDK
            # instantiate registry tools that way): use the default store,
            # the one Data Sources and uploads write to.
            try:
                self._store = KnowledgeStore()
            except Exception:
                self._store = None
        if self._store is None:
            return ToolResult(
                tool_name="knowledge_sql",
                content="No knowledge store configured.",
                success=False,
            )

        query: str = params.get("query", "").strip()
        if not query:
            return ToolResult(
                tool_name="knowledge_sql",
                content="No query provided.",
                success=False,
            )

        normalized = query.lstrip().upper()
        if not normalized.startswith("SELECT"):
            return ToolResult(
                tool_name="knowledge_sql",
                content="Only SELECT queries are allowed (read-only).",
                success=False,
            )

        unquoted_query = _STRING_LITERAL_RE.sub("''", query)
        if "--" in unquoted_query or "/*" in unquoted_query or "*/" in unquoted_query:
            return ToolResult(
                tool_name="knowledge_sql",
                content="SQL comments are not allowed.",
                success=False,
            )

        forbidden = _FORBIDDEN_RE.search(unquoted_query)
        if forbidden:
            return ToolResult(
                tool_name="knowledge_sql",
                content=(
                    f"Query contains forbidden keyword: {forbidden.group(1).upper()}."
                    " Only SELECT queries allowed."
                ),
                success=False,
            )

        # Never execute a caller-authored SQL statement against the full
        # knowledge table.  Shadow knowledge_chunks with a CTE containing only
        # rows for the trusted requester namespace.
        qualified_schema = re.search(
            r"""(?ix)
            (
                ["`\[]?(?:main|temp)["`\]]?\s*\.
                |
                \.\s*["`\[]?(?:knowledge_chunks|knowledge_fts
                    |sqlite_master|sqlite_temp_master)["`\]]?
            )
            """,
            unquoted_query,
        )
        if qualified_schema:
            return ToolResult(
                tool_name="knowledge_sql",
                content="Qualified knowledge table access is not allowed.",
                success=False,
            )
        if re.search(
            r"\b(knowledge_fts|sqlite_master|sqlite_temp_master|pragma_table_\w+)\b",
            query,
            re.IGNORECASE,
        ):
            return ToolResult(
                tool_name="knowledge_sql",
                content="Only requester-scoped knowledge_chunks queries are allowed.",
                success=False,
            )
        scoped_query = (
            "WITH knowledge_chunks AS (\n"
            "    SELECT * FROM main.knowledge_chunks\n"
            "    WHERE json_extract(metadata, '$._openjarvis_namespace') = ?\n"
            "      AND deleted_at IS NULL\n"
            ")\n" + query
        )

        try:
            progress_steps = 0

            def _stop_expensive_query() -> int:
                nonlocal progress_steps
                progress_steps += 1
                return 1 if progress_steps > _MAX_PROGRESS_STEPS else 0

            self._store._conn.set_progress_handler(_stop_expensive_query, 1000)
            try:
                rows = self._store._conn.execute(
                    scoped_query,
                    (namespace,),
                ).fetchmany(_MAX_ROWS)
            finally:
                self._store._conn.set_progress_handler(None, 0)
        except sqlite3.Error as exc:
            return ToolResult(
                tool_name="knowledge_sql",
                content=f"SQL error: {exc}",
                success=False,
            )

        if not rows:
            return ToolResult(
                tool_name="knowledge_sql",
                content="Query returned no results.",
                success=True,
                metadata={"num_rows": 0},
            )

        columns = rows[0].keys()
        lines = [" | ".join(columns)]
        lines.append(" | ".join("---" for _ in columns))
        for row in rows:
            lines.append(" | ".join(str(row[c]) for c in columns))

        return ToolResult(
            tool_name="knowledge_sql",
            content="\n".join(lines),
            success=True,
            metadata={"num_rows": len(rows)},
        )


__all__ = ["KnowledgeSQLTool"]
