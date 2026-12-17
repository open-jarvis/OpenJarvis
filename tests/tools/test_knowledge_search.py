"""Tests for the knowledge_search tool."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

from openjarvis.connectors.store import KnowledgeStore
from openjarvis.core.registry import ToolRegistry
from openjarvis.tools.knowledge_search import KnowledgeSearchTool
from openjarvis.tools.request_context import request_context


@pytest.fixture(autouse=True)
def _requester_context():
    with request_context(
        requester_id="rest:local",
        chat_id="rest:rest:local",
        correlation_id="test-correlation",
    ):
        yield


# ---------------------------------------------------------------------------
# Fixture
# ---------------------------------------------------------------------------


@pytest.fixture()
def store(tmp_path):
    """Return a KnowledgeStore pre-loaded with 3 diverse items."""
    s = KnowledgeStore(db_path=tmp_path / "test_knowledge.db")

    # Item 1 — gmail email from alice
    s.store(
        "Meeting about Kubernetes migration scheduled for next Tuesday.",
        source="gmail",
        doc_type="email",
        title="Re: K8s migration",
        author="alice@example.com",
        url="https://mail.google.com/mail/u/0/#inbox/abc123",
        timestamp="2026-01-15T10:00:00Z",
        metadata={"_openjarvis_namespace": "rest:local"},
    )

    # Item 2 — slack message from bob
    s.store(
        "Discussion about K8s costs — we should consider spot instances.",
        source="slack",
        doc_type="message",
        title="#infrastructure",
        author="bob@example.com",
        url="slack://thread/def456",
        timestamp="2026-01-20T14:30:00Z",
        metadata={"_openjarvis_namespace": "rest:local"},
    )

    # Item 3 — obsidian document from sarah
    s.store(
        "Research notes on large language model fine-tuning strategies.",
        source="obsidian",
        doc_type="document",
        title="LLM Fine-tuning Notes",
        author="sarah@example.com",
        url="obsidian://vault/llm-notes",
        timestamp="2026-02-01T09:00:00Z",
        metadata={"_openjarvis_namespace": "rest:local"},
    )

    yield s
    s.close()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestKnowledgeSearchTool:
    def test_missing_requester_identity_fails_closed(self, store):
        from openjarvis.tools.request_context import request_context

        with request_context(requester_id=""):
            result = KnowledgeSearchTool(store=store).execute(
                query="Kubernetes",
            )
        assert result.success is False
        assert "requester identity" in result.content.lower()

    def test_basic_search(self, store):
        """Search finds the matching document from the 3-item store."""
        tool = KnowledgeSearchTool(store=store)
        result = tool.execute(query="Kubernetes migration")
        assert result.success is True
        assert "Kubernetes" in result.content
        assert result.metadata["num_results"] >= 1

    def test_filter_by_source(self, store):
        """source filter restricts results to gmail only."""
        tool = KnowledgeSearchTool(store=store)
        result = tool.execute(query="Kubernetes", source="gmail")
        assert result.success is True
        assert "gmail" in result.content
        # Every returned result must come from gmail
        assert "slack" not in result.content

    def test_filter_by_author(self, store):
        """author filter restricts results to sarah only."""
        tool = KnowledgeSearchTool(store=store)
        # Use "language model" — FTS5 does not tokenise hyphenated terms like
        # "fine-tuning" as a single token, so we search for a phrase that works.
        result = tool.execute(query="language model", author="sarah@example.com")
        assert result.success is True
        assert "sarah@example.com" in result.content
        assert result.metadata["num_results"] >= 1

    def test_no_results(self, store):
        """Query matching nothing returns success=True with 'No relevant results'."""
        tool = KnowledgeSearchTool(store=store)
        result = tool.execute(query="zzz_nonexistent_xyzzy_12345")
        assert result.success is True
        assert "No relevant results" in result.content
        assert result.metadata["num_results"] == 0

    def test_empty_query(self, store):
        """Empty query string returns success=False."""
        tool = KnowledgeSearchTool(store=store)
        result = tool.execute(query="")
        assert result.success is False
        assert "No query provided" in result.content

    def test_no_store_falls_back_to_default_store(self, tmp_path, monkeypatch):
        """Built with no arguments, the tool searches the default store.

        The server, ``jarvis ask`` and the SDK instantiate registry tools
        without arguments, while Data Sources and uploads write to the
        default ``KnowledgeStore()``. The tool used to answer "No knowledge
        store configured." although the documents were there.
        """
        monkeypatch.setattr("openjarvis.core.config.DEFAULT_CONFIG_DIR", tmp_path)
        with KnowledgeStore() as default:
            default.store(
                "Quarterly budget review for the Phoenix project.",
                source="upload",
                doc_type="document",
                title="Phoenix budget",
                metadata={"_openjarvis_namespace": "rest:local"},
            )

        tool = KnowledgeSearchTool()
        result = tool.execute(query="Phoenix")
        assert result.success is True
        assert "Phoenix" in result.content

    def test_default_store_unavailable(self, monkeypatch):
        """If the default store cannot be opened, the tool says so."""

        def boom(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr("openjarvis.tools.knowledge_search.KnowledgeStore", boom)
        tool = KnowledgeSearchTool()
        result = tool.execute(query="kubernetes")
        assert result.success is False
        assert "No knowledge store configured" in result.content

    def test_filter_empty_string_parameters_ignored(self, store):
        """Empty or whitespace strings in filter parameters are ignored."""
        tool = KnowledgeSearchTool(store=store)
        result = tool.execute(
            query="Kubernetes migration",
            source="",
            doc_type="   ",
            author="",
            since="",
            until=" ",
        )
        assert result.success is True
        assert "Kubernetes migration" in result.content
        assert result.metadata["num_results"] >= 1

    def test_top_k_none_or_invalid_handled_gracefully(self, store):
        """top_k as None, empty string, or invalid falls back to default safely."""
        tool = KnowledgeSearchTool(store=store)
        for bad_top_k in (None, "", "invalid", -5, 0, float("inf")):
            result = tool.execute(query="Kubernetes", top_k=bad_top_k)
            assert result.success is True
            assert result.metadata["num_results"] >= 1

    def test_top_k_is_capped(self, store):
        tool = KnowledgeSearchTool(store=store)
        result = tool.execute(query="Kubernetes", top_k=10**9)
        assert result.success is True
        assert result.metadata["num_results"] <= 50

    @pytest.mark.parametrize(
        ("name", "value"),
        (
            ("source", 42),
            ("doc_type", ["email"]),
            ("author", True),
            ("since", ["2026-01-01"]),
            ("until", {"date": "2026-02-01"}),
        ),
    )
    def test_non_string_filter_returns_failure(self, store, name, value):
        tool = KnowledgeSearchTool(store=store)
        result = tool.execute(query="Kubernetes", **{name: value})
        assert result.success is False
        assert f"Invalid {name} filter" in result.content

    def test_missing_fts_table_surfaces_database_error(self, store):
        tool = KnowledgeSearchTool(store=store)
        store._conn.execute("DROP TABLE knowledge_fts")

        result = tool.execute(query="Kubernetes")
        assert result.success is False
        assert "no such table: knowledge_fts" in result.content

    def test_retrieval_failure_surfaces_error_tool_result(self, monkeypatch, store):
        """Exceptions raised during retrieval return a failed ToolResult."""
        tool = KnowledgeSearchTool(store=store)

        def _boom(*args, **kwargs):
            raise RuntimeError("database corrupted")

        monkeypatch.setattr(store, "retrieve", _boom)
        result = tool.execute(query="Kubernetes")
        assert result.success is False
        assert "Knowledge search failed: database corrupted" in result.content

    def test_spec_has_filter_params(self):
        """ToolSpec.parameters includes all required and optional filter fields."""
        tool = KnowledgeSearchTool()
        props = tool.spec.parameters.get("properties", {})
        for field in ("query", "source", "doc_type", "author", "since", "top_k"):
            assert field in props, f"Missing parameter: {field}"
        assert "query" in tool.spec.parameters.get("required", [])
        assert tool.spec.category == "knowledge"

    def test_registry(self):
        """ToolRegistry contains 'knowledge_search' after module import.

        The autouse ``_clean_registries`` fixture clears all registries before
        each test.  Since the module is already cached in ``sys.modules`` a
        plain import won't re-execute the ``@ToolRegistry.register`` decorator,
        so we explicitly reload the module.
        """
        mod_name = "openjarvis.tools.knowledge_search"
        if mod_name in sys.modules:
            importlib.reload(sys.modules[mod_name])
        else:
            importlib.import_module(mod_name)

        assert ToolRegistry.contains("knowledge_search")


def test_tool_uses_two_stage_retriever(tmp_path: Path) -> None:
    """KnowledgeSearchTool delegates to TwoStageRetriever when supplied."""
    from openjarvis.connectors.retriever import TwoStageRetriever

    store = KnowledgeStore(db_path=str(tmp_path / "ts_test.db"))
    store.store(
        content="Deep learning research paper",
        source="gdrive",
        doc_type="document",
        metadata={"_openjarvis_namespace": "rest:local"},
    )
    retriever = TwoStageRetriever(store=store)
    tool = KnowledgeSearchTool(store=store, retriever=retriever)
    result = tool.execute(query="deep learning")
    assert result.success
    assert result.metadata["num_results"] > 0
