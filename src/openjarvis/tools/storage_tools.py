"""Storage MCP tools — expose MemoryBackend operations as BaseTool instances.

These tools wrap the ``MemoryBackend`` ABC so that memory operations
(store, retrieve, search, index) are discoverable and callable via MCP.
"""

from __future__ import annotations

import os
from typing import Any

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec
from openjarvis.tools.storage._stubs import MemoryBackend


def _memory_requester_namespace(tool_name: str) -> tuple[str | None, ToolResult | None]:
    """Resolve and require the trusted requester namespace."""
    try:
        from openjarvis.tools.request_context import require_requester_id

        return require_requester_id(), None
    except Exception as exc:
        return None, ToolResult(
            tool_name=tool_name,
            content=str(exc),
            success=False,
        )


def _scheduled_memory_write_blocked(tool_name: str) -> ToolResult | None:
    """Fail closed if a scheduled task tries to mutate persistent memory."""
    try:
        from openjarvis.tools.request_context import is_scheduled_lane

        if is_scheduled_lane():
            return ToolResult(
                tool_name=tool_name,
                content=(
                    "Scheduled tasks cannot mutate persistent memory. "
                    "Use an interactive explicit memory command."
                ),
                success=False,
            )
    except Exception:
        return ToolResult(
            tool_name=tool_name,
            content="Could not verify execution lane; persistent memory write denied.",
            success=False,
        )
    return None


def _implicit_memory_write_blocked(
    tool_name: str,
    content: str = "",
) -> ToolResult | None:
    """Require a server-verified explicit-memory command for model writes."""
    try:
        from openjarvis.tools.request_context import (
            get_explicit_memory_action,
            get_explicit_memory_fact,
            is_explicit_memory_write,
        )

        action = get_explicit_memory_action()
        if not is_explicit_memory_write() or action not in {"store", "correct"}:
            return ToolResult(
                tool_name=tool_name,
                content=(
                    "Persistent memory writes require a server-verified "
                    "explicit memory command."
                ),
                success=False,
            )
        fact = get_explicit_memory_fact()
        if fact:
            normalized_fact = " ".join(fact.lower().split())
            normalized_content = " ".join(str(content or "").lower().split())
            if normalized_content != normalized_fact:
                return ToolResult(
                    tool_name=tool_name,
                    content=(
                        "Memory write content does not match the exact "
                        "server-verified explicit-memory fact."
                    ),
                    success=False,
                )
    except Exception:
        return ToolResult(
            tool_name=tool_name,
            content="Could not verify explicit-memory authorization; write denied.",
            success=False,
        )
    return None


@ToolRegistry.register("memory_store")
class MemoryStoreTool(BaseTool):
    """MCP-exposed tool: store content into memory backend."""

    tool_id = "memory_store"

    def __init__(self, backend: MemoryBackend | None = None) -> None:
        self._backend = backend

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="memory_store",
            description="Store content in the memory backend for later retrieval.",
            parameters={
                "type": "object",
                "properties": {
                    "content": {
                        "type": "string",
                        "description": "The text content to store.",
                    },
                    "source": {
                        "type": "string",
                        "description": "Optional source identifier for the content.",
                    },
                },
                "required": ["content"],
            },
            category="storage",
        )

    def execute(self, **params: Any) -> ToolResult:
        namespace, identity_error = _memory_requester_namespace("memory_store")
        if identity_error is not None:
            return identity_error
        lane_error = _scheduled_memory_write_blocked("memory_store")
        if lane_error is not None:
            return lane_error
        explicit_error = _implicit_memory_write_blocked(
            "memory_store",
            str(params.get("content", "")),
        )
        if explicit_error is not None:
            return explicit_error
        if self._backend is None:
            return ToolResult(
                tool_name="memory_store",
                content="No memory backend configured.",
                success=False,
            )
        content = params.get("content", "")
        if not content:
            return ToolResult(
                tool_name="memory_store",
                content="No content provided.",
                success=False,
            )
        try:
            doc_id = self._backend.store(
                content,
                source=params.get("source", ""),
                metadata={"_openjarvis_namespace": namespace},
            )
            return ToolResult(
                tool_name="memory_store",
                content=f"Stored as {doc_id}",
                success=True,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="memory_store",
                content=f"Store error: {exc}",
                success=False,
            )


@ToolRegistry.register("memory_retrieve")
class MemoryRetrieveTool(BaseTool):
    """MCP-exposed tool: retrieve from memory backend."""

    tool_id = "memory_retrieve"

    def __init__(self, backend: MemoryBackend | None = None) -> None:
        self._backend = backend

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="memory_retrieve",
            description="Retrieve relevant content from the memory backend.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The search query.",
                    },
                    "top_k": {
                        "type": "integer",
                        "description": "Number of results to return (default 5).",
                    },
                },
                "required": ["query"],
            },
            category="storage",
        )

    def execute(self, **params: Any) -> ToolResult:
        namespace, identity_error = _memory_requester_namespace("memory_retrieve")
        if identity_error is not None:
            return identity_error
        if self._backend is None:
            return ToolResult(
                tool_name="memory_retrieve",
                content="No memory backend configured.",
                success=False,
            )
        query = params.get("query", "")
        if not query:
            return ToolResult(
                tool_name="memory_retrieve",
                content="No query provided.",
                success=False,
            )
        try:
            top_k = int(params.get("top_k", 5))
            results = self._backend.retrieve(
                query,
                top_k=max(top_k * 10, top_k),
                namespace=namespace,
            )
            results = [
                result
                for result in results
                if str(
                    (getattr(result, "metadata", {}) or {}).get(
                        "_openjarvis_namespace",
                        "",
                    )
                    or ""
                ).strip()
                == namespace
            ]
            results = results[: max(1, top_k)]
            if not results:
                return ToolResult(
                    tool_name="memory_retrieve",
                    content="No results found.",
                    success=True,
                )
            formatted = "\n---\n".join(f"[{r.score:.2f}] {r.content}" for r in results)
            return ToolResult(
                tool_name="memory_retrieve",
                content=formatted,
                success=True,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="memory_retrieve",
                content=f"Retrieve error: {exc}",
                success=False,
            )


@ToolRegistry.register("memory_search")
class MemorySearchTool(BaseTool):
    """MCP-exposed tool: search memory with agent-friendly formatting."""

    tool_id = "memory_search"

    def __init__(self, backend: MemoryBackend | None = None) -> None:
        self._backend = backend

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="memory_search",
            description=(
                "Search memory for content relevant to a query."
                " Returns results with scores and sources."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The search query.",
                    },
                    "top_k": {
                        "type": "integer",
                        "description": "Number of results (default 5).",
                    },
                },
                "required": ["query"],
            },
            category="storage",
        )

    def execute(self, **params: Any) -> ToolResult:
        namespace, identity_error = _memory_requester_namespace("memory_search")
        if identity_error is not None:
            return identity_error
        if self._backend is None:
            return ToolResult(
                tool_name="memory_search",
                content="No memory backend configured.",
                success=False,
            )
        query = params.get("query", "")
        if not query:
            return ToolResult(
                tool_name="memory_search",
                content="No query provided.",
                success=False,
            )
        try:
            top_k = int(params.get("top_k", 5))
            results = self._backend.retrieve(
                query,
                top_k=max(top_k * 10, top_k),
                namespace=namespace,
            )
            results = [
                result
                for result in results
                if str(
                    (getattr(result, "metadata", {}) or {}).get(
                        "_openjarvis_namespace",
                        "",
                    )
                    or ""
                ).strip()
                == namespace
            ]
            results = results[: max(1, top_k)]
            if not results:
                return ToolResult(
                    tool_name="memory_search",
                    content="No results found.",
                    success=True,
                )
            lines = []
            for i, r in enumerate(results, 1):
                source = f" (source: {r.source})" if r.source else ""
                lines.append(f"{i}. [{r.score:.2f}]{source} {r.content}")
            return ToolResult(
                tool_name="memory_search",
                content="\n".join(lines),
                success=True,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="memory_search",
                content=f"Search error: {exc}",
                success=False,
            )


@ToolRegistry.register("memory_index")
class MemoryIndexTool(BaseTool):
    """MCP-exposed tool: index a file or directory into memory."""

    tool_id = "memory_index"

    def __init__(self, backend: MemoryBackend | None = None) -> None:
        self._backend = backend

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="memory_index",
            description="Index a file or directory into the memory backend.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Path to file or directory to index.",
                    },
                    "chunk_size": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "Chunk size in characters (default 512).",
                    },
                    "chunk_overlap": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "Overlap between chunks (default 64).",
                    },
                },
                "required": ["path"],
            },
            category="storage",
        )

    def execute(self, **params: Any) -> ToolResult:
        namespace, identity_error = _memory_requester_namespace("memory_index")
        if identity_error is not None:
            return identity_error
        lane_error = _scheduled_memory_write_blocked("memory_index")
        if lane_error is not None:
            return lane_error
        explicit_error = _implicit_memory_write_blocked("memory_index")
        if explicit_error is not None:
            return explicit_error
        if self._backend is None:
            return ToolResult(
                tool_name="memory_index",
                content="No memory backend configured.",
                success=False,
            )
        path = params.get("path", "")
        if not path:
            return ToolResult(
                tool_name="memory_index",
                content="No path provided.",
                success=False,
            )
        if not os.path.exists(path):
            return ToolResult(
                tool_name="memory_index",
                content=f"Path does not exist: {path}",
                success=False,
            )
        try:
            from pathlib import Path

            from openjarvis.security.file_policy import (
                get_workspace_roots,
                is_path_within_workspace,
                is_sensitive_file,
            )
            from openjarvis.tools.storage.chunking import ChunkConfig
            from openjarvis.tools.storage.ingest import ingest_path

            target = Path(path).expanduser().resolve()
            roots = get_workspace_roots()
            if not is_path_within_workspace(target, roots):
                return ToolResult(
                    tool_name="memory_index",
                    content=("Path is outside the allowed workspace directories."),
                    success=False,
                )
            if target.is_file() and is_sensitive_file(target):
                return ToolResult(
                    tool_name="memory_index",
                    content="Refusing to index a sensitive file.",
                    success=False,
                )

            chunk_size = params.get("chunk_size", 512)
            chunk_overlap = params.get("chunk_overlap", 64)
            chunk_cfg = ChunkConfig(
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
            )
            chunks = ingest_path(
                target,
                config=chunk_cfg,
                workspace_roots=roots,
            )
            stored = 0
            for chunk in chunks:
                self._backend.store(
                    chunk.content,
                    source=chunk.source,
                    metadata={"_openjarvis_namespace": namespace},
                )
                stored += 1
            return ToolResult(
                tool_name="memory_index",
                content=f"Indexed {stored} chunks from {path}",
                success=True,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="memory_index",
                content=f"Index error: {exc}",
                success=False,
            )


__all__ = [
    "MemoryIndexTool",
    "MemoryRetrieveTool",
    "MemorySearchTool",
    "MemoryStoreTool",
]
