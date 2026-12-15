"""ABC for memory / retrieval backends.

Phase 2 will provide concrete implementations (SQLite/FTS5, FAISS,
ColBERTv2, BM25, Hybrid).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

#: Informational hint for backends that prefer the native Rust implementation
#: but provide a supported Python/SQLite fallback.
RUST_MISSING_HINT = (
    "Native `openjarvis_rust` memory acceleration is unavailable; "
    "the SQLite fallback remains available."
)


class MemoryBackendUnavailable(RuntimeError):
    """Raised when no usable memory backend can be constructed.

    The missing Rust extension alone is not a backend failure: SQLite memory
    provides the supported fallback. This exception is for a genuinely broken
    or unavailable backend configuration.
    """

    def __init__(self, message: str = RUST_MISSING_HINT) -> None:
        super().__init__(message)


@dataclass(slots=True)
class RetrievalResult:
    """A single result returned by a memory backend query."""

    content: str
    score: float = 0.0
    source: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)


class MemoryBackend(ABC):
    """Base class for all memory / retrieval backends.

    Subclasses must be registered via
    ``@MemoryRegistry.register("name")`` to become discoverable.
    """

    backend_id: str

    @abstractmethod
    def store(
        self,
        content: str,
        *,
        source: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Persist *content* and return a unique document id."""

    @abstractmethod
    def retrieve(
        self,
        query: str,
        *,
        top_k: int = 5,
        **kwargs: Any,
    ) -> List[RetrievalResult]:
        """Search for *query* and return the top-k results."""

    @abstractmethod
    def delete(self, doc_id: str) -> bool:
        """Delete a document by id. Return ``True`` if it existed."""

    @abstractmethod
    def clear(self) -> None:
        """Remove all stored documents."""


__all__ = [
    "RUST_MISSING_HINT",
    "MemoryBackend",
    "MemoryBackendUnavailable",
    "RetrievalResult",
]
