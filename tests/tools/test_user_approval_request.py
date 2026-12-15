"""One yes per request: the user's first yes covers the rest of that request."""

from __future__ import annotations

import json

import pytest

from openjarvis.core.types import ToolCall, ToolResult
from openjarvis.tools._stubs import BaseTool, ToolExecutor, ToolSpec
from openjarvis.tools.user_approval import COVERS_REST, UserConfirmation


class _User:
    def __init__(self, *answers):
        self.answers, self.questions = list(answers), []

    def __call__(self, question):
        self.questions.append(question)
        return self.answers.pop(0) if self.answers else False


class _Risky(BaseTool):
    tool_id = "risky"

    def __init__(self):
        self.ran = 0

    @property
    def spec(self):
        return ToolSpec(name="risky", description="", requires_confirmation=True)

    def execute(self, **params):
        self.ran += 1
        return ToolResult(tool_name="risky", content="done", success=True)


def _call(executor, **args):
    return executor.execute(
        ToolCall(id="1", name="risky", arguments=json.dumps(args or {"n": 1}))
    )


def _executor(callback):
    tool = _Risky()
    return tool, ToolExecutor([tool], interactive=True, confirm_callback=callback)


def test_one_yes_covers_the_rest_of_the_request():
    user = _User(True)
    seen = []
    callback = UserConfirmation(user, on_preapproved=seen.append)
    tool, executor = _executor(callback)
    with callback.request():
        assert _call(executor, n=1).success
        assert _call(executor, n=2).success
        assert _call(executor, n=3).success
    assert tool.ran == 3
    assert len(user.questions) == 1
    assert user.questions[0].endswith(COVERS_REST)
    assert len(seen) == 2 and "'n': 2" in seen[0]


def test_next_request_asks_again():
    user = _User(True, True)
    callback = UserConfirmation(user)
    tool, executor = _executor(callback)
    with callback.request():
        _call(executor)
    with callback.request():
        _call(executor)
    assert len(user.questions) == 2


def test_without_a_request_every_call_asks():
    user = _User(True, True)
    callback = UserConfirmation(user)
    tool, executor = _executor(callback)
    _call(executor)
    _call(executor)
    assert len(user.questions) == 2
    assert not user.questions[0].endswith(COVERS_REST)


def test_a_no_does_not_open_the_request():
    user = _User(False, True)
    callback = UserConfirmation(user)
    tool, executor = _executor(callback)
    with callback.request():
        assert not _call(executor).success
        assert _call(executor).success
        assert _call(executor).success
    assert tool.ran == 2
    assert len(user.questions) == 2


def test_automatic_confirmation_never_opens_the_request():
    user = _User()
    callback = UserConfirmation(user, confirm=lambda prompt: True)
    with callback.request():
        assert callback("shell_exec?") is True
        # The machine's yes must not stand in for the user's own.
        assert callback.ask_user("Move 1 item to the Trash?") is False
    assert len(user.questions) == 1


def test_request_ends_even_on_error():
    user = _User(True, False)
    callback = UserConfirmation(user)
    with pytest.raises(RuntimeError):
        with callback.request():
            assert callback.ask_user("first?")
            raise RuntimeError
    assert callback.ask_user("later?") is False
    assert len(user.questions) == 2


def test_user_yes_covers_a_later_delete(tmp_path, monkeypatch):
    from openjarvis.tools.delete_tool import DeleteTool
    from openjarvis.tools.file_edit import ChangeJournal

    root = (tmp_path / "Documents").resolve()
    root.mkdir()
    (root / "a.txt").write_text("x")
    trashed = []
    monkeypatch.setattr(
        "openjarvis.tools.file_edit.trash",
        lambda path: (trashed.append(path), path.unlink()),
    )
    delete = DeleteTool(roots=[root], journal=ChangeJournal(str(tmp_path / "b")))
    risky = _Risky()
    user = _User(True)
    callback = UserConfirmation(user)
    executor = ToolExecutor(
        [risky, delete], interactive=True, confirm_callback=callback
    )
    with callback.request():
        assert _call(executor).success
        result = executor.execute(
            ToolCall(
                id="2",
                name="delete",
                arguments=json.dumps({"kind": "file", "items": ["a.txt"]}),
            )
        )
    assert result.success, result.content
    assert trashed == [root / "a.txt"]
    assert len(user.questions) == 1
