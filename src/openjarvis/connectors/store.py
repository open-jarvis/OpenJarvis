"""KnowledgeStore — source-aware SQLite/FTS5 memory backend for Deep Research.

Extends ``MemoryBackend`` with per-document provenance columns so that the
IngestionPipeline and the ``knowledge_search`` tool can filter results by
source, doc_type, author, and timestamp ranges.

Pure Python ``sqlite3`` (no Rust extension required).
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Union

from openjarvis.core.events import EventType, get_event_bus
from openjarvis.core.registry import MemoryRegistry
from openjarvis.tools.storage._stubs import MemoryBackend, RetrievalResult


def _require_personal_knowledge_namespace(
    namespace: str,
    *,
    owner_id: str = "",
    requester_id: str = "",
) -> str:
    """Reject shared/synthetic namespaces instead of falling back to local."""
    namespace = str(namespace or "").strip()
    if not namespace:
        return "rest:local"
    try:
        from openjarvis.tools.request_context import (
            get_owner_id,
            get_requester_id,
            is_explicit_shared_namespace,
            is_shared_personal_principal,
        )

        if is_shared_personal_principal(namespace):
            owner_id = str(owner_id or get_owner_id() or "").strip()
            requester_id = str(requester_id or get_requester_id() or "").strip()
            if is_explicit_shared_namespace(
                namespace,
                requester_id=requester_id,
                owner_id=owner_id,
            ):
                return namespace
            raise PermissionError(
                "Shared or synthetic principals cannot access personal knowledge"
            )
    except PermissionError:
        raise
    except Exception:
        if namespace.startswith("rest:key:"):
            raise PermissionError(
                "Shared or synthetic principals cannot access personal knowledge"
            )
    return namespace


# ---------------------------------------------------------------------------
# DDL
# ---------------------------------------------------------------------------

_CREATE_MAIN_TABLE = """
CREATE TABLE IF NOT EXISTS knowledge_chunks (
    id            TEXT PRIMARY KEY,
    doc_id        TEXT NOT NULL,
    content       TEXT NOT NULL,
    source        TEXT NOT NULL DEFAULT '',
    source_id     TEXT NOT NULL DEFAULT '',
    doc_type      TEXT NOT NULL DEFAULT '',
    title         TEXT NOT NULL DEFAULT '',
    author        TEXT NOT NULL DEFAULT '',
    participants  TEXT NOT NULL DEFAULT '[]',
    participants_raw TEXT NOT NULL DEFAULT '[]',
    timestamp     TEXT NOT NULL DEFAULT '',
    thread_id     TEXT NOT NULL DEFAULT '',
    channel       TEXT NOT NULL DEFAULT '',
    url           TEXT NOT NULL DEFAULT '',
    metadata      TEXT NOT NULL DEFAULT '{}',
    namespace     TEXT NOT NULL DEFAULT '',
    chunk_index   INTEGER NOT NULL DEFAULT 0,
    embedding     BLOB,
    embedding_model_version TEXT NOT NULL DEFAULT '',
    content_hash  TEXT NOT NULL DEFAULT '',
    deleted_at    REAL,
    last_synced   REAL NOT NULL DEFAULT 0,
    created_at    REAL NOT NULL
);
"""

# Additive migrations: existing installs get new columns via ALTER TABLE.
# Order doesn't matter — each entry is independent and idempotent.
_V1_COLUMNS: List[tuple[str, str]] = [
    ("source_id", "TEXT NOT NULL DEFAULT ''"),
    ("participants_raw", "TEXT NOT NULL DEFAULT '[]'"),
    ("namespace", "TEXT NOT NULL DEFAULT ''"),
    ("channel", "TEXT NOT NULL DEFAULT ''"),
    ("embedding", "BLOB"),
    ("embedding_model_version", "TEXT NOT NULL DEFAULT ''"),
    ("content_hash", "TEXT NOT NULL DEFAULT ''"),
    ("deleted_at", "REAL"),
    ("last_synced", "REAL NOT NULL DEFAULT 0"),
]

_CREATE_FTS_TABLE = """
CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts
USING fts5(
    content,
    title,
    author,
    content='knowledge_chunks',
    content_rowid='rowid',
    tokenize='porter unicode61'
);
"""

_CREATE_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS knowledge_ai AFTER INSERT ON knowledge_chunks BEGIN
    INSERT INTO knowledge_fts(rowid, content, title, author)
    VALUES (new.rowid, new.content, new.title, new.author);
END;

CREATE TRIGGER IF NOT EXISTS knowledge_ad AFTER DELETE ON knowledge_chunks BEGIN
    INSERT INTO knowledge_fts(knowledge_fts, rowid, content, title, author)
    VALUES ('delete', old.rowid, old.content, old.title, old.author);
END;

CREATE TRIGGER IF NOT EXISTS knowledge_au AFTER UPDATE ON knowledge_chunks BEGIN
    INSERT INTO knowledge_fts(knowledge_fts, rowid, content, title, author)
    VALUES ('delete', old.rowid, old.content, old.title, old.author);
    INSERT INTO knowledge_fts(rowid, content, title, author)
    VALUES (new.rowid, new.content, new.title, new.author);
END;
"""

_CREATE_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_kc_source        ON knowledge_chunks(source);
CREATE INDEX IF NOT EXISTS idx_kc_doc_type      ON knowledge_chunks(doc_type);
CREATE INDEX IF NOT EXISTS idx_kc_author        ON knowledge_chunks(author);
CREATE INDEX IF NOT EXISTS idx_kc_timestamp     ON knowledge_chunks(timestamp);
CREATE INDEX IF NOT EXISTS idx_kc_thread_id     ON knowledge_chunks(thread_id);
CREATE INDEX IF NOT EXISTS idx_kc_doc_id        ON knowledge_chunks(doc_id);
CREATE INDEX IF NOT EXISTS idx_kc_source_id     ON knowledge_chunks(source_id);
CREATE INDEX IF NOT EXISTS idx_kc_content_hash  ON knowledge_chunks(content_hash);
DROP INDEX IF EXISTS idx_kc_natural_key;
CREATE UNIQUE INDEX IF NOT EXISTS idx_kc_natural_key
    ON knowledge_chunks(source, source_id, chunk_index, namespace)
    WHERE source_id != '';
"""

# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _to_iso(ts: Optional[Union[datetime, str]]) -> str:
    """Normalise a timestamp to ISO 8601 string (UTC)."""
    if ts is None:
        return ""
    if isinstance(ts, str):
        return ts
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.isoformat()


def _to_epoch(ts: Union[datetime, str, float, int]) -> float:
    """Normalise a timestamp to Unix epoch seconds (float)."""
    if isinstance(ts, (int, float)):
        return float(ts)
    if isinstance(ts, str):
        # Treat empty/zero-ish strings as epoch 0; otherwise parse ISO 8601.
        if not ts:
            return 0.0
        return datetime.fromisoformat(ts).timestamp()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.timestamp()


# ---------------------------------------------------------------------------
# KnowledgeStore
# ---------------------------------------------------------------------------


@MemoryRegistry.register("knowledge")
class KnowledgeStore(MemoryBackend):
    """Source-aware SQLite/FTS5 knowledge store for Deep Research.

    Stores document chunks with rich provenance metadata and supports
    filtered BM25 retrieval by source, doc_type, author, and timestamp.
    """

    backend_id: str = "knowledge"

    def __init__(self, db_path: Union[str, Path] = "") -> None:
        if not db_path:
            from openjarvis.core.config import DEFAULT_CONFIG_DIR

            db_path = DEFAULT_CONFIG_DIR / "knowledge.db"

        self._db_path = str(db_path)
        # Ensure the parent directory exists (skip for :memory:)
        if self._db_path != ":memory:":
            from openjarvis.security.file_utils import secure_create

            secure_create(Path(self._db_path))

        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._setup()

    def __enter__(self) -> "KnowledgeStore":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Internal setup
    # ------------------------------------------------------------------

    def _setup(self) -> None:
        """Create tables, FTS virtual table, triggers and indexes."""
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._secure_wal_sidecars()
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.executescript(
            _CREATE_MAIN_TABLE + _CREATE_FTS_TABLE + _CREATE_TRIGGERS
        )
        self._migrate_v1_columns()
        self._backfill_namespace_column()
        # Indexes reference the new columns, so they run after migrations.
        self._conn.executescript(_CREATE_INDEXES)
        self._conn.commit()
        self._secure_wal_sidecars()

    def _secure_wal_sidecars(self) -> None:
        if self._db_path == ":memory:":
            return
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{self._db_path}{suffix}")
            if sidecar.exists():
                os.chmod(sidecar, 0o600)

    def _migrate_v1_columns(self) -> None:
        """Add v1 schema columns to pre-existing tables (idempotent)."""
        existing = {
            row[1]
            for row in self._conn.execute(
                "PRAGMA table_info(knowledge_chunks)"
            ).fetchall()
        }
        for col_name, col_def in _V1_COLUMNS:
            if col_name not in existing:
                self._conn.execute(
                    f"ALTER TABLE knowledge_chunks ADD COLUMN {col_name} {col_def}"
                )

    def _backfill_namespace_column(self) -> None:
        """Backfill namespace metadata for rows created before the column existed."""
        rows = self._conn.execute(
            "SELECT id, metadata, namespace FROM knowledge_chunks "
            "WHERE namespace IS NULL OR namespace = ''"
        ).fetchall()
        for row in rows:
            namespace = ""
            meta = {}
            try:
                meta = json.loads(row["metadata"]) if row["metadata"] else {}
                namespace = str(meta.get("_openjarvis_namespace", "") or "").strip()
            except Exception:
                namespace = ""
                meta = {}
            if not namespace:
                namespace = "rest:local"
            meta["_openjarvis_namespace"] = namespace
            self._conn.execute(
                "UPDATE knowledge_chunks SET namespace = ?, metadata = ? WHERE id = ?",
                (namespace, json.dumps(meta), row["id"]),
            )

    # ------------------------------------------------------------------
    # MemoryBackend interface
    # ------------------------------------------------------------------

    def store(  # type: ignore[override]
        self,
        content: str,
        *,
        source: str = "",
        doc_type: str = "",
        doc_id: Optional[str] = None,
        title: str = "",
        author: str = "",
        participants: Optional[List[str]] = None,
        timestamp: Optional[Union[datetime, str]] = None,
        thread_id: Optional[str] = None,
        url: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        chunk_index: int = 0,
        # v1 schema additions
        source_id: str = "",
        participants_raw: Optional[List[str]] = None,
        channel: Optional[str] = None,
        content_hash: str = "",
        embedding: Optional[bytes] = None,
        embedding_model_version: str = "",
        last_synced: Optional[Union[datetime, str, float]] = None,
        namespace: str = "",
    ) -> str:
        """Persist a content chunk and return its unique chunk id.

        All source-level fields are merged into the stored metadata so that
        ``retrieve()`` results carry full provenance.
        """
        chunk_id = str(uuid.uuid4())
        if doc_id is None:
            doc_id = str(uuid.uuid4())

        ts_str = _to_iso(timestamp)
        participants_json = json.dumps(participants or [])
        participants_raw_json = json.dumps(participants_raw or [])
        last_synced_epoch = (
            _to_epoch(last_synced) if last_synced is not None else time.time()
        )

        # Merge provenance fields into metadata for easy access in results
        combined_meta: Dict[str, Any] = dict(metadata or {})
        namespace = str(namespace or "").strip()
        if not namespace:
            namespace = str(
                combined_meta.get("_openjarvis_namespace", "") or ""
            ).strip()
        if not namespace:
            namespace = "rest:local"
        namespace = _require_personal_knowledge_namespace(
            namespace,
            owner_id=str(combined_meta.get("_openjarvis_owner_id") or "").strip(),
            requester_id=str(
                combined_meta.get("_openjarvis_requester_id") or ""
            ).strip(),
        )
        combined_meta["_openjarvis_namespace"] = namespace
        namespace = (
            str(combined_meta.get("_openjarvis_namespace") or "").strip()
            or "rest:local"
        )
        combined_meta["_openjarvis_namespace"] = namespace
        combined_meta["chunk_id"] = chunk_id
        combined_meta["source"] = source
        combined_meta["source_id"] = source_id
        combined_meta["doc_type"] = doc_type
        combined_meta["doc_id"] = doc_id
        combined_meta["title"] = title
        combined_meta["author"] = author
        combined_meta["participants"] = participants or []
        combined_meta["participants_raw"] = participants_raw or []
        combined_meta["timestamp"] = ts_str
        combined_meta["thread_id"] = thread_id or ""
        combined_meta["channel"] = channel or ""
        combined_meta["url"] = url or ""
        combined_meta["chunk_index"] = chunk_index
        combined_meta["content_hash"] = content_hash
        combined_meta["embedding_model_version"] = embedding_model_version

        storage_source_id = str(source_id or "").strip()
        if (
            storage_source_id
            and namespace != "rest:local"
            and not storage_source_id.startswith(f"{namespace}:")
        ):
            storage_source_id = f"{namespace}:{storage_source_id}"
        if storage_source_id:
            combined_meta["source_id"] = storage_source_id

        meta_json = json.dumps(combined_meta)

        cur = self._conn.execute(
            """
            INSERT OR IGNORE INTO knowledge_chunks
                (id, doc_id, content, source, source_id, doc_type, title, author,
                 participants, participants_raw, timestamp, thread_id, channel,
                 url, metadata, namespace, chunk_index, embedding,
                 embedding_model_version,
                 content_hash, last_synced, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                chunk_id,
                doc_id,
                content,
                source,
                storage_source_id,
                doc_type,
                title,
                author,
                participants_json,
                participants_raw_json,
                ts_str,
                thread_id or "",
                channel or "",
                url or "",
                meta_json,
                namespace,
                chunk_index,
                embedding,
                embedding_model_version,
                content_hash,
                last_synced_epoch,
                time.time(),
            ),
        )
        self._conn.commit()
        self._secure_wal_sidecars()

        # If the natural-key (source, source_id, chunk_index) already existed
        # SQLite skipped the insert. Re-runs of the dogfood script or a
        # SyncEngine that re-emits a known document hit this path; return
        # the existing chunk id so callers don't see two different identities
        # for the same row, and suppress the MEMORY_STORE event (nothing new
        # was actually written).
        if cur.rowcount == 0:
            existing = self._conn.execute(
                "SELECT id FROM knowledge_chunks "
                "WHERE source=? AND source_id=? AND chunk_index=? AND namespace=?",
                (source, storage_source_id, chunk_index, namespace),
            ).fetchone()
            if existing is not None:
                return existing["id"]
            return chunk_id

        get_event_bus().publish(
            EventType.MEMORY_STORE,
            {
                "backend": self.backend_id,
                "chunk_id": chunk_id,
                "doc_id": doc_id,
                "source": source,
                "doc_type": doc_type,
            },
        )
        return chunk_id

    def retrieve(
        self,
        query: str,
        *,
        top_k: int = 5,
        source: Optional[str] = None,
        doc_type: Optional[str] = None,
        author: Optional[str] = None,
        since: Optional[Union[datetime, str]] = None,
        until: Optional[Union[datetime, str]] = None,
        **kwargs: Any,
    ) -> List[RetrievalResult]:
        """Search using FTS5 BM25 with optional column filters.

        Parameters
        ----------
        query:    Plain-text search query (FTS5 punctuation is handled internally).
        top_k:    Maximum number of results.
        source:   Restrict to chunks from this source (e.g. "gmail").
        doc_type: Restrict to chunks of this type (e.g. "email").
        author:   Restrict to chunks authored by this person.
        since:    Exclude chunks whose timestamp is earlier than this value.
        until:    Exclude chunks whose timestamp is later than this value.
        """
        # Callers pass ordinary text, not FTS5 expressions. Punctuation such
        # as apostrophes, hyphens and question marks is otherwise parsed as
        # query syntax and can turn a matching search into an empty result.
        terms = re.findall(r"\w+", query)
        if not terms:
            return []
        fts_query = " OR ".join(f'"{term}"' for term in terms)

        def _clean_str(val: Optional[str]) -> Optional[str]:
            if isinstance(val, str):
                return val.strip() or None
            return val

        source_val = _clean_str(source)
        doc_type_val = _clean_str(doc_type)
        author_val = _clean_str(author)

        def _clean_ts(val: Union[datetime, str, None]) -> Union[datetime, str, None]:
            if isinstance(val, str):
                s = val.strip()
                return s if s else None
            return val

        since_val = _clean_ts(since)
        until_val = _clean_ts(until)
        namespace = str(kwargs.get("namespace", "") or "").strip()
        if not namespace:
            try:
                from openjarvis.tools.request_context import get_requester_id

                namespace = get_requester_id()
            except Exception:
                namespace = ""
        namespace = str(namespace or "").strip() or "rest:local"
        try:
            namespace = _require_personal_knowledge_namespace(
                namespace,
                owner_id=str(kwargs.get("owner_id") or "").strip(),
                requester_id=str(kwargs.get("requester_id") or "").strip(),
            )
        except PermissionError:
            return []
        candidate_limit = max(1, int(top_k)) * 10

        since_str = _to_iso(since_val) if since_val is not None else None
        until_str = _to_iso(until_val) if until_val is not None else None

        # Build the WHERE clause for filter columns
        filters: List[str] = []
        params: List[Any] = []

        if source_val is not None:
            filters.append("kc.source = ?")
            params.append(source_val)
        if doc_type_val is not None:
            filters.append("kc.doc_type = ?")
            params.append(doc_type_val)
        if author_val is not None:
            filters.append("kc.author = ?")
            params.append(author_val)
        if since_str:
            filters.append("kc.timestamp >= ?")
            params.append(since_str)
        if until_str:
            filters.append("kc.timestamp <= ?")
            params.append(until_str)
        if namespace == "rest:local":
            filters.append("(kc.namespace = 'rest:local' OR kc.namespace = '')")
        else:
            filters.append("kc.namespace = ?")
            params.append(namespace)

        # Always exclude tombstoned rows.
        filters.append("kc.deleted_at IS NULL")

        where_clause = "AND " + " AND ".join(filters)

        # FTS5 bm25() returns negative scores; abs() gives a positive rank
        sql = f"""
            SELECT
                kc.id,
                kc.content,
                kc.source,
                kc.metadata,
                abs(bm25(knowledge_fts)) AS score
            FROM knowledge_fts
            JOIN knowledge_chunks kc ON knowledge_fts.rowid = kc.rowid
            WHERE knowledge_fts MATCH ?
            {where_clause}
            ORDER BY score DESC
            LIMIT ?
        """

        try:
            rows = self._conn.execute(
                sql,
                [fts_query] + params + [candidate_limit],
            ).fetchall()
        except sqlite3.OperationalError as exc:
            # Only malformed FTS expressions are empty searches. Other SQLite
            # failures must reach callers rather than masquerade as no matches.
            if str(exc).lower().startswith("fts5: syntax error"):
                return []
            raise

        results: List[RetrievalResult] = []
        for row in rows:
            meta = json.loads(row["metadata"]) if row["metadata"] else {}
            # Ensure chunk_id is always present in metadata (backfill for
            # rows stored before this field was added to combined_meta).
            if "chunk_id" not in meta:
                meta["chunk_id"] = row["id"]
            row_namespace = str(meta.get("_openjarvis_namespace", "") or "").strip()
            if row_namespace != namespace and not (
                namespace == "rest:local" and not row_namespace
            ):
                continue
            results.append(
                RetrievalResult(
                    content=row["content"],
                    score=float(row["score"]),
                    source=row["source"],
                    metadata=meta,
                )
            )
        results = results[: max(1, int(top_k))]

        get_event_bus().publish(
            EventType.MEMORY_RETRIEVE,
            {
                "backend": self.backend_id,
                "query": query,
                "num_results": len(results),
                "filters": {
                    "source": source,
                    "doc_type": doc_type,
                    "author": author,
                    "since": since_str,
                    "until": until_str,
                },
            },
        )
        return results

    def chunk_hashes(
        self,
        doc_id: str,
        source_id: str,
        *,
        namespace: str = "",
    ) -> Dict[int, str]:
        """Return ``{chunk_index: content_hash}`` for one document's body chunks.

        Scoped by *source_id* as well as *doc_id* because attachment chunks
        share the parent ``doc_id`` under a synthetic ``source_id`` and
        restart ``chunk_index`` at 0. Empty when nothing is stored. The
        ingestion pipeline compares this against a freshly chunked document
        to decide whether a re-sync needs to rewrite it.
        """
        sql = (
            "SELECT chunk_index, content_hash FROM knowledge_chunks "
            "WHERE doc_id = ? AND source_id = ?"
        )
        params: list[Any] = [doc_id, source_id]
        if namespace:
            sql += " AND json_extract(metadata, '$._openjarvis_namespace') = ?"
            params.append(namespace)
        rows = self._conn.execute(sql, params).fetchall()
        return {row[0]: row[1] or "" for row in rows}

    def embedding_versions(
        self,
        doc_id: str,
        source_id: str,
        *,
        namespace: str = "",
    ) -> set[str]:
        """Return the distinct ``embedding_model_version`` values on a document's body.

        Rows that were ingested without an embedder carry ``""``. The
        ingestion pipeline uses this to notice that an embedder has since
        become available (or changed model) and re-embed an otherwise
        unchanged document.
        """
        sql = (
            "SELECT DISTINCT embedding_model_version FROM knowledge_chunks "
            "WHERE doc_id = ? AND source_id = ?"
        )
        params: list[Any] = [doc_id, source_id]
        if namespace:
            sql += " AND json_extract(metadata, '$._openjarvis_namespace') = ?"
            params.append(namespace)
        rows = self._conn.execute(sql, params).fetchall()
        return {row[0] or "" for row in rows}

    def delete(self, doc_id: str, *, namespace: str = "rest:local") -> bool:
        """Delete all chunks with the given *doc_id*. Returns True if any existed."""
        namespace = str(namespace or "rest:local").strip() or "rest:local"
        try:
            namespace = _require_personal_knowledge_namespace(namespace)
        except PermissionError:
            return False
        if namespace:
            cur = self._conn.execute(
                "DELETE FROM knowledge_chunks WHERE doc_id = ? "
                "AND json_extract(metadata, '$._openjarvis_namespace') = ?",
                (doc_id, namespace),
            )
        else:
            cur = self._conn.execute(
                "DELETE FROM knowledge_chunks WHERE doc_id = ?", (doc_id,)
            )
        self._conn.commit()
        self._secure_wal_sidecars()
        return cur.rowcount > 0

    def delete_by_source(
        self,
        source: str,
        *,
        namespace: str = "rest:local",
    ) -> int:
        """Delete all chunks with the given *source*. Returns the count removed.

        Must be called when a connector is disconnected so a later
        reconnect -- to the same or a different underlying data source --
        starts clean. Without this, orphaned chunks from the old source
        remain indexed forever, and if the new source produces a doc_id
        that happens to collide with one of them (e.g. two vaults each
        containing a file at the same relative path), the ingestion
        pipeline's duplicate-doc_id dedup silently discards the new
        content in favor of the stale orphan.
        """
        return self.delete_by_sources((source,), namespace=namespace)

    def delete_by_sources(
        self,
        sources: Iterable[str],
        *,
        namespace: str = "rest:local",
    ) -> int:
        """Atomically delete chunks belonging to any of *sources*."""
        namespace = str(namespace or "rest:local").strip() or "rest:local"
        try:
            namespace = _require_personal_knowledge_namespace(namespace)
        except PermissionError:
            return 0
        unique_sources = tuple(dict.fromkeys(sources))
        if not unique_sources:
            return 0
        placeholders = ", ".join("?" for _ in unique_sources)
        try:
            cur = self._conn.execute(
                f"DELETE FROM knowledge_chunks "
                f"WHERE source IN ({placeholders}) "
                "AND json_extract(metadata, '$._openjarvis_namespace') = ?",
                (*unique_sources, namespace),
            )
            self._conn.commit()
            self._secure_wal_sidecars()
        except Exception:
            self._conn.rollback()
            raise
        return cur.rowcount

    def clear(self, *, namespace: str = "rest:local") -> None:
        """Remove all stored chunks."""
        namespace = str(namespace or "rest:local").strip() or "rest:local"
        try:
            namespace = _require_personal_knowledge_namespace(namespace)
        except PermissionError:
            return
        rows = self._conn.execute(
            "SELECT rowid, metadata FROM knowledge_chunks"
        ).fetchall()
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
                    "DELETE FROM knowledge_chunks WHERE rowid = ?",
                    (row["rowid"],),
                )
        self._conn.commit()
        self._secure_wal_sidecars()

    # ------------------------------------------------------------------
    # Extra helpers
    # ------------------------------------------------------------------

    def count(self, *, namespace: str = "rest:local") -> int:
        """Return the total number of stored chunks."""
        namespace = str(namespace or "rest:local").strip() or "rest:local"
        try:
            namespace = _require_personal_knowledge_namespace(namespace)
        except PermissionError:
            return 0
        rows = self._conn.execute(
            "SELECT metadata FROM knowledge_chunks WHERE deleted_at IS NULL"
        ).fetchall()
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

    def distinct_sources(
        self,
        *,
        namespace: str = "rest:local",
    ) -> List[str]:
        """Return the sorted list of distinct ``source`` values currently indexed.

        Used by the research agent to populate the system prompt with the
        sources the user actually has connected — so the model doesn't
        mention "Notion" or "Apple Notes" when nothing from those sources
        is in the corpus.
        """
        namespace = str(namespace or "rest:local").strip() or "rest:local"
        try:
            namespace = _require_personal_knowledge_namespace(namespace)
        except PermissionError:
            return []
        rows = self._conn.execute(
            "SELECT DISTINCT source, metadata FROM knowledge_chunks "
            "WHERE source IS NOT NULL AND source != '' AND deleted_at IS NULL "
            "ORDER BY source"
        ).fetchall()
        sources: List[str] = []
        seen: set[str] = set()
        for row in rows:
            try:
                metadata = json.loads(row["metadata"] or "{}")
            except (json.JSONDecodeError, TypeError):
                metadata = {}
            row_namespace = str(metadata.get("_openjarvis_namespace") or "").strip()
            if (
                row_namespace == namespace
                or (namespace == "rest:local" and not row_namespace)
            ) and row["source"] not in seen:
                seen.add(row["source"])
                sources.append(row["source"])
        return sources

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        try:
            self._secure_wal_sidecars()
            self._conn.close()
        except Exception:
            pass


__all__ = ["KnowledgeStore"]
