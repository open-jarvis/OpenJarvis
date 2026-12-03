"""Retrieval tool — search memory backends for relevant context."""

from __future__ import annotations

import dataclasses
from pathlib import PurePath
from typing import Any, List, Optional

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec
from openjarvis.tools.storage._stubs import MemoryBackend
from openjarvis.tools.storage.context import format_context

# Hard limits keep tool output small: every result is fed back to the model on
# each later turn, and a few unbounded searches can fill a local model's whole
# context window (and make each turn take minutes on a partly-CPU model).
MAX_TOP_K = 5
MAX_RESULT_CHARS = 900


def _clamp_top_k(value: Any, default: int) -> int:
    try:
        k = int(value)
    except (TypeError, ValueError):
        k = default
    return max(1, min(MAX_TOP_K, k))


def _compact(results: List[Any], top_k: int) -> List[Any]:
    """Drop near-duplicate chunks, shorten long ones, keep *top_k*."""
    seen: set[str] = set()
    kept: List[Any] = []
    for r in results:
        key = " ".join((r.content or "").split())[:300].lower()
        if key in seen:
            continue
        seen.add(key)
        content = r.content or ""
        if len(content) > MAX_RESULT_CHARS:
            content = content[:MAX_RESULT_CHARS].rstrip() + " [...]"
        # Keep the full source path: the model passes it to file_read to open
        # the whole document. With only the file name it guessed folders.
        kept.append(dataclasses.replace(r, content=content))
        if len(kept) >= top_k:
            break
    return kept


@ToolRegistry.register("retrieval")
class RetrievalTool(BaseTool):
    """Search the memory backend and return formatted context."""

    tool_id = "retrieval"

    def __init__(
        self,
        backend: Optional[MemoryBackend] = None,
        *,
        top_k: int = 3,
    ) -> None:
        self._backend = backend
        self._top_k = _clamp_top_k(top_k, 3)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="retrieval",
            description=(
                "Search the knowledge base (indexed documents and past"
                " conversations) for relevant information. Returns short"
                " excerpts with the full path of their source file. One"
                " well-phrased search is usually enough; to read a whole"
                " document, pass that exact path to file_read."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Search query to find relevant information.",
                    },
                    "top_k": {
                        "type": "integer",
                        "description": "Number of results (default 3, max 5).",
                    },
                },
                "required": ["query"],
            },
            category="memory",
        )

    def execute(self, **params: Any) -> ToolResult:
        if self._backend is None:
            return ToolResult(
                tool_name="retrieval",
                content="No memory backend configured.",
                success=False,
            )
        query = params.get("query", "")
        if not query:
            return ToolResult(
                tool_name="retrieval",
                content="No query provided.",
                success=False,
            )
        top_k = _clamp_top_k(params.get("top_k", self._top_k), self._top_k)
        try:
            results = self._backend.retrieve(query, top_k=top_k * 3)
        except Exception as exc:
            return ToolResult(
                tool_name="retrieval",
                content=f"Retrieval error: {exc}",
                success=False,
            )
        if not results:
            return ToolResult(
                tool_name="retrieval",
                content="No relevant results found.",
                success=True,
            )
        results = _compact(list(results), top_k)
        formatted = format_context(results)
        return ToolResult(
            tool_name="retrieval",
            content=formatted,
            success=True,
            metadata={"num_results": len(results)},
        )


__all__ = ["RetrievalTool"]
