from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def user_file(tmp_path: Path) -> Path:
    p = tmp_path / "USER.md"
    p.write_text("## User Profile\n\n- Name: Alice\n")
    return p


def test_user_read(user_file: Path):
    from openjarvis.tools.user_profile_manage import UserProfileManageTool

    tool = UserProfileManageTool(user_path=user_file)
    result = tool.execute(action="read")
    assert "Alice" in result.content


def test_user_add(user_file: Path):
    from openjarvis.tools.request_context import request_context
    from openjarvis.tools.user_profile_manage import UserProfileManageTool

    tool = UserProfileManageTool(user_path=user_file)
    with request_context(
        requester_id="rest:local",
        explicit_memory_write=True,
        explicit_memory_action="store",
    ):
        result = tool.execute(action="add", entry="Role: Engineer")
    assert result.success
    assert "Engineer" in user_file.read_text()


def test_user_update(user_file: Path):
    from openjarvis.tools.request_context import request_context
    from openjarvis.tools.user_profile_manage import UserProfileManageTool

    tool = UserProfileManageTool(user_path=user_file)
    with request_context(
        requester_id="rest:local",
        explicit_memory_write=True,
        explicit_memory_action="store",
    ):
        result = tool.execute(
            action="update",
            entry="Name: Alice",
            new_entry="Name: Bob",
        )
    assert result.success
    assert "Bob" in user_file.read_text()
    assert "Alice" not in user_file.read_text()


def test_user_profile_writes_refused_for_channel_requesters(user_file: Path):
    """A model-initiated write for a channel user must not touch the shared file."""
    from openjarvis.tools.request_context import request_context
    from openjarvis.tools.user_profile_manage import UserProfileManageTool

    tool = UserProfileManageTool(user_path=user_file)
    before = user_file.read_text()
    with request_context(requester_id="telegram:user:111"):
        for params in (
            {"action": "add", "entry": "Role: Spy"},
            {"action": "update", "entry": "Name: Alice", "new_entry": "Name: Eve"},
            {"action": "remove", "entry": "Name: Alice"},
        ):
            result = tool.execute(**params)
            assert not result.success
            assert "explicitly asks" in result.content
        read_result = tool.execute(action="read")
        assert not read_result.success
        assert "not authorized" in read_result.content.lower()
    assert user_file.read_text() == before


def test_user_profile_writes_still_allowed_for_local_requester(user_file: Path):
    from openjarvis.tools.request_context import request_context
    from openjarvis.tools.user_profile_manage import UserProfileManageTool

    tool = UserProfileManageTool(user_path=user_file)
    with request_context(
        requester_id="rest:local",
        explicit_memory_write=True,
        explicit_memory_action="store",
    ):
        assert tool.execute(action="add", entry="Role: Owner").success
    assert "Role: Owner" in user_file.read_text()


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
def test_private_profile_reads_fail_for_untrusted_context(
    user_file: Path,
    requester_id: str,
    lane: str,
) -> None:
    from openjarvis.tools.request_context import request_context
    from openjarvis.tools.user_profile_manage import UserProfileManageTool

    tool = UserProfileManageTool(user_path=user_file)
    with request_context(
        requester_id=requester_id,
        lane=lane,
    ):
        result = tool.execute(action="read")
    assert not result.success
    assert "not authorized" in result.content.lower()


def test_user_profile_writes_refused_for_implicit_local_requester(user_file: Path):
    from openjarvis.tools.request_context import request_context
    from openjarvis.tools.user_profile_manage import UserProfileManageTool

    tool = UserProfileManageTool(user_path=user_file)
    before = user_file.read_text()
    with request_context(
        requester_id="rest:local",
        explicit_memory_write=False,
    ):
        result = tool.execute(action="add", entry="Role: Inferred")

    assert not result.success
    assert "explicit memory command" in result.content.lower()
    assert user_file.read_text() == before
