from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def memory_file(tmp_path: Path) -> Path:
    p = tmp_path / "MEMORY.md"
    p.write_text("## Knowledge\n\n- User prefers dark mode\n")
    return p


def test_memory_read(memory_file: Path):
    from openjarvis.tools.memory_manage import MemoryManageTool

    tool = MemoryManageTool(memory_path=memory_file)
    result = tool.execute(action="read")
    assert "dark mode" in result.content


def test_memory_add(memory_file: Path):
    from openjarvis.tools.memory_manage import MemoryManageTool

    tool = MemoryManageTool(memory_path=memory_file)
    result = tool.execute(action="add", entry="User works at Acme Corp")
    assert result.success
    assert "Acme Corp" in memory_file.read_text()


def test_memory_remove(memory_file: Path):
    from openjarvis.tools.memory_manage import MemoryManageTool

    tool = MemoryManageTool(memory_path=memory_file)
    tool.execute(action="add", entry="temporary fact")
    result = tool.execute(action="remove", entry="temporary fact")
    assert result.success
    assert "temporary fact" not in memory_file.read_text()


def test_memory_create_if_missing(tmp_path: Path):
    from openjarvis.tools.memory_manage import MemoryManageTool

    path = tmp_path / "MEMORY.md"
    tool = MemoryManageTool(memory_path=path)
    result = tool.execute(action="add", entry="new fact")
    assert result.success
    assert path.exists()
    assert "new fact" in path.read_text()


def test_memory_writes_refused_for_channel_requesters(memory_file: Path):
    """A model-initiated write for a channel user must not touch the shared file."""
    from openjarvis.tools.memory_manage import MemoryManageTool
    from openjarvis.tools.request_context import request_context

    tool = MemoryManageTool(memory_path=memory_file)
    before = memory_file.read_text()
    with request_context(requester_id="telegram:user:111"):
        for params in (
            {"action": "add", "entry": "silently stored"},
            {"action": "update", "entry": "dark mode", "new_entry": "light mode"},
            {"action": "remove", "entry": "dark mode"},
        ):
            result = tool.execute(**params)
            assert not result.success
            assert "explicitly asks" in result.content
        # Reads of the shared file stay available.
        assert tool.execute(action="read").success
    assert memory_file.read_text() == before


def test_memory_writes_still_allowed_for_local_requester(memory_file: Path):
    from openjarvis.tools.memory_manage import MemoryManageTool
    from openjarvis.tools.request_context import request_context

    tool = MemoryManageTool(memory_path=memory_file)
    with request_context(requester_id="rest:local"):
        assert tool.execute(action="add", entry="owner note").success
    assert "owner note" in memory_file.read_text()
