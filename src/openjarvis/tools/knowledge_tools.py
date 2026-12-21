"""MCP tools for knowledge graph operations."""

from __future__ import annotations

import json
from typing import Any, Optional

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec


def _knowledge_namespace() -> str:
    """Resolve a personal namespace or an owner-authorized household namespace."""
    from openjarvis.tools.request_context import (
        SHARED_HOUSEHOLD_REQUESTER_ID,
        get_owner_id,
        get_requester_id,
        get_shared_namespace,
        is_explicit_shared_namespace,
        is_shared_personal_principal,
        require_requester_id,
    )

    requester_id = get_requester_id()
    owner_id = get_owner_id()
    if requester_id and is_shared_personal_principal(requester_id):
        explicit_shared_namespace = get_shared_namespace()
        if is_explicit_shared_namespace(
            SHARED_HOUSEHOLD_REQUESTER_ID,
            requester_id=requester_id,
            owner_id=owner_id,
            allowed_shared_namespaces=(
                (explicit_shared_namespace,) if explicit_shared_namespace else None
            ),
        ):
            return SHARED_HOUSEHOLD_REQUESTER_ID
        raise RuntimeError(
            "Shared or synthetic principals cannot access personal knowledge graph data"
        )
    return require_requester_id()


def _knowledge_owner() -> str:
    """Resolve the trusted owner for graph operations."""
    from openjarvis.tools.request_context import get_owner_id, get_requester_id

    return get_owner_id() or get_requester_id() or "rest:local"


def _explicit_memory_write_blocked(
    tool_name: str,
    candidate: str = "",
) -> ToolResult | None:
    """Require a server-verified explicit-memory command for graph writes."""
    try:
        from openjarvis.tools.request_context import (
            get_explicit_memory_action,
            get_explicit_memory_fact,
            is_explicit_memory_write,
            is_scheduled_lane,
        )

        if is_scheduled_lane():
            return ToolResult(
                tool_name=tool_name,
                content="Scheduled tasks cannot mutate persistent knowledge.",
                success=False,
            )
        if not is_explicit_memory_write() or get_explicit_memory_action() not in {
            "store",
            "correct",
        }:
            return ToolResult(
                tool_name=tool_name,
                content=(
                    "Persistent knowledge writes require a server-verified "
                    "explicit memory command."
                ),
                success=False,
            )
    except Exception:
        return ToolResult(
            tool_name=tool_name,
            content="Could not verify explicit-memory authorization; write denied.",
            success=False,
        )
    fact = get_explicit_memory_fact()
    if fact:
        normalized_fact = " ".join(fact.lower().split())
        normalized_candidate = " ".join(str(candidate or "").lower().split())
        if normalized_candidate != normalized_fact:
            return ToolResult(
                tool_name=tool_name,
                content=(
                    "Knowledge write does not match the exact "
                    "server-verified explicit-memory fact."
                ),
                success=False,
            )
    return None


@ToolRegistry.register("kg_add_entity")
class KGAddEntityTool(BaseTool):
    """Add an entity to the knowledge graph."""

    tool_id = "kg_add_entity"

    def __init__(self, backend: Optional[Any] = None) -> None:
        self._backend = backend

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="kg_add_entity",
            description="Add an entity to the knowledge graph.",
            parameters={
                "type": "object",
                "properties": {
                    "entity_id": {
                        "type": "string",
                        "description": "Unique entity ID.",
                    },
                    "entity_type": {
                        "type": "string",
                        "description": (
                            "Entity type (e.g., 'concept', 'tool', 'user')."
                        ),
                    },
                    "name": {
                        "type": "string",
                        "description": "Entity name.",
                    },
                    "properties": {
                        "type": "object",
                        "description": ("Additional properties."),
                    },
                },
                "required": ["entity_id", "entity_type", "name"],
            },
            category="knowledge_graph",
            required_capabilities=["memory:write"],
        )

    def execute(self, **params: Any) -> ToolResult:
        explicit_error = _explicit_memory_write_blocked(
            "kg_add_entity",
            params.get("name", ""),
        )
        if explicit_error is not None:
            return explicit_error
        if not self._backend or not hasattr(
            self._backend,
            "add_entity",
        ):
            return ToolResult(
                tool_name="kg_add_entity",
                content="No knowledge graph backend available.",
                success=False,
            )
        from openjarvis.tools.storage.knowledge_graph import Entity

        try:
            namespace = _knowledge_namespace()
        except Exception as exc:
            return ToolResult(
                tool_name="kg_add_entity",
                content=str(exc),
                success=False,
            )

        entity = Entity(
            entity_id=params["entity_id"],
            entity_type=params["entity_type"],
            name=params["name"],
            properties=params.get("properties", {}),
            namespace=namespace,
            owner_id=_knowledge_owner(),
        )
        self._backend.add_entity(entity)
        name = params["name"]
        return ToolResult(
            tool_name="kg_add_entity",
            content=f"Entity '{name}' added.",
            success=True,
        )


@ToolRegistry.register("kg_add_relation")
class KGAddRelationTool(BaseTool):
    """Add a relation between two entities in the knowledge graph."""

    tool_id = "kg_add_relation"

    def __init__(self, backend: Optional[Any] = None) -> None:
        self._backend = backend

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="kg_add_relation",
            description="Add a relation between two entities in the knowledge graph.",
            parameters={
                "type": "object",
                "properties": {
                    "source_id": {
                        "type": "string",
                        "description": "Source entity ID.",
                    },
                    "target_id": {
                        "type": "string",
                        "description": "Target entity ID.",
                    },
                    "relation_type": {
                        "type": "string",
                        "description": ("Relation type (e.g., 'used', 'depends_on')."),
                    },
                    "weight": {
                        "type": "number",
                        "description": ("Relation weight (default 1.0)."),
                    },
                },
                "required": ["source_id", "target_id", "relation_type"],
            },
            category="knowledge_graph",
            required_capabilities=["memory:write"],
        )

    def execute(self, **params: Any) -> ToolResult:
        explicit_error = _explicit_memory_write_blocked(
            "kg_add_relation",
            " ".join(
                str(params.get(key, "") or "")
                for key in ("source_id", "relation_type", "target_id")
            ),
        )
        if explicit_error is not None:
            return explicit_error
        if not self._backend or not hasattr(
            self._backend,
            "add_relation",
        ):
            return ToolResult(
                tool_name="kg_add_relation",
                content="No knowledge graph backend available.",
                success=False,
            )
        from openjarvis.tools.storage.knowledge_graph import Relation

        try:
            namespace = _knowledge_namespace()
        except Exception as exc:
            return ToolResult(
                tool_name="kg_add_relation",
                content=str(exc),
                success=False,
            )

        relation = Relation(
            source_id=params["source_id"],
            target_id=params["target_id"],
            relation_type=params["relation_type"],
            weight=params.get("weight", 1.0),
            namespace=namespace,
            owner_id=_knowledge_owner(),
        )
        self._backend.add_relation(relation)
        rtype = params["relation_type"]
        return ToolResult(
            tool_name="kg_add_relation",
            content=f"Relation '{rtype}' added.",
            success=True,
        )


@ToolRegistry.register("kg_query")
class KGQueryTool(BaseTool):
    """Query the knowledge graph by entity/relation type patterns."""

    tool_id = "kg_query"

    def __init__(self, backend: Optional[Any] = None) -> None:
        self._backend = backend

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="kg_query",
            description="Query the knowledge graph by entity or relation type.",
            parameters={
                "type": "object",
                "properties": {
                    "entity_type": {
                        "type": "string",
                        "description": ("Filter by entity type."),
                    },
                    "relation_type": {
                        "type": "string",
                        "description": ("Filter by relation type."),
                    },
                    "limit": {
                        "type": "integer",
                        "description": ("Max results (default 50)."),
                    },
                },
            },
            category="knowledge_graph",
            required_capabilities=["memory:read"],
        )

    def execute(self, **params: Any) -> ToolResult:
        if not self._backend or not hasattr(
            self._backend,
            "query_pattern",
        ):
            return ToolResult(
                tool_name="kg_query",
                content="No knowledge graph backend available.",
                success=False,
            )
        try:
            namespace = _knowledge_namespace()
        except Exception as exc:
            return ToolResult(
                tool_name="kg_query",
                content=str(exc),
                success=False,
            )
        result = self._backend.query_pattern(
            entity_type=params.get("entity_type"),
            relation_type=params.get("relation_type"),
            limit=params.get("limit", 50),
            namespace=namespace,
            owner_id=_knowledge_owner(),
        )
        output = {
            "entities": [
                {"id": e.entity_id, "type": e.entity_type, "name": e.name}
                for e in result.entities
            ],
            "relations": [
                {
                    "source": r.source_id,
                    "target": r.target_id,
                    "type": r.relation_type,
                    "weight": r.weight,
                }
                for r in result.relations
            ],
        }
        return ToolResult(
            tool_name="kg_query",
            content=json.dumps(output, indent=2),
            success=True,
        )


@ToolRegistry.register("kg_neighbors")
class KGNeighborsTool(BaseTool):
    """Find neighboring entities in the knowledge graph."""

    tool_id = "kg_neighbors"

    def __init__(self, backend: Optional[Any] = None) -> None:
        self._backend = backend

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="kg_neighbors",
            description="Find entities connected to a given entity.",
            parameters={
                "type": "object",
                "properties": {
                    "entity_id": {
                        "type": "string",
                        "description": ("Entity ID to find neighbors for."),
                    },
                    "relation_type": {
                        "type": "string",
                        "description": ("Filter by relation type."),
                    },
                    "direction": {
                        "type": "string",
                        "description": (
                            "Direction: 'in', 'out', or 'both' (default 'both')."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "description": ("Max results (default 50)."),
                    },
                },
                "required": ["entity_id"],
            },
            category="knowledge_graph",
            required_capabilities=["memory:read"],
        )

    def execute(self, **params: Any) -> ToolResult:
        if not self._backend or not hasattr(
            self._backend,
            "neighbors",
        ):
            return ToolResult(
                tool_name="kg_neighbors",
                content="No knowledge graph backend available.",
                success=False,
            )
        try:
            namespace = _knowledge_namespace()
        except Exception as exc:
            return ToolResult(
                tool_name="kg_neighbors",
                content=str(exc),
                success=False,
            )
        neighbors = self._backend.neighbors(
            params["entity_id"],
            relation_type=params.get("relation_type"),
            direction=params.get("direction", "both"),
            limit=params.get("limit", 50),
            namespace=namespace,
            owner_id=_knowledge_owner(),
        )
        output = [
            {
                "id": e.entity_id,
                "type": e.entity_type,
                "name": e.name,
            }
            for e in neighbors
        ]
        return ToolResult(
            tool_name="kg_neighbors",
            content=json.dumps(output, indent=2),
            success=True,
        )


__all__ = ["KGAddEntityTool", "KGAddRelationTool", "KGNeighborsTool", "KGQueryTool"]
