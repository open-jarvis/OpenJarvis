"""Reading and overriding the persona memory files (SOUL / MEMORY / USER)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from openjarvis.core.config import MemoryFilesConfig, SystemPromptConfig  # noqa: E402
from openjarvis.server.api_routes import include_all_routes  # noqa: E402


@pytest.fixture
def setup(tmp_path):
    (tmp_path / "SOUL.md").write_text("You are Jarvis.", encoding="utf-8")
    app = FastAPI()
    include_all_routes(app)
    app.state.config = SimpleNamespace(
        memory_files=MemoryFilesConfig(
            soul_path=str(tmp_path / "SOUL.md"),
            memory_path=str(tmp_path / "MEMORY.md"),
            user_path=str(tmp_path / "USER.md"),
        ),
        system_prompt=SystemPromptConfig(),
    )
    return TestClient(app), tmp_path


def test_lists_the_three_files(setup):
    api, _ = setup
    files = {f["name"]: f for f in api.get("/v1/memory/files").json()["files"]}
    assert list(files) == ["soul", "memory", "user"]
    assert files["soul"]["content"] == "You are Jarvis."
    assert files["soul"]["exists"] is True
    assert files["user"] == {**files["user"], "content": "", "exists": False}
    assert files["memory"]["max_chars"] == SystemPromptConfig().memory_max_chars
    assert files["soul"]["label"] == "Persona"


def test_override_writes_the_file(setup):
    api, tmp_path = setup
    resp = api.put("/v1/memory/files/user", json={"content": "Name: Nikos\n"})
    assert resp.status_code == 200
    assert resp.json()["content"] == "Name: Nikos\n"
    assert (tmp_path / "USER.md").read_text(encoding="utf-8") == "Name: Nikos\n"


def test_clearing_a_file_empties_it(setup):
    api, tmp_path = setup
    assert api.put("/v1/memory/files/soul", json={"content": ""}).status_code == 200
    assert (tmp_path / "SOUL.md").read_text(encoding="utf-8") == ""


def test_unknown_file_is_404(setup):
    api, _ = setup
    assert (
        api.put("/v1/memory/files/../../etc", json={"content": "x"}).status_code == 404
    )
    assert api.put("/v1/memory/files/secrets", json={"content": "x"}).status_code == 404


def test_persona_opt_out_has_no_files(setup):
    api, _ = setup
    api.app.state.config.memory_files = MemoryFilesConfig(persona_name="none")
    assert api.get("/v1/memory/files").json()["files"] == []
    assert api.put("/v1/memory/files/soul", json={"content": "x"}).status_code == 404
