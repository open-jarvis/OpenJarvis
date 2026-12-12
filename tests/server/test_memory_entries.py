"""Listing, overriding and deleting individual memories over the API."""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from openjarvis.server.api_routes import include_all_routes  # noqa: E402


@pytest.fixture
def client(tmp_path):
    from openjarvis.tools.storage.sqlite import SQLiteMemory

    try:
        backend = SQLiteMemory(tmp_path / "memory.db")
    except Exception as exc:  # native extension missing in this venv
        pytest.skip(f"SQLite memory backend unavailable: {exc}")
    app = FastAPI()
    include_all_routes(app)
    app.state.memory_backend = backend
    return TestClient(app), backend


def test_lists_entries_newest_first(client):
    api, backend = client
    backend.store("mom: someone@example.com")
    backend.store('favorite song = "E.T"', source="chat", metadata={"k": 1})
    entries = api.get("/v1/memory/entries").json()["entries"]
    assert [e["content"] for e in entries] == [
        'favorite song = "E.T"',
        "mom: someone@example.com",
    ]
    assert entries[0]["source"] == "chat"
    assert entries[0]["metadata"] == {"k": 1}
    assert entries[0]["created_at"] > 1_700_000_000  # unix seconds


def test_list_filters_by_text(client):
    api, backend = client
    backend.store("mom: someone@example.com")
    backend.store("favorite song = E.T")
    entries = api.get("/v1/memory/entries", params={"query": "SONG"}).json()
    assert [e["content"] for e in entries["entries"]] == ["favorite song = E.T"]


def test_override_replaces_content_and_keeps_source(client):
    api, backend = client
    doc_id = backend.store("favorite song = E.T", source="chat", metadata={"k": 1})
    resp = api.put(
        f"/v1/memory/entries/{doc_id}", json={"content": "favorite song = Roar"}
    )
    assert resp.status_code == 200
    entry = resp.json()
    assert entry["content"] == "favorite song = Roar"
    assert entry["source"] == "chat" and entry["metadata"] == {"k": 1}
    contents = [e["content"] for e in api.get("/v1/memory/entries").json()["entries"]]
    assert contents == ["favorite song = Roar"]
    # Recall sees the new text, not the old one.
    assert [r.content for r in backend.retrieve("Roar")] == ["favorite song = Roar"]
    assert backend.retrieve("E.T") == []


def test_override_rejects_empty_text(client):
    api, backend = client
    doc_id = backend.store("favorite song = E.T")
    assert (
        api.put(f"/v1/memory/entries/{doc_id}", json={"content": "  "}).status_code
        == 422
    )


def test_delete_removes_entry(client):
    api, backend = client
    doc_id = backend.store("mom: someone@example.com")
    assert api.delete(f"/v1/memory/entries/{doc_id}").status_code == 200
    assert api.get("/v1/memory/entries").json()["entries"] == []
    assert backend.count() == 0


def test_unknown_entry_is_404(client):
    api, _ = client
    assert api.delete("/v1/memory/entries/nope").status_code == 404
    assert api.put("/v1/memory/entries/nope", json={"content": "x"}).status_code == 404
