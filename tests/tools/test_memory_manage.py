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
    from openjarvis.tools.request_context import request_context

    tool = MemoryManageTool(memory_path=memory_file)
    with request_context(
        requester_id="rest:local",
        explicit_memory_write=True,
        explicit_memory_action="store",
    ):
        result = tool.execute(action="add", entry="User works at Acme Corp")
    assert result.success
    assert "Acme Corp" in memory_file.read_text()


def test_memory_remove(memory_file: Path):
    from openjarvis.tools.memory_manage import MemoryManageTool
    from openjarvis.tools.request_context import request_context

    tool = MemoryManageTool(memory_path=memory_file)
    with request_context(
        requester_id="rest:local",
        explicit_memory_write=True,
        explicit_memory_action="store",
    ):
        tool.execute(action="add", entry="temporary fact")
    with request_context(
        requester_id="rest:local",
        explicit_memory_write=True,
        explicit_memory_action="forget",
    ):
        result = tool.execute(action="remove", entry="temporary fact")
    assert result.success
    assert "temporary fact" not in memory_file.read_text()


def test_memory_create_if_missing(tmp_path: Path):
    from openjarvis.tools.memory_manage import MemoryManageTool
    from openjarvis.tools.request_context import request_context

    path = tmp_path / "MEMORY.md"
    tool = MemoryManageTool(memory_path=path)
    with request_context(
        requester_id="rest:local",
        explicit_memory_write=True,
        explicit_memory_action="store",
    ):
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
        read_result = tool.execute(action="read")
        assert not read_result.success
        assert "not authorized" in read_result.content.lower()
    assert memory_file.read_text() == before


def test_memory_writes_still_allowed_for_local_requester(memory_file: Path):
    from openjarvis.tools.memory_manage import MemoryManageTool
    from openjarvis.tools.request_context import request_context

    tool = MemoryManageTool(memory_path=memory_file)
    with request_context(
        requester_id="rest:local",
        explicit_memory_write=True,
        explicit_memory_action="store",
    ):
        assert tool.execute(action="add", entry="owner note").success
    assert "owner note" in memory_file.read_text()


def test_memory_writes_refused_for_implicit_local_requester(memory_file: Path):
    from openjarvis.tools.memory_manage import MemoryManageTool
    from openjarvis.tools.request_context import request_context

    tool = MemoryManageTool(memory_path=memory_file)
    before = memory_file.read_text()
    with request_context(
        requester_id="rest:local",
        explicit_memory_write=False,
    ):
        result = tool.execute(action="add", entry="model inferred fact")

    assert not result.success
    assert "explicit memory command" in result.content.lower()
    assert memory_file.read_text() == before


def test_remove_refused_with_store_action(memory_file: Path):
    from openjarvis.tools.memory_manage import MemoryManageTool
    from openjarvis.tools.request_context import request_context

    tool = MemoryManageTool(memory_path=memory_file)
    before = memory_file.read_text()
    with request_context(
        requester_id="rest:local",
        explicit_memory_write=True,
        explicit_memory_action="store",
    ):
        result = tool.execute(action="remove", entry="dark mode")

    assert not result.success
    assert memory_file.read_text() == before


def test_add_refused_with_forget_action(memory_file: Path):
    from openjarvis.tools.memory_manage import MemoryManageTool
    from openjarvis.tools.request_context import request_context

    tool = MemoryManageTool(memory_path=memory_file)
    before = memory_file.read_text()
    with request_context(
        requester_id="rest:local",
        explicit_memory_write=True,
        explicit_memory_action="forget",
    ):
        result = tool.execute(action="add", entry="not authorized")

    assert not result.success
    assert memory_file.read_text() == before


@pytest.mark.parametrize(
    ("requester_id", "lane"),
    [
        ("household:shared", "interactive"),
        ("rest:key:shared", "interactive"),
        ("synthetic:probe", "interactive"),
        ("rest:local", "scheduled"),
        ("", "interactive"),
    ],
)
def test_private_persona_reads_fail_for_untrusted_context(
    memory_file: Path,
    requester_id: str,
    lane: str,
):
    from openjarvis.tools.memory_manage import MemoryManageTool
    from openjarvis.tools.request_context import request_context

    tool = MemoryManageTool(memory_path=memory_file)
    with request_context(
        requester_id=requester_id,
        lane=lane,
    ):
        result = tool.execute(action="read")
    assert not result.success
    assert "not authorized" in result.content.lower()


def test_memory_writes_refused_for_shared_principal(memory_file: Path):
    from openjarvis.tools.memory_manage import MemoryManageTool
    from openjarvis.tools.request_context import request_context

    tool = MemoryManageTool(memory_path=memory_file)
    before = memory_file.read_text()
    with request_context(requester_id="rest:key:shared"):
        result = tool.execute(action="add", entry="shared write")

    assert not result.success
    assert memory_file.read_text() == before


def test_memory_writes_refused_in_scheduled_lane(memory_file: Path):
    from openjarvis.tools.memory_manage import MemoryManageTool
    from openjarvis.tools.request_context import request_context

    tool = MemoryManageTool(memory_path=memory_file)
    before = memory_file.read_text()
    with request_context(
        requester_id="telegram:user:111",
        lane="scheduled",
    ):
        result = tool.execute(action="add", entry="scheduled write")

    assert not result.success
    assert memory_file.read_text() == before
