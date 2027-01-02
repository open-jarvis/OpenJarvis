"""Tests for GET /v1/connectors/{id}/documents."""

from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    try:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
    except ImportError:
        pytest.skip("fastapi not installed")

    # The endpoint opens KnowledgeStore() with its default path, which is
    # DEFAULT_CONFIG_DIR / "knowledge.db". Point that at the test tmpdir so
    # the fixture-seeded rows are the ones the router reads back.
    monkeypatch.setattr("openjarvis.core.config.DEFAULT_CONFIG_DIR", tmp_path)

    from openjarvis.connectors.store import KnowledgeStore

    with KnowledgeStore() as store:
        store.store(
            content=json.dumps(
                {
                    "activity_type": "Running",
                    "duration_seconds": 1800,
                    "total_distance": 5.2,
                    "total_energy_burned": 320,
                }
            ),
            source="zepp_health",
            doc_type="workout",
            doc_id="zepp_health-workout-abc",
            title="Running -- 5.2 km -- 30m (Zepp)",
            timestamp="2026-03-01T07:00:00+00:00",
        )
        store.store(
            content=json.dumps({"date": "2026-03-02", "steps": 9123}),
            source="zepp_health",
            doc_type="steps",
            doc_id="zepp_health-steps-2026-03-02",
            timestamp="2026-03-02T00:00:00+00:00",
        )
        store.store(
            content="unrelated",
            source="gmail",
            doc_type="email",
            doc_id="gmail-1",
            timestamp="2026-03-02T00:00:00+00:00",
        )

    from openjarvis.server.connectors_router import create_connectors_router

    _app = FastAPI()
    _app.include_router(create_connectors_router())
    return TestClient(_app)


def test_lists_documents_for_connector_source(app) -> None:
    resp = app.get("/v1/connectors/zepp_health/documents")
    assert resp.status_code == 200

    data = resp.json()
    assert data["connector_id"] == "zepp_health"
    assert data["sources"] == ["zepp_health"]

    docs = data["documents"]
    assert len(docs) == 2
    # Newest first, and never any rows from another source.
    assert [d["doc_id"] for d in docs] == [
        "zepp_health-steps-2026-03-02",
        "zepp_health-workout-abc",
    ]
    assert all(d["source"] == "zepp_health" for d in docs)


def test_decodes_structured_content(app) -> None:
    resp = app.get(
        "/v1/connectors/zepp_health/documents", params={"doc_type": "workout"}
    )
    assert resp.status_code == 200

    docs = resp.json()["documents"]
    assert len(docs) == 1
    assert docs[0]["content"]["activity_type"] == "Running"
    assert docs[0]["content"]["total_distance"] == 5.2


def test_doc_type_filter(app) -> None:
    resp = app.get(
        "/v1/connectors/zepp_health/documents", params={"doc_type": "steps"}
    )
    assert resp.status_code == 200
    docs = resp.json()["documents"]
    assert [d["doc_type"] for d in docs] == ["steps"]


def test_unknown_connector_returns_404(app) -> None:
    resp = app.get("/v1/connectors/nonexistent/documents")
    assert resp.status_code == 404


def test_limit_is_honoured(app) -> None:
    resp = app.get("/v1/connectors/zepp_health/documents", params={"limit": 1})
    assert resp.status_code == 200
    assert len(resp.json()["documents"]) == 1
