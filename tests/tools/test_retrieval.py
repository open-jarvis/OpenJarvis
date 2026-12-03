"""Tests for the retrieval tool."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from openjarvis.tools.retrieval import RetrievalTool
from openjarvis.tools.storage._stubs import MemoryBackend, RetrievalResult


class _FakeBackend(MemoryBackend):
    """In-memory fake backend for testing."""

    backend_id = "fake"

    def __init__(self, results: Optional[List[RetrievalResult]] = None) -> None:
        self._results = results or []

    def store(
        self,
        content: str,
        *,
        source: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        return "fake-id"

    def retrieve(
        self,
        query: str,
        *,
        top_k: int = 5,
        **kwargs: Any,
    ) -> List[RetrievalResult]:
        return self._results[:top_k]

    def delete(self, doc_id: str) -> bool:
        return False

    def clear(self) -> None:
        self._results.clear()


class _ErrorBackend(_FakeBackend):
    def retrieve(
        self,
        query: str,
        *,
        top_k: int = 5,
        **kwargs: Any,
    ) -> List[RetrievalResult]:
        raise RuntimeError("backend error")


class TestRetrievalTool:
    def test_spec(self):
        tool = RetrievalTool()
        assert tool.spec.name == "retrieval"
        assert tool.spec.category == "memory"

    def test_no_backend(self):
        tool = RetrievalTool()
        result = tool.execute(query="test")
        assert result.success is False
        assert "No memory backend" in result.content

    def test_empty_query(self):
        tool = RetrievalTool(backend=_FakeBackend())
        result = tool.execute(query="")
        assert result.success is False

    def test_no_results(self):
        tool = RetrievalTool(backend=_FakeBackend())
        result = tool.execute(query="test")
        assert result.success is True
        assert "No relevant results" in result.content

    def test_with_results(self):
        results = [
            RetrievalResult(content="Answer 1", score=0.9, source="doc.md"),
            RetrievalResult(content="Answer 2", score=0.8, source="other.md"),
        ]
        tool = RetrievalTool(backend=_FakeBackend(results))
        result = tool.execute(query="test")
        assert result.success is True
        assert "Answer 1" in result.content
        assert "[Source: doc.md]" in result.content
        assert result.metadata["num_results"] == 2

    def test_top_k_override(self):
        results = [
            RetrievalResult(content="A", score=0.9),
            RetrievalResult(content="B", score=0.8),
            RetrievalResult(content="C", score=0.7),
        ]
        tool = RetrievalTool(backend=_FakeBackend(results), top_k=10)
        result = tool.execute(query="test", top_k=1)
        assert result.success is True
        assert "A" in result.content

    def test_backend_error(self):
        tool = RetrievalTool(backend=_ErrorBackend())
        result = tool.execute(query="test")
        assert result.success is False
        assert "Retrieval error" in result.content

    def test_openai_function(self):
        tool = RetrievalTool()
        fn = tool.to_openai_function()
        assert fn["function"]["name"] == "retrieval"


def test_retrieval_caps_dedupes_and_shortens() -> None:
    from openjarvis.tools.retrieval import MAX_RESULT_CHARS, MAX_TOP_K

    dup = RetrievalResult(content="contenu en double", source="C:/a/copie.md")
    results = [
        dup,
        RetrievalResult(content="contenu en double", source="C:/b/original.md"),
        RetrievalResult(content="x" * (MAX_RESULT_CHARS * 3), source="C:/c/long.md"),
    ] + [RetrievalResult(content=f"doc {i}", source=f"d{i}.md") for i in range(20)]
    tool = RetrievalTool(backend=_FakeBackend(results))

    out = tool.execute(query="q", top_k=50)

    assert out.metadata["num_results"] == MAX_TOP_K
    assert out.content.count("contenu en double") == 1
    # Full path kept so the model can open the document with file_read.
    assert "[Source: C:/a/copie.md]" in out.content
    assert "x" * (MAX_RESULT_CHARS + 1) not in out.content


def test_retrieval_bad_top_k_falls_back_to_default() -> None:
    results = [RetrievalResult(content=f"doc {i}") for i in range(10)]
    tool = RetrievalTool(backend=_FakeBackend(results))
    out = tool.execute(query="q", top_k="beaucoup")
    assert out.metadata["num_results"] == 3
