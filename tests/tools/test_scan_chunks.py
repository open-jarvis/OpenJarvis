"""Tests for ScanChunksTool."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from openjarvis.connectors.store import KnowledgeStore
from openjarvis.core.registry import ToolRegistry
from openjarvis.tools.request_context import request_context


@pytest.fixture(autouse=True)
def _requester_context():
    with request_context(
        requester_id="rest:test",
        chat_id="rest:test",
        correlation_id="test-correlation",
    ):
        yield


@pytest.fixture()
def store(tmp_path: Path) -> KnowledgeStore:
    ks = KnowledgeStore(str(tmp_path / "test.db"))
    ks.store(
        "Met with Sequoia about Series A",
        source="granola",
        doc_type="document",
        metadata={"_openjarvis_namespace": "rest:test"},
    )
    ks.store(
        "Fundraising discussion with a16z",
        source="granola",
        doc_type="document",
        metadata={"_openjarvis_namespace": "rest:test"},
    )
    ks.store(
        "Weekly standup notes",
        source="granola",
        doc_type="document",
        metadata={"_openjarvis_namespace": "rest:test"},
    )
    ks.store(
        "Trip to Spain with family",
        source="imessage",
        doc_type="message",
        metadata={"_openjarvis_namespace": "rest:test"},
    )
    return ks


def _fake_engine() -> MagicMock:
    engine = MagicMock()
    engine.generate.return_value = {
        "content": "Found: Sequoia Series A discussion, a16z fundraising",
        "usage": {},
    }
    return engine


def test_missing_requester_identity_fails_closed(store: KnowledgeStore) -> None:
    from openjarvis.tools.scan_chunks import ScanChunksTool

    with request_context(requester_id=""):
        result = ScanChunksTool(
            store=store,
            engine=_fake_engine(),
            model="test",
        ).execute(question="Which VCs?")
    assert not result.success
    assert "requester identity" in result.content.lower()


def test_scan_excludes_another_namespace(store: KnowledgeStore) -> None:
    from openjarvis.tools.scan_chunks import ScanChunksTool

    store.store(
        "Secret Bob VC relationship",
        source="private",
        doc_type="document",
        metadata={"_openjarvis_namespace": "rest:bob"},
    )
    engine = _fake_engine()
    result = ScanChunksTool(
        store=store,
        engine=engine,
        model="test",
    ).execute(question="Which VCs?")
    assert result.success
    call_args = engine.generate.call_args
    messages = call_args[0][0] if call_args[0] else call_args[1].get("messages", [])
    assert "Bob" not in str(messages)


def test_scan_finds_semantic_matches(store: KnowledgeStore) -> None:
    from openjarvis.tools.scan_chunks import ScanChunksTool

    engine = _fake_engine()
    tool = ScanChunksTool(store=store, engine=engine, model="test")
    result = tool.execute(question="Which VCs have I spoken with?")
    assert result.success
    assert "Sequoia" in result.content or "Found" in result.content
    assert engine.generate.called


def test_scan_respects_source_filter(store: KnowledgeStore) -> None:
    from openjarvis.tools.scan_chunks import ScanChunksTool

    engine = _fake_engine()
    tool = ScanChunksTool(store=store, engine=engine, model="test")
    result = tool.execute(question="What trips?", source="imessage")
    assert result.success
    call_args = engine.generate.call_args
    messages = call_args[0][0] if call_args[0] else call_args[1].get("messages", [])
    all_content = str(messages)
    assert "Spain" in all_content


def test_scan_empty_store(tmp_path: Path) -> None:
    from openjarvis.tools.scan_chunks import ScanChunksTool

    ks = KnowledgeStore(str(tmp_path / "empty.db"))
    engine = _fake_engine()
    tool = ScanChunksTool(store=ks, engine=engine, model="test")
    result = tool.execute(question="Anything?")
    assert result.success
    assert "no chunks" in result.content.lower() or result.content == ""


def test_scan_rejects_unbounded_max_chunks(store: KnowledgeStore) -> None:
    from openjarvis.tools.scan_chunks import ScanChunksTool

    result = ScanChunksTool(
        store=store,
        engine=_fake_engine(),
        model="test",
    ).execute(question="Which VCs?", max_chunks=-1)
    assert not result.success
    assert "Invalid max_chunks" in result.content


def test_scan_excludes_tombstoned_rows(store: KnowledgeStore) -> None:
    import time

    from openjarvis.tools.scan_chunks import ScanChunksTool

    store._conn.execute(
        "UPDATE knowledge_chunks SET deleted_at = ? "
        "WHERE content = 'Met with Sequoia about Series A'",
        (time.time(),),
    )
    store._conn.commit()

    engine = _fake_engine()
    result = ScanChunksTool(
        store=store,
        engine=engine,
        model="test",
    ).execute(question="Which VCs?")
    assert result.success
    call_args = engine.generate.call_args
    messages = call_args[0][0] if call_args[0] else call_args[1].get("messages", [])
    assert "Sequoia" not in str(messages)


def test_registered() -> None:
    from openjarvis.tools.scan_chunks import ScanChunksTool

    ToolRegistry.register_value("scan_chunks", ScanChunksTool)
    assert ToolRegistry.contains("scan_chunks")
