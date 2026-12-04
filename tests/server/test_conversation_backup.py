"""Server copy of the web UI's conversation list."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from openjarvis.server import conversation_backup as cb


def _store(n: int) -> dict:
    convs = {
        f"c{i}": {"id": f"c{i}", "title": f"Discussion {i}", "messages": []}
        for i in range(n)
    }
    return {"version": 1, "conversations": convs, "activeId": None}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "_backup_dir", tmp_path / "discussions")
    app = FastAPI()
    app.include_router(cb.router)
    return TestClient(app)


def test_round_trip(client):
    assert client.get("/v1/conversations/backup").status_code == 404
    r = client.post("/v1/conversations/backup", json=_store(3))
    assert r.json() == {"saved": True, "conversations": 3}
    assert len(client.get("/v1/conversations/backup").json()["conversations"]) == 3


def test_emptied_list_does_not_erase_the_backup(client):
    client.post("/v1/conversations/backup", json=_store(5))
    client.post("/v1/conversations/backup", json=_store(0))
    assert len(client.get("/v1/conversations/backup").json()["conversations"]) == 5


def test_two_windows_merge_and_newest_version_wins(client):
    a = _store(0)
    a["conversations"] = {
        "x": {"id": "x", "title": "ancien", "updatedAt": 1, "messages": []},
        "only_a": {"id": "only_a", "title": "A", "updatedAt": 1, "messages": []},
    }
    b = _store(0)
    b["conversations"] = {
        "x": {"id": "x", "title": "récent", "updatedAt": 5, "messages": []},
        "only_b": {"id": "only_b", "title": "B", "updatedAt": 1, "messages": []},
    }
    client.post("/v1/conversations/backup", json=b)
    client.post("/v1/conversations/backup", json=a)  # older window posts last
    convs = client.get("/v1/conversations/backup").json()["conversations"]
    assert set(convs) == {"x", "only_a", "only_b"}
    assert convs["x"]["title"] == "récent"


def test_rejects_anything_but_a_conversation_list(client):
    assert client.post("/v1/conversations/backup", json={"x": 1}).status_code == 400
    assert client.post("/v1/conversations/backup", content=b"nope").status_code == 400


def test_history_keeps_one_file_per_day_and_prunes(tmp_path, monkeypatch):
    monkeypatch.setattr(cb, "_backup_dir", tmp_path)
    start = datetime(2026, 1, 1)
    for day in range(cb.KEEP_DAYS + 5):
        cb.save_backup(_store(1), now=start + timedelta(days=day))
        cb.save_backup(_store(2), now=start + timedelta(days=day))
    files = sorted((tmp_path / "historique").glob("*.json"))
    assert len(files) == cb.KEEP_DAYS
    assert files[0].name == "2026-01-06.json"
