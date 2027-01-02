"""Tests for KnowledgeStore.list_documents — per-document listing (not search)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openjarvis.connectors.store import KnowledgeStore


@pytest.fixture()
def ks(tmp_path: Path) -> KnowledgeStore:
    return KnowledgeStore(db_path=tmp_path / "docs.db")


def _add(
    ks: KnowledgeStore,
    *,
    content: str,
    source: str = "zepp_health",
    doc_type: str = "steps",
    doc_id: str | None = None,
    title: str = "",
    timestamp: str | None = None,
    chunk_index: int = 0,
) -> str:
    return ks.store(
        content=content,
        source=source,
        doc_type=doc_type,
        doc_id=doc_id,
        title=title,
        timestamp=timestamp,
        chunk_index=chunk_index,
    )


def test_returns_one_row_per_document(ks: KnowledgeStore) -> None:
    """Only the first chunk of each document is listed."""
    _add(ks, content="part-0", doc_id="d1", chunk_index=0)
    _add(ks, content="part-1", doc_id="d1", chunk_index=1)
    _add(ks, content="other", doc_id="d2", chunk_index=0)

    docs = ks.list_documents(source="zepp_health")

    assert {d["doc_id"] for d in docs} == {"d1", "d2"}
    assert len(docs) == 2


def test_scopes_by_source_and_doc_type(ks: KnowledgeStore) -> None:
    _add(ks, content="a", doc_id="s1", doc_type="steps")
    _add(ks, content="w", doc_id="w1", doc_type="workout")
    _add(ks, content="g", doc_id="g1", source="gmail", doc_type="email")

    steps = ks.list_documents(source="zepp_health", doc_type="steps")

    assert [d["doc_id"] for d in steps] == ["s1"]
    assert all(d["source"] == "zepp_health" for d in steps)


def test_decodes_json_content(ks: KnowledgeStore) -> None:
    payload = {"date": "2026-01-01", "steps": 1234}
    _add(ks, content=json.dumps(payload), doc_id="s1", doc_type="steps")

    by_type = ks.list_documents(source="zepp_health", doc_type="steps")
    assert by_type[0]["content"] == payload

    # Decoding must not depend on the doc_type filter: the desktop UI lists
    # every type in a single call.
    all_docs = ks.list_documents(source="zepp_health")
    assert all_docs[0]["content"] == payload


def test_newest_first_and_timestamp_range(ks: KnowledgeStore) -> None:
    _add(ks, content="x", doc_id="old", timestamp="2026-01-01T00:00:00+00:00")
    _add(ks, content="y", doc_id="mid", timestamp="2026-02-01T00:00:00+00:00")
    _add(ks, content="z", doc_id="new", timestamp="2026-03-01T00:00:00+00:00")

    docs = ks.list_documents(source="zepp_health")
    assert [d["doc_id"] for d in docs] == ["new", "mid", "old"]

    ranged = ks.list_documents(
        source="zepp_health",
        since="2026-01-15T00:00:00+00:00",
        until="2026-02-15T00:00:00+00:00",
    )
    assert [d["doc_id"] for d in ranged] == ["mid"]


def test_limit_and_offset(ks: KnowledgeStore) -> None:
    for i in range(5):
        _add(
            ks,
            content=str(i),
            doc_id=f"z{i}",
            timestamp=f"2026-01-0{i + 1}T00:00:00+00:00",
        )

    first = ks.list_documents(source="zepp_health", limit=2)
    second = ks.list_documents(source="zepp_health", limit=2, offset=2)

    assert len(first) == 2
    assert len(second) == 2
    assert {d["doc_id"] for d in first}.isdisjoint({d["doc_id"] for d in second})


def test_excludes_other_sources(ks: KnowledgeStore) -> None:
    _add(ks, content="other", source="imessage", doc_id="m1")

    assert ks.list_documents(source="zepp_health") == []
