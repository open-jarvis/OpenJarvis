"""Knowledge graph storage backend — entity-relation store with pattern queries."""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from openjarvis.core.config import DEFAULT_CONFIG_DIR
from openjarvis.core.registry import MemoryRegistry


@dataclass(slots=True)
class Entity:
    """A node in the knowledge graph."""

    entity_id: str
    entity_type: str  # "agent", "tool", "model", "user", "concept", etc.
    name: str
    properties: Dict[str, Any] = field(default_factory=dict)
    created_at: float = 0.0
    namespace: str = ""
    owner_id: str = ""


@dataclass(slots=True)
class Relation:
    """An edge between two entities."""

    source_id: str
    target_id: str
    relation_type: str  # "used", "produced", "depends_on", "similar_to", etc.
    weight: float = 1.0
    properties: Dict[str, Any] = field(default_factory=dict)
    created_at: float = 0.0
    namespace: str = ""
    owner_id: str = ""


@dataclass(slots=True)
class GraphQueryResult:
    """Result from a graph pattern query."""

    entities: List[Entity] = field(default_factory=list)
    relations: List[Relation] = field(default_factory=list)


@MemoryRegistry.register("knowledge_graph")
class KnowledgeGraphMemory:
    """SQLite-backed knowledge graph implementing MemoryBackend ABC.

    Provides standard store/retrieve/delete/clear operations plus
    graph-specific operations: add_entity(), add_relation(),
    query_pattern(), neighbors().
    """

    def __init__(
        self,
        db_path: Union[str, Path] = DEFAULT_CONFIG_DIR / "knowledge_graph.db",
        **kwargs: Any,
    ) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._create_tables()

    def _create_tables(self) -> None:
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS entities (
                entity_id   TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                name        TEXT NOT NULL,
                properties  TEXT DEFAULT '{}',
                created_at  REAL,
                namespace   TEXT NOT NULL DEFAULT '',
                owner_id    TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (namespace, owner_id, entity_id)
            );
            CREATE TABLE IF NOT EXISTS relations (
                id            INTEGER PRIMARY KEY,
                source_id     TEXT NOT NULL,
                target_id     TEXT NOT NULL,
                relation_type TEXT NOT NULL,
                weight        REAL DEFAULT 1.0,
                properties    TEXT DEFAULT '{}',
                created_at    REAL,
                namespace     TEXT NOT NULL DEFAULT '',
                owner_id      TEXT NOT NULL DEFAULT '',
                FOREIGN KEY (namespace, owner_id, source_id)
                    REFERENCES entities(namespace, owner_id, entity_id),
                FOREIGN KEY (namespace, owner_id, target_id)
                    REFERENCES entities(namespace, owner_id, entity_id)
            );
            CREATE INDEX IF NOT EXISTS idx_relations_source ON relations(source_id);
            CREATE INDEX IF NOT EXISTS idx_relations_target ON relations(target_id);
            CREATE INDEX IF NOT EXISTS idx_relations_type ON relations(relation_type);
            CREATE INDEX IF NOT EXISTS idx_entities_type ON entities(entity_type);
        """)
        entity_columns = {
            row[1]
            for row in self._conn.execute("PRAGMA table_info(entities)").fetchall()
        }
        if "namespace" not in entity_columns:
            self._conn.execute(
                "ALTER TABLE entities ADD COLUMN namespace TEXT NOT NULL DEFAULT ''"
            )
        if "owner_id" not in entity_columns:
            self._conn.execute(
                "ALTER TABLE entities ADD COLUMN owner_id TEXT NOT NULL DEFAULT ''"
            )
        relation_columns = {
            row[1]
            for row in self._conn.execute("PRAGMA table_info(relations)").fetchall()
        }
        if "namespace" not in relation_columns:
            self._conn.execute(
                "ALTER TABLE relations ADD COLUMN namespace TEXT NOT NULL DEFAULT ''"
            )
        if "owner_id" not in relation_columns:
            self._conn.execute(
                "ALTER TABLE relations ADD COLUMN owner_id TEXT NOT NULL DEFAULT ''"
            )
        entity_pk_columns = [
            row[1]
            for row in self._conn.execute("PRAGMA table_info(entities)").fetchall()
            if int(row[5] or 0) > 0
        ]
        if entity_pk_columns != ["namespace", "owner_id", "entity_id"]:
            self._conn.execute("ALTER TABLE entities RENAME TO entities_legacy")
            self._conn.execute("""
                CREATE TABLE entities (
                    entity_id   TEXT NOT NULL,
                    entity_type TEXT NOT NULL,
                    name        TEXT NOT NULL,
                    properties  TEXT DEFAULT '{}',
                    created_at  REAL,
                    namespace   TEXT NOT NULL DEFAULT '',
                    owner_id    TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (namespace, owner_id, entity_id)
                )
            """)
            legacy_rows = self._conn.execute(
                "SELECT entity_id, entity_type, name, properties, created_at, "
                "namespace, owner_id "
                "FROM entities_legacy"
            ).fetchall()
            for legacy in legacy_rows:
                namespace = str(legacy[5] or "").strip()
                owner_id = str(legacy[6] or "").strip()
                properties = {}
                try:
                    properties = json.loads(legacy[3]) if legacy[3] else {}
                    namespace = (
                        str(properties.get("_openjarvis_namespace", "") or "").strip()
                        or namespace
                    )
                    owner_id = (
                        str(properties.get("_openjarvis_owner_id", "") or "").strip()
                        or owner_id
                    )
                except Exception:
                    properties = {}
                namespace = namespace or "rest:local"
                owner_id = owner_id or namespace
                properties["_openjarvis_namespace"] = namespace
                properties["_openjarvis_owner_id"] = owner_id
                self._conn.execute(
                    "INSERT OR REPLACE INTO entities "
                    "(entity_id, entity_type, name, properties, created_at, "
                    "namespace, owner_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        legacy[0],
                        legacy[1],
                        legacy[2],
                        json.dumps(properties),
                        legacy[4] or 0.0,
                        namespace,
                        owner_id,
                    ),
                )
            self._conn.execute("DROP TABLE entities_legacy")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_entities_namespace ON entities(namespace)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_relations_namespace ON relations(namespace)"
        )
        for table in ("entities", "relations"):
            rows = self._conn.execute(
                f"SELECT rowid, properties, namespace, owner_id "
                f"FROM {table} "
                f"WHERE namespace IS NULL OR namespace = '' "
                f"OR owner_id IS NULL OR owner_id = ''"
            ).fetchall()
            for row in rows:
                namespace = ""
                owner_id = ""
                try:
                    props = json.loads(row[1]) if row[1] else {}
                    namespace = str(
                        props.get("_openjarvis_namespace", "") or ""
                    ).strip()
                    owner_id = str(props.get("_openjarvis_owner_id", "") or "").strip()
                except Exception:
                    namespace = ""
                    owner_id = ""
                namespace = namespace or "rest:local"
                owner_id = owner_id or str(row[3] or "").strip() or namespace
                props = {}
                try:
                    props = json.loads(row[1]) if row[1] else {}
                except Exception:
                    props = {}
                props["_openjarvis_namespace"] = namespace
                props["_openjarvis_owner_id"] = owner_id
                self._conn.execute(
                    f"UPDATE {table} "
                    f"SET namespace = ?, owner_id = ?, properties = ? "
                    f"WHERE rowid = ?",
                    (namespace, owner_id, json.dumps(props), row[0]),
                )
        self._conn.commit()

    @staticmethod
    def _normalize_namespace(namespace: str = "") -> str:
        namespace = str(namespace or "").strip()
        if not namespace:
            return "rest:local"
        try:
            from openjarvis.tools.request_context import (
                get_owner_id,
                get_requester_id,
                get_shared_namespace,
                is_explicit_shared_namespace,
                is_shared_personal_principal,
            )

            if is_shared_personal_principal(namespace):
                explicit_shared_namespace = get_shared_namespace()
                if is_explicit_shared_namespace(
                    namespace,
                    requester_id=get_requester_id(),
                    owner_id=get_owner_id(),
                    allowed_shared_namespaces=(
                        (explicit_shared_namespace,)
                        if explicit_shared_namespace
                        else None
                    ),
                ):
                    return namespace
                raise PermissionError(
                    "Shared or synthetic principals cannot access personal "
                    "knowledge graph data"
                )
        except PermissionError:
            raise
        except Exception:
            if namespace.startswith("rest:key:"):
                raise PermissionError(
                    "Shared or synthetic principals cannot access personal "
                    "knowledge graph data"
                )
        return namespace

    @staticmethod
    def _normalize_owner(owner_id: str = "", namespace: str = "") -> str:
        owner_id = str(owner_id or "").strip()
        namespace = str(namespace or "").strip()
        try:
            from openjarvis.tools.request_context import (
                get_owner_id,
                get_requester_id,
                is_shared_personal_principal,
            )

            owner_id = owner_id or get_owner_id() or get_requester_id()
        except Exception:
            pass
        owner_id = owner_id or namespace or "rest:local"
        try:
            from openjarvis.tools.request_context import (
                get_requester_id,
                get_shared_namespace,
                is_explicit_shared_namespace,
                is_shared_personal_principal,
            )

            if is_shared_personal_principal(namespace):
                explicit_shared_namespace = get_shared_namespace()
                if not is_explicit_shared_namespace(
                    namespace,
                    requester_id=get_requester_id(),
                    owner_id=owner_id,
                    allowed_shared_namespaces=(
                        (explicit_shared_namespace,)
                        if explicit_shared_namespace
                        else None
                    ),
                ):
                    raise PermissionError(
                        "Shared or synthetic principals cannot own personal "
                        "knowledge graph data"
                    )
            elif is_shared_personal_principal(owner_id):
                raise PermissionError(
                    "Shared or synthetic principals cannot own personal "
                    "knowledge graph data"
                )
        except PermissionError:
            raise
        except Exception:
            if owner_id.startswith("rest:key:"):
                raise PermissionError(
                    "Shared or synthetic principals cannot own personal "
                    "knowledge graph data"
                )
        return owner_id

    # -- MemoryBackend ABC --

    def store(
        self,
        key: str,
        content: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Store content as an entity (MemoryBackend interface)."""
        meta = metadata or {}
        namespace = self._normalize_namespace(
            str(meta.get("_openjarvis_namespace") or meta.get("namespace") or "")
        )
        owner_id = self._normalize_owner(
            str(meta.get("_openjarvis_owner_id") or meta.get("owner_id") or ""),
            namespace,
        )
        self.add_entity(
            Entity(
                entity_id=key,
                entity_type=meta.get("entity_type", "document"),
                name=meta.get("name", key),
                properties={"content": content, **(meta.get("properties", {}))},
                namespace=namespace,
                owner_id=owner_id,
            )
        )

    def retrieve(
        self,
        key: str,
        *,
        namespace: str = "",
        owner_id: str = "",
    ) -> Optional[str]:
        """Retrieve content by entity_id (MemoryBackend interface)."""
        namespace = self._normalize_namespace(namespace)
        owner_id = self._normalize_owner(owner_id, namespace)
        entity = self.get_entity(
            key,
            namespace=namespace,
            owner_id=owner_id,
        )
        if entity:
            return entity.properties.get("content", json.dumps(entity.properties))
        return None

    def search(self, query: str, top_k: int = 5, **kwargs: Any) -> List[Dict[str, Any]]:
        """Search entities by name/type/content (MemoryBackend interface)."""
        namespace = self._normalize_namespace(str(kwargs.get("namespace") or ""))
        owner_id = self._normalize_owner(
            str(kwargs.get("owner_id") or ""),
            namespace,
        )
        rows = self._conn.execute(
            "SELECT entity_id, entity_type, name, properties, created_at, owner_id "
            "FROM entities "
            "WHERE namespace = ? AND owner_id = ? "
            "AND (name LIKE ? OR entity_type LIKE ? OR properties LIKE ?) "
            "LIMIT ?",
            (
                namespace,
                owner_id,
                f"%{query}%",
                f"%{query}%",
                f"%{query}%",
                top_k,
            ),
        ).fetchall()
        results = []
        for row in rows:
            eid, etype, name, props_json, ts, _owner_id = row
            props = json.loads(props_json) if props_json else {}
            results.append(
                {
                    "key": eid,
                    "content": props.get("content", ""),
                    "score": 1.0,
                    "metadata": {"entity_type": etype, "name": name},
                }
            )
        return results

    def delete(
        self,
        key: str,
        *,
        namespace: str = "",
        owner_id: str = "",
    ) -> bool:
        """Delete an entity and its relations."""
        namespace = self._normalize_namespace(namespace)
        owner_id = self._normalize_owner(owner_id, namespace)
        self._conn.execute(
            "DELETE FROM relations "
            "WHERE namespace = ? AND owner_id = ? "
            "AND (source_id = ? OR target_id = ?)",
            (namespace, owner_id, key, key),
        )
        cur = self._conn.execute(
            "DELETE FROM entities "
            "WHERE entity_id = ? AND namespace = ? AND owner_id = ?",
            (key, namespace, owner_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def clear(
        self,
        *,
        namespace: str = "",
        owner_id: str = "",
    ) -> None:
        """Remove all entities and relations."""
        namespace = self._normalize_namespace(namespace)
        owner_id = self._normalize_owner(owner_id, namespace)
        self._conn.execute(
            "DELETE FROM relations WHERE namespace = ? AND owner_id = ?",
            (namespace, owner_id),
        )
        self._conn.execute(
            "DELETE FROM entities WHERE namespace = ? AND owner_id = ?",
            (namespace, owner_id),
        )
        self._conn.commit()

    # -- Graph-specific operations --

    def add_entity(self, entity: Entity) -> None:
        """Add or update an entity."""
        ts = entity.created_at or time.time()
        namespace = self._normalize_namespace(entity.namespace)
        owner_id = self._normalize_owner(entity.owner_id, namespace)
        properties = dict(entity.properties or {})
        properties["_openjarvis_namespace"] = namespace
        properties["_openjarvis_owner_id"] = owner_id
        self._conn.execute(
            "INSERT OR REPLACE INTO entities"
            " (entity_id, entity_type, name,"
            " properties, created_at, namespace, owner_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                entity.entity_id,
                entity.entity_type,
                entity.name,
                json.dumps(properties),
                ts,
                namespace,
                owner_id,
            ),
        )
        self._conn.commit()

    def get_entity(
        self,
        entity_id: str,
        *,
        namespace: str = "",
        owner_id: str = "",
    ) -> Optional[Entity]:
        """Get entity by ID."""
        namespace = self._normalize_namespace(namespace)
        owner_id = self._normalize_owner(owner_id, namespace)
        row = self._conn.execute(
            "SELECT entity_id, entity_type, name, properties, created_at, owner_id "
            "FROM entities "
            "WHERE entity_id = ? AND namespace = ? AND owner_id = ?",
            (entity_id, namespace, owner_id),
        ).fetchone()
        if not row:
            return None
        return Entity(
            entity_id=row[0],
            entity_type=row[1],
            name=row[2],
            properties=json.loads(row[3]) if row[3] else {},
            created_at=row[4] or 0.0,
            namespace=namespace,
            owner_id=str(row[5] or "").strip() or owner_id,
        )

    def add_relation(self, relation: Relation) -> None:
        """Add a relation between two entities."""
        ts = relation.created_at or time.time()
        namespace = self._normalize_namespace(relation.namespace)
        owner_id = self._normalize_owner(relation.owner_id, namespace)
        properties = dict(relation.properties or {})
        properties["_openjarvis_namespace"] = namespace
        properties["_openjarvis_owner_id"] = owner_id
        source = self.get_entity(
            relation.source_id,
            namespace=namespace,
            owner_id=owner_id,
        )
        target = self.get_entity(
            relation.target_id,
            namespace=namespace,
            owner_id=owner_id,
        )
        if source is None or target is None:
            raise KeyError("Relation endpoints must exist in the same namespace")
        self._conn.execute(
            "INSERT INTO relations"
            " (source_id, target_id, relation_type,"
            " weight, properties, created_at, namespace, owner_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                relation.source_id,
                relation.target_id,
                relation.relation_type,
                relation.weight,
                json.dumps(properties),
                ts,
                namespace,
                owner_id,
            ),
        )
        self._conn.commit()

    def neighbors(
        self,
        entity_id: str,
        *,
        relation_type: Optional[str] = None,
        direction: str = "both",
        limit: int = 50,
        namespace: str = "",
        owner_id: str = "",
    ) -> List[Entity]:
        """Get neighboring entities connected by relations."""
        results: List[Entity] = []
        namespace = self._normalize_namespace(namespace)
        owner_id = self._normalize_owner(owner_id, namespace)
        source_entity = self.get_entity(
            entity_id,
            namespace=namespace,
            owner_id=owner_id,
        )
        if source_entity is None:
            return []

        if direction in ("out", "both"):
            sql = (
                "SELECT target_id FROM relations "
                "WHERE namespace = ? AND owner_id = ? AND source_id = ?"
            )
            params: list = [namespace, owner_id, entity_id]
            if relation_type:
                sql += " AND relation_type = ?"
                params.append(relation_type)
            sql += " LIMIT ?"
            params.append(limit)
            for row in self._conn.execute(sql, params).fetchall():
                entity = self.get_entity(
                    row[0],
                    namespace=namespace,
                    owner_id=owner_id,
                )
                if entity:
                    results.append(entity)

        if direction in ("in", "both"):
            sql = (
                "SELECT source_id FROM relations "
                "WHERE namespace = ? AND owner_id = ? AND target_id = ?"
            )
            params = [namespace, owner_id, entity_id]
            if relation_type:
                sql += " AND relation_type = ?"
                params.append(relation_type)
            sql += " LIMIT ?"
            params.append(limit)
            for row in self._conn.execute(sql, params).fetchall():
                entity = self.get_entity(
                    row[0],
                    namespace=namespace,
                    owner_id=owner_id,
                )
                if entity and entity.entity_id != entity_id:
                    results.append(entity)

        return results[:limit]

    def query_pattern(
        self,
        *,
        entity_type: Optional[str] = None,
        relation_type: Optional[str] = None,
        limit: int = 50,
        namespace: str = "",
        owner_id: str = "",
    ) -> GraphQueryResult:
        """Query entities and relations matching a pattern."""
        entities: List[Entity] = []
        relations: List[Relation] = []
        namespace = self._normalize_namespace(namespace)
        owner_id = self._normalize_owner(owner_id, namespace)

        if entity_type:
            rows = self._conn.execute(
                "SELECT entity_id, entity_type, name, properties, created_at, owner_id "
                "FROM entities "
                "WHERE namespace = ? AND owner_id = ? "
                "AND entity_type = ? LIMIT ?",
                (namespace, owner_id, entity_type, limit),
            ).fetchall()
            for row in rows:
                entities.append(
                    Entity(
                        entity_id=row[0],
                        entity_type=row[1],
                        name=row[2],
                        properties=json.loads(row[3]) if row[3] else {},
                        created_at=row[4] or 0.0,
                        namespace=namespace,
                        owner_id=str(row[5] or "").strip() or owner_id,
                    )
                )

        if relation_type:
            rows = self._conn.execute(
                "SELECT source_id, target_id,"
                " relation_type, weight,"
                " properties, created_at, owner_id "
                "FROM relations"
                " WHERE namespace = ? AND owner_id = ? "
                "AND relation_type = ? LIMIT ?",
                (namespace, owner_id, relation_type, limit),
            ).fetchall()
            for row in rows:
                relations.append(
                    Relation(
                        source_id=row[0],
                        target_id=row[1],
                        relation_type=row[2],
                        weight=row[3],
                        properties=json.loads(row[4]) if row[4] else {},
                        created_at=row[5] or 0.0,
                        namespace=namespace,
                        owner_id=str(row[6] or "").strip() or owner_id,
                    )
                )

        return GraphQueryResult(entities=entities, relations=relations)

    def entity_count(
        self,
        *,
        namespace: str = "",
        owner_id: str = "",
    ) -> int:
        namespace = self._normalize_namespace(namespace)
        owner_id = self._normalize_owner(owner_id, namespace)
        row = self._conn.execute(
            "SELECT COUNT(*) FROM entities WHERE namespace = ? AND owner_id = ?",
            (namespace, owner_id),
        ).fetchone()
        return row[0] if row else 0

    def relation_count(
        self,
        *,
        namespace: str = "",
        owner_id: str = "",
    ) -> int:
        namespace = self._normalize_namespace(namespace)
        owner_id = self._normalize_owner(owner_id, namespace)
        row = self._conn.execute(
            "SELECT COUNT(*) FROM relations WHERE namespace = ? AND owner_id = ?",
            (namespace, owner_id),
        ).fetchone()
        return row[0] if row else 0

    def close(self) -> None:
        self._conn.close()


__all__ = ["Entity", "GraphQueryResult", "KnowledgeGraphMemory", "Relation"]
