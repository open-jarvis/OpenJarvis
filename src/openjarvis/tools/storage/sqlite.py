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
    ) -> str:
        """Persist *content* and return a unique document id."""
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
    ) -> List[str]:
        """Atomically replace all documents associated with *source*."""
        if self._rust_impl is not None:
            payload = [
                (content, json.dumps(metadata) if metadata else None)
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
                "SELECT rowid FROM documents WHERE source = ?",
                (source,),
            ).fetchall()
            if _check_fts5(self._conn):
                for row in rows:
                    self._conn.execute(
                        "DELETE FROM documents_fts WHERE rowid = ?",
                        (row["rowid"],),
                    )
            self._conn.execute("DELETE FROM documents WHERE source = ?", (source,))

        payload = [
            (content, json.dumps(metadata) if metadata else None)
            for content, metadata in documents
        ]
        doc_ids = []
        for content, meta_json in payload:
            metadata_value = json.loads(meta_json) if meta_json else None
            doc_ids.append(
                self.store(content, source=source, metadata=metadata_value)
            )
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
        if self._rust_impl is not None:
            from openjarvis._rust_bridge import retrieval_results_from_json

            results = retrieval_results_from_json(
                self._rust_impl.retrieve(query, top_k),
            )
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
                    (fts_query, max(1, top_k)),
                ).fetchall()
        if not rows:
            tokens = re.findall(r"\w+", query, flags=re.UNICODE)
            if tokens:
                clauses = []
                params: List[Any] = []
                for token in tokens[:12]:
                    clauses.append("(content LIKE ? OR source LIKE ?)")
                    params.extend((f"%{token}%", f"%{token}%"))
                params.append(max(1, top_k))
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
            results.append(
                RetrievalResult(
                    content=row["content"],
                    score=max(0.0, min(1.0, 1.0 / (1.0 + abs(rank)))),
                    source=row["source"] or "",
                    metadata=json.loads(row["metadata"] or "{}"),
                )
            )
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

    def delete(self, doc_id: str) -> bool:
        """Delete a document by id."""
        if self._rust_impl is not None:
            return self._rust_impl.delete(doc_id)
        if self._conn is None:
            raise RuntimeError("SQLite memory connection is not initialized")
        row = self._conn.execute(
            "SELECT rowid FROM documents WHERE id = ?",
            (doc_id,),
        ).fetchone()
        if row is None:
            return False
        with self._conn:
            if _check_fts5(self._conn):
                self._conn.execute(
                    "DELETE FROM documents_fts WHERE rowid = ?",
                    (row["rowid"],),
                )
            self._conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        return True

    def clear(self) -> None:
        """Remove all stored documents."""
        if self._rust_impl is not None:
            return self._rust_impl.clear()
        if self._conn is None:
            raise RuntimeError("SQLite memory connection is not initialized")
        with self._conn:
            if _check_fts5(self._conn):
                self._conn.execute("DELETE FROM documents_fts")
            self._conn.execute("DELETE FROM documents")

    def count(self) -> int:
        """Return the number of stored documents."""
        if self._rust_impl is not None:
            return self._rust_impl.count()
        if self._conn is None:
            raise RuntimeError("SQLite memory connection is not initialized")
        row = self._conn.execute("SELECT COUNT(*) AS count FROM documents").fetchone()
        return int(row["count"] if row else 0)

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
