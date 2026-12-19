"""Hybrid memory backend — Reciprocal Rank Fusion of two retrievers."""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional

from openjarvis.core.events import EventType, get_event_bus
from openjarvis.core.registry import MemoryRegistry
from openjarvis.tools.storage._stubs import MemoryBackend, RetrievalResult

logger = logging.getLogger(__name__)


def reciprocal_rank_fusion(
    ranked_lists: List[List[RetrievalResult]],
    *,
    k: int = 60,
    weights: Optional[List[float]] = None,
) -> List[RetrievalResult]:
    """Fuse multiple ranked result lists using RRF.

    ``RRF_score(d) = sum(weight_i / (k + rank_i(d)))``

    Parameters
    ----------
    ranked_lists:
        Each inner list is a ranked sequence of results (best first).
    k:
        RRF constant (default 60).
    weights:
        Per-list weight (defaults to equal weighting).

    Returns
    -------
    Merged list sorted by fused score, descending.
    """
    if weights is None:
        weights = [1.0] * len(ranked_lists)

    # Map content -> (fused_score, best_result)
    scores: Dict[str, float] = {}
    best_result: Dict[str, RetrievalResult] = {}

    for weight, results in zip(weights, ranked_lists):
        for rank, result in enumerate(results):
            key = result.content
            rrf = weight / (k + rank + 1)
            scores[key] = scores.get(key, 0.0) + rrf

            # Keep the result with the highest original score
            if key not in best_result:
                best_result[key] = result

    # Build fused results
    fused = []
    for content_key, fused_score in sorted(
        scores.items(), key=lambda x: x[1], reverse=True
    ):
        original = best_result[content_key]
        fused.append(
            RetrievalResult(
                content=original.content,
                score=fused_score,
                source=original.source,
                metadata=original.metadata,
            )
        )

    return fused


@MemoryRegistry.register("hybrid")
class HybridMemory(MemoryBackend):
    """Fuses a sparse and a dense retriever via RRF.

    Stores documents in both sub-backends and merges retrieval
    results using Reciprocal Rank Fusion.
    """

    backend_id: str = "hybrid"

    def __init__(
        self,
        *,
        sparse: Optional[MemoryBackend] = None,
        dense: Optional[MemoryBackend] = None,
        db_path: str | Path = "",
        k: int = 60,
        sparse_weight: float = 1.0,
        dense_weight: float = 1.0,
    ) -> None:
        if sparse is None:
            from openjarvis.tools.storage.sqlite import SQLiteMemory

            sparse = SQLiteMemory(db_path=db_path)
        if dense is None:
            from openjarvis.tools.storage.dense import DenseMemory

            dense = DenseMemory()

        self._sparse = sparse
        self._dense = dense
        resolved_db = str(db_path or getattr(sparse, "_db_path", "") or "")
        self._db_path = resolved_db
        self._cache_path = (
            Path(f"{resolved_db}.vectors.sqlite")
            if resolved_db and resolved_db != ":memory:"
            else None
        )
        self._hydrated = False
        self._k = k
        self._weights = [sparse_weight, dense_weight]
        # Track doc IDs across both backends
        self._id_map: Dict[str, str] = {}

    def _open_cache(self) -> Optional[sqlite3.Connection]:
        if self._cache_path is None:
            return None
        self._cache_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._cache_path))
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS dense_docs (
                doc_id   TEXT PRIMARY KEY,
                content  TEXT NOT NULL,
                source   TEXT NOT NULL DEFAULT '',
                metadata TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        return conn

    def _cache_upsert(
        self,
        doc_id: str,
        content: str,
        source: str,
        metadata: Optional[Dict[str, Any]],
    ) -> None:
        conn = self._open_cache()
        if conn is None:
            return
        try:
            with conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO dense_docs
                        (doc_id, content, source, metadata)
                    VALUES (?, ?, ?, ?)
                    """,
                    (doc_id, content, source, json.dumps(metadata or {})),
                )
        finally:
            conn.close()

    def _cache_delete(self, doc_id: str) -> None:
        conn = self._open_cache()
        if conn is None:
            return
        try:
            with conn:
                conn.execute("DELETE FROM dense_docs WHERE doc_id = ?", (doc_id,))
        finally:
            conn.close()

    def _cache_delete_source(self, source: str) -> List[str]:
        conn = self._open_cache()
        if conn is None:
            return []
        try:
            with conn:
                rows = conn.execute(
                    "SELECT doc_id FROM dense_docs WHERE source = ?", (source,)
                ).fetchall()
                conn.execute("DELETE FROM dense_docs WHERE source = ?", (source,))
            return [r[0] for r in rows]
        finally:
            conn.close()

    def _cache_clear(self) -> None:
        conn = self._open_cache()
        if conn is None:
            return
        try:
            with conn:
                conn.execute("DELETE FROM dense_docs")
        finally:
            conn.close()

    def _ensure_dense_hydrated(self) -> None:
        if self._hydrated or self._cache_path is None or not self._cache_path.exists():
            self._hydrated = True
            return
        self._hydrated = True
        dense_count = getattr(self._dense, "count", None)
        if callable(dense_count) and dense_count() > 0:
            return
        conn = self._open_cache()
        if conn is None:
            return
        try:
            rows = conn.execute(
                "SELECT doc_id, content, source, metadata FROM dense_docs"
            ).fetchall()
        finally:
            conn.close()
        for sparse_id, content, source, meta_json in rows:
            try:
                meta = json.loads(meta_json) if meta_json else {}
            except (json.JSONDecodeError, TypeError):
                meta = {}
            try:
                dense_id = self._dense.store(content, source=source, metadata=meta)
                self._id_map[sparse_id] = dense_id
            except Exception as exc:
                logger.debug("Dense hydration skipped (embedder unavailable): %s", exc)
                break

    def store(
        self,
        content: str,
        *,
        source: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Store in both sub-backends (falling back to sparse if embedder is down)."""
        # Store in sparse first to get the id
        sparse_id = self._sparse.store(
            content,
            source=source,
            metadata=metadata,
        )
        self._cache_upsert(sparse_id, content, source, metadata)
        # Store in dense — fall back gracefully if the embedder is offline
        try:
            dense_id = self._dense.store(
                content,
                source=source,
                metadata=metadata,
            )
            self._id_map[sparse_id] = dense_id
        except Exception as exc:
            logger.debug("Dense store failed; keeping sparse entry only: %s", exc)

        bus = get_event_bus()
        bus.publish(
            EventType.MEMORY_STORE,
            {
                "backend": self.backend_id,
                "doc_id": sparse_id,
                "source": source,
            },
        )
        return sparse_id

    def replace_source(
        self,
        source: str,
        documents: List[tuple[str, Optional[Dict[str, Any]]]],
    ) -> List[str]:
        """Replace all documents for *source* across sparse, dense, and cache."""
        removed_sparse_ids = self._cache_delete_source(source)
        for sparse_id in removed_sparse_ids:
            dense_id = self._id_map.pop(sparse_id, None)
            if dense_id is not None:
                self._dense.delete(dense_id)

        replace_fn = getattr(self._sparse, "replace_source", None)
        if callable(replace_fn):
            sparse_ids = replace_fn(source, documents)
        else:
            sparse_ids = [
                self._sparse.store(content, source=source, metadata=meta)
                for content, meta in documents
            ]

        for sparse_id, (content, meta) in zip(sparse_ids, documents):
            self._cache_upsert(sparse_id, content, source, meta)
            try:
                dense_id = self._dense.store(content, source=source, metadata=meta)
                self._id_map[sparse_id] = dense_id
            except Exception as exc:
                logger.debug("Dense store failed during replace_source: %s", exc)
        return sparse_ids

    def retrieve(
        self,
        query: str,
        *,
        top_k: int = 5,
        **kwargs: Any,
    ) -> List[RetrievalResult]:
        """Retrieve from both backends and fuse with RRF (sparse fallback on error)."""
        # Over-fetch for better fusion
        fetch_k = top_k * 3
        self._ensure_dense_hydrated()

        sparse_results = self._sparse.retrieve(
            query,
            top_k=fetch_k,
        )
        try:
            dense_results = self._dense.retrieve(
                query,
                top_k=fetch_k,
            )
        except Exception as exc:
            logger.debug("Dense retrieval failed; falling back to sparse: %s", exc)
            dense_results = []

        fused = reciprocal_rank_fusion(
            [sparse_results, dense_results],
            k=self._k,
            weights=self._weights,
        )

        bus = get_event_bus()
        bus.publish(
            EventType.MEMORY_RETRIEVE,
            {
                "backend": self.backend_id,
                "query": query,
                "num_results": min(len(fused), top_k),
            },
        )

        return fused[:top_k]

    def delete(self, doc_id: str) -> bool:
        """Delete from both sub-backends."""
        self._cache_delete(doc_id)
        sparse_ok = self._sparse.delete(doc_id)
        dense_id = self._id_map.pop(doc_id, None)
        dense_ok = False
        if dense_id is not None:
            dense_ok = self._dense.delete(dense_id)
        return sparse_ok or dense_ok

    def clear(self) -> None:
        """Clear both sub-backends."""
        self._cache_clear()
        self._sparse.clear()
        self._dense.clear()
        self._id_map.clear()

    def count(self) -> int:
        """Return document count from the persistent sparse backend."""
        sparse_count = getattr(self._sparse, "count", None)
        if callable(sparse_count):
            return int(sparse_count())
        return len(self._id_map)

    def close(self) -> None:
        """Close underlying sub-backends if they expose ``close()``."""
        for backend in (self._sparse, self._dense):
            close_fn = getattr(backend, "close", None)
            if callable(close_fn):
                close_fn()


__all__ = ["HybridMemory", "reciprocal_rank_fusion"]
