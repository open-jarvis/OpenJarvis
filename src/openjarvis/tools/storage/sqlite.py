"""SQLite/FTS5 memory backend — zero-dependency default."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from openjarvis.core.events import EventType, get_event_bus
from openjarvis.core.registry import MemoryRegistry
from openjarvis.tools.storage._stubs import (
    MemoryBackend,
    RetrievalResult,
)


def _check_fts5(conn: sqlite3.Connection) -> bool:
    """Return True if the SQLite build includes FTS5."""
    try:
        opts = conn.execute("PRAGMA compile_options").fetchall()
        return any("FTS5" in o[0].upper() for o in opts)
    except sqlite3.Error:
        return False


@MemoryRegistry.register("sqlite")
class SQLiteMemory(MemoryBackend):
    """Full-text search memory backend using SQLite FTS5.

    Uses the built-in ``sqlite3`` module — no extra dependencies.
    """

    backend_id: str = "sqlite"

    def __init__(self, db_path: str | Path = "") -> None:
        if not db_path:
            from openjarvis.core.config import DEFAULT_CONFIG_DIR

            db_path = str(DEFAULT_CONFIG_DIR / "memory.db")

        self._db_path = str(db_path)
        self._rust_impl = None
        self._conn: sqlite3.Connection | None = None

        from openjarvis._rust_bridge import get_rust_module

        try:
            _rust = get_rust_module()
        except ImportError:
            _rust = None
        if _rust is not None:
            self._rust_impl = _rust.SQLiteMemory(self._db_path)
            return

        db_file = Path(self._db_path)
        db_file.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._create_tables()

    def _create_tables(self) -> None:
        if self._conn is None:
            return
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS documents (
                id       TEXT PRIMARY KEY,
                content  TEXT NOT NULL,
                source   TEXT NOT NULL DEFAULT '',
                metadata TEXT NOT NULL DEFAULT '{}',
                created_at REAL NOT NULL
            );
        """)
        if _check_fts5(self._conn):
            self._conn.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts
                USING fts5(
                    content,
                    source,
                    metadata,
                    tokenize='porter unicode61'
                )
            """)
        self._conn.commit()

    def store(
        self,
        content: str,
        *,
        source: str = "",
        metadata: Optional[Dict[str, Any]] = None,
        namespace: str = "",
    ) -> str:
        """Persist *content* and return a unique document id."""
        namespace = str(namespace or "").strip()
        metadata = dict(metadata or {})
        metadata_namespace = str(metadata.get("_openjarvis_namespace") or "").strip()
        namespace = namespace or metadata_namespace or "rest:local"
        metadata["_openjarvis_namespace"] = namespace
        if self._rust_impl is not None:
            meta_json = json.dumps(metadata) if metadata else None
            bus = get_event_bus()
            doc_id = self._rust_impl.store(content, source, meta_json)
            bus.publish(
                EventType.MEMORY_STORE,
                {
                    "backend": self.backend_id,
                    "doc_id": doc_id,
                    "source": source,
                },
            )
            return doc_id
        if self._conn is None:
            raise RuntimeError("SQLite memory connection is not initialized")
        meta_json = json.dumps(metadata) if metadata else None
        doc_id = str(uuid.uuid4())
        import time

        self._conn.execute(
            "INSERT INTO documents (id, content, source, metadata, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (doc_id, content, source, meta_json or "{}", time.time()),
        )
        if _check_fts5(self._conn):
            self._conn.execute(
                "INSERT INTO documents_fts(rowid, content, source, metadata)"
                " VALUES (?, ?, ?, ?)",
                (
                    self._conn.execute(
                        "SELECT rowid FROM documents WHERE id = ?", (doc_id,)
                    ).fetchone()[0],
                    content,
                    source,
                    meta_json or "{}",
                ),
            )
        self._conn.commit()
        bus = get_event_bus()
        bus.publish(
            EventType.MEMORY_STORE,
            {
                "backend": self.backend_id,
                "doc_id": doc_id,
                "source": source,
            },
        )
        return doc_id

    def replace_source(
        self,
        source: str,
        documents: List[tuple[str, Optional[Dict[str, Any]]]],
        *,
        namespace: str = "rest:local",
    ) -> List[str]:
        """Atomically replace all documents associated with *source*."""
        namespace = str(namespace or "rest:local").strip() or "rest:local"
        if self._rust_impl is not None:
            payload = [
                (
                    content,
                    json.dumps(
                        {
                            **dict(metadata or {}),
                            "_openjarvis_namespace": namespace,
                        }
                    ),
                )
                for content, metadata in documents
            ]
            doc_ids = self._rust_impl.replace_source(source, payload)
            bus = get_event_bus()
            for doc_id in doc_ids:
                bus.publish(
                    EventType.MEMORY_STORE,
                    {
                        "backend": self.backend_id,
                        "doc_id": doc_id,
                        "source": source,
                    },
                )
            return doc_ids
        if self._conn is None:
            raise RuntimeError("SQLite memory connection is not initialized")

        with self._conn:
            rows = self._conn.execute(
                "SELECT rowid, id, metadata FROM documents WHERE source = ?",
                (source,),
            ).fetchall()
            if _check_fts5(self._conn):
                for row in rows:
                    try:
                        metadata = json.loads(row["metadata"] or "{}")
                    except (json.JSONDecodeError, TypeError):
                        metadata = {}
                    row_namespace = str(
                        metadata.get("_openjarvis_namespace") or ""
                    ).strip()
                    if row_namespace != namespace and not (
                        namespace == "rest:local"
                        and row_namespace in {"", "rest:local"}
                    ):
                        continue
                    self._conn.execute(
                        "DELETE FROM documents_fts WHERE rowid = ?",
                        (row["rowid"],),
                    )
            for row in rows:
                try:
                    metadata = json.loads(row["metadata"] or "{}")
                except (json.JSONDecodeError, TypeError):
                    metadata = {}
                row_namespace = str(metadata.get("_openjarvis_namespace") or "").strip()
                if row_namespace == namespace or (
                    namespace == "rest:local" and row_namespace in {"", "rest:local"}
                ):
                    self._conn.execute(
                        "DELETE FROM documents WHERE id = ?", (row["id"],)
                    )

        payload = [
            (
                content,
                json.dumps(
                    {
                        **dict(metadata or {}),
                        "_openjarvis_namespace": namespace,
                    }
                ),
            )
            for content, metadata in documents
        ]
        doc_ids = []
        for content, meta_json in payload:
            metadata_value = json.loads(meta_json) if meta_json else None
            doc_ids.append(self.store(content, source=source, metadata=metadata_value))
        return doc_ids

    def retrieve(
        self,
        query: str,
        *,
        top_k: int = 5,
        **kwargs: Any,
    ) -> List[RetrievalResult]:
        """Search via FTS5, with a LIKE fallback for limited SQLite builds."""
        if not query.strip():
            return []
        namespace = (
            str(kwargs.get("namespace", "") or "rest:local").strip() or "rest:local"
        )
        candidate_limit = max(1, int(top_k)) * 10
        if self._rust_impl is not None:
            from openjarvis._rust_bridge import retrieval_results_from_json

            results = retrieval_results_from_json(
                self._rust_impl.retrieve(query, candidate_limit),
            )
            if namespace:
                results = [
                    result
                    for result in results
                    if (
                        str(
                            (getattr(result, "metadata", {}) or {}).get(
                                "_openjarvis_namespace",
                                "",
                            )
                            or ""
                        ).strip()
                        == namespace
                        or (
                            namespace == "rest:local"
                            and not str(
                                (getattr(result, "metadata", {}) or {}).get(
                                    "_openjarvis_namespace",
                                    "",
                                )
                                or ""
                            ).strip()
                        )
                    )
                ]
            results = results[: max(1, int(top_k))]
            bus = get_event_bus()
            bus.publish(
                EventType.MEMORY_RETRIEVE,
                {
                    "backend": self.backend_id,
                    "query": query,
                    "num_results": len(results),
                },
            )
            return results
        if self._conn is None:
            raise RuntimeError("SQLite memory connection is not initialized")

        rows: List[sqlite3.Row] = []
        if _check_fts5(self._conn):
            terms = re.findall(r"\w+", query, flags=re.UNICODE)
            fts_query = " ".join(f'"{term}"' for term in terms if term)
            if fts_query:
                rows = self._conn.execute(
                    """
                    SELECT d.id, d.content, d.source, d.metadata,
                           bm25(documents_fts) AS rank
                    FROM documents_fts
                    JOIN documents d ON d.rowid = documents_fts.rowid
                    WHERE documents_fts MATCH ?
                    ORDER BY rank
                    LIMIT ?
                    """,
                    (fts_query, candidate_limit),
                ).fetchall()
        if not rows:
            tokens = re.findall(r"\w+", query, flags=re.UNICODE)
            if tokens:
                clauses = []
                params: List[Any] = []
                for token in tokens[:12]:
                    clauses.append("(content LIKE ? OR source LIKE ?)")
                    params.extend((f"%{token}%", f"%{token}%"))
                params.append(candidate_limit)
                rows = self._conn.execute(
                    """
                    SELECT id, content, source, metadata, 0.0 AS rank
                    FROM documents
                    WHERE """
                    + " OR ".join(clauses)
                    + " LIMIT ?",
                    tuple(params),
                ).fetchall()

        results = []
        for row in rows:
            rank = float(row["rank"] or 0.0)
            metadata = json.loads(row["metadata"] or "{}")
            if namespace:
                row_namespace = str(
                    metadata.get("_openjarvis_namespace", "") or ""
                ).strip()
                if row_namespace != namespace and not (
                    namespace == "rest:local" and not row_namespace
                ):
                    continue
            results.append(
                RetrievalResult(
                    content=row["content"],
                    score=max(0.0, min(1.0, 1.0 / (1.0 + abs(rank)))),
                    source=row["source"] or "",
                    metadata=metadata,
                )
            )
        results = results[: max(1, int(top_k))]
        bus = get_event_bus()
        bus.publish(
            EventType.MEMORY_RETRIEVE,
            {
                "backend": self.backend_id,
                "query": query,
                "num_results": len(results),
            },
        )
        return results

    def delete(
        self,
        doc_id: str,
        *,
        namespace: str = "rest:local",
    ) -> bool:
        """Delete a document by id."""
        namespace = str(namespace or "rest:local").strip() or "rest:local"
        if self._rust_impl is not None:
            if namespace != "rest:local":
                return False
            return self._rust_impl.delete(doc_id)
        if self._conn is None:
            raise RuntimeError("SQLite memory connection is not initialized")
        row = self._conn.execute(
            "SELECT rowid, metadata FROM documents WHERE id = ?",
            (doc_id,),
        ).fetchone()
        if row is None:
            return False
        try:
            metadata = json.loads(row["metadata"] or "{}")
        except (json.JSONDecodeError, TypeError):
            metadata = {}
        row_namespace = str(metadata.get("_openjarvis_namespace") or "").strip()
        if row_namespace != namespace and not (
            namespace == "rest:local" and not row_namespace
        ):
            return False
        with self._conn:
            if _check_fts5(self._conn):
                self._conn.execute(
                    "DELETE FROM documents_fts WHERE rowid = ?",
                    (row["rowid"],),
                )
            self._conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        return True

    def clear(self, *, namespace: str = "rest:local") -> None:
        """Remove all stored documents."""
        namespace = str(namespace or "rest:local").strip() or "rest:local"
        if self._rust_impl is not None:
            if namespace != "rest:local":
                return
            return self._rust_impl.clear()
        if self._conn is None:
            raise RuntimeError("SQLite memory connection is not initialized")
        with self._conn:
            rows = self._conn.execute(
                "SELECT rowid, id, metadata FROM documents"
            ).fetchall()
            if _check_fts5(self._conn):
                for row in rows:
                    try:
                        metadata = json.loads(row["metadata"] or "{}")
                    except (json.JSONDecodeError, TypeError):
                        metadata = {}
                    row_namespace = str(
                        metadata.get("_openjarvis_namespace") or ""
                    ).strip()
                    if row_namespace == namespace or (
                        namespace == "rest:local" and not row_namespace
                    ):
                        self._conn.execute(
                            "DELETE FROM documents_fts WHERE rowid = ?",
                            (row["rowid"],),
                        )
            for row in rows:
                try:
                    metadata = json.loads(row["metadata"] or "{}")
                except (json.JSONDecodeError, TypeError):
                    metadata = {}
                row_namespace = str(metadata.get("_openjarvis_namespace") or "").strip()
                if row_namespace == namespace or (
                    namespace == "rest:local" and not row_namespace
                ):
                    self._conn.execute(
                        "DELETE FROM documents WHERE id = ?", (row["id"],)
                    )

    def count(self, *, namespace: str = "rest:local") -> int:
        """Return the number of stored documents."""
        namespace = str(namespace or "rest:local").strip() or "rest:local"
        if self._rust_impl is not None:
            if namespace != "rest:local":
                return 0
            return self._rust_impl.count()
        if self._conn is None:
            raise RuntimeError("SQLite memory connection is not initialized")
        rows = self._conn.execute("SELECT metadata FROM documents").fetchall()
        count = 0
        for row in rows:
            try:
                metadata = json.loads(row["metadata"] or "{}")
            except (json.JSONDecodeError, TypeError):
                metadata = {}
            row_namespace = str(metadata.get("_openjarvis_namespace") or "").strip()
            if row_namespace == namespace or (
                namespace == "rest:local" and not row_namespace
            ):
                count += 1
        return count

    def close(self) -> None:
        """Close the database connection."""
        if self._rust_impl is not None:
            close = getattr(self._rust_impl, "close", None)
            if callable(close):
                close()
            return
        if self._conn is not None:
            self._conn.close()
            self._conn = None


__all__ = ["SQLiteMemory"]
