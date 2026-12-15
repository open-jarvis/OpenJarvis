"""The delete tool: only the user's own yes deletes anything."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from openjarvis.core.types import ToolCall
from openjarvis.tools._stubs import ToolExecutor
from openjarvis.tools.delete_tool import MAX_ITEMS, DeleteTool
from openjarvis.tools.file_edit import ChangeJournal, FileUndoTool
from openjarvis.tools.user_approval import UserConfirmation, ask_in_terminal


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = (tmp_path / "Documents").resolve()
    vault = (tmp_path / "Vault").resolve()
    root.mkdir()
    vault.mkdir()
    trashed: list[Path] = []

    def fake_trash(path):
        trashed.append(path)
        shutil.rmtree(path) if path.is_dir() else path.unlink()

    monkeypatch.setattr("openjarvis.tools.file_edit.trash", fake_trash)
    journal = ChangeJournal(str(tmp_path / "backups"), max_entries=50)
    return root, DeleteTool(roots=[root], vault=vault, journal=journal), trashed


class _User:
    def __init__(self, answer):
        self.answer, self.questions = answer, []

    def __call__(self, question):
        self.questions.append(question)
        return self.answer() if callable(self.answer) else self.answer


def _run(tool, callback, interactive=True, **args):
    executor = ToolExecutor([tool], interactive=interactive, confirm_callback=callback)
    return executor.execute(ToolCall(id="1", name="delete", arguments=json.dumps(args)))


def test_yes_deletes_and_undo_restores(env):
    root, tool, trashed = env
    (root / "old.txt").write_text("keep me")
    user = _User(True)
    result = _run(tool, UserConfirmation(user), kind="file", items=["old.txt"])
    assert result.success, result.content
    assert trashed == [root / "old.txt"]
    assert "1 item to the Trash" in user.questions[0]
    assert "old.txt" in user.questions[0]
    assert FileUndoTool(roots=[root], journal=tool._journal).execute().success
    assert (root / "old.txt").read_text() == "keep me"


@pytest.mark.parametrize("answer", [False, None, "yes", 1])
def test_anything_but_true_is_a_no(env, answer):
    root, tool, trashed = env
    (root / "a.txt").write_text("x")
    result = _run(tool, UserConfirmation(_User(answer)), kind="file", items=["a.txt"])
    assert not result.success
    assert trashed == []


def test_failing_question_is_a_no(env):
    root, tool, trashed = env
    (root / "a.txt").write_text("x")

    def hang_up():
        raise TimeoutError

    result = _run(tool, UserConfirmation(_User(hang_up)), kind="file", items=["a.txt"])
    assert not result.success
    assert trashed == []


@pytest.mark.parametrize("callback", [None, lambda prompt: True])
def test_automatic_approval_does_not_count(env, callback):
    root, tool, trashed = env
    (root / "a.txt").write_text("x")
    assert not _run(tool, callback, kind="file", items=["a.txt"]).success
    assert trashed == []


def test_auto_confirm_still_asks_the_user(env):
    root, tool, trashed = env
    (root / "a.txt").write_text("x")
    user = _User(False)
    callback = UserConfirmation(user, confirm=lambda prompt: True)
    assert callback("shell_exec?") is True
    assert not _run(tool, callback, kind="file", items=["a.txt"]).success
    assert len(user.questions) == 1
    assert trashed == []


def test_direct_execute_refuses(env):
    root, tool, trashed = env
    (root / "a.txt").write_text("x")
    assert not tool.execute(kind="file", items=["a.txt"]).success
    assert trashed == []


def test_folder_question_counts_files(env):
    root, tool, trashed = env
    (root / "proj" / "sub").mkdir(parents=True)
    (root / "proj" / "a.txt").write_text("x")
    (root / "proj" / "sub" / "b.txt").write_text("x")
    user = _User(True)
    assert _run(tool, UserConfirmation(user), kind="file", items=["proj"]).success
    assert "2 files inside" in user.questions[0]
    assert trashed == [root / "proj"]


@pytest.mark.parametrize(
    "items",
    [[], ["."], ["/etc/hosts"], ["../x"], ["missing.txt"], [".bashrc"]]
    + [[f"f{i}" for i in range(MAX_ITEMS + 1)]],
)
def test_bad_requests_are_refused_without_asking(env, items):
    _, tool, trashed = env
    user = _User(True)
    assert not _run(tool, UserConfirmation(user), kind="file", items=items).success
    assert user.questions == []
    assert trashed == []


def test_file_replaced_while_asking_is_kept(env):
    root, tool, trashed = env
    target = root / "a.txt"
    target.write_text("old")

    def swap():
        new = root / "new.txt"
        new.write_text("new")
        new.replace(target)
        return True

    result = _run(tool, UserConfirmation(_User(swap)), kind="file", items=["a.txt"])
    assert not result.success
    assert target.read_text() == "new"


def test_note(env):
    _, tool, trashed = env
    (tool._vault / "Trip.md").write_text("x")
    user = _User(True)
    assert _run(tool, UserConfirmation(user), kind="note", items=["trip"]).success
    assert "Trip.md" in user.questions[0]
    assert trashed == [tool._vault / "Trip.md"]


@pytest.fixture
def google(monkeypatch):
    calls = []
    responses = {
        "_gmail_api_trash_message": None,
        "_gcal_api_event_delete": {},
    }

    def fake_call(fn, _path, *args, **kwargs):
        calls.append((fn.__name__, args))
        return responses[fn.__name__]

    monkeypatch.setattr(
        "openjarvis.connectors.google_auth.call_with_refresh", fake_call
    )
    for path in ("gcalendar.GCalendarConnector", "gmail.GmailConnector"):
        monkeypatch.setattr(
            f"openjarvis.connectors.{path}.is_connected", lambda self: True
        )
    return calls, responses


def _mail(subject, sender="Anna <anna@example.com>"):
    return {
        "payload": {
            "headers": [
                {"name": "From", "value": sender},
                {"name": "Subject", "value": subject},
            ]
        }
    }


def test_email_question_is_readable_and_uses_trash(env, google):
    calls, responses = google
    responses["_gmail_api_get_message"] = _mail("Invoice")
    user = _User(True)
    result = _run(env[1], UserConfirmation(user), kind="email", items=["m1"])
    assert result.success, result.content
    assert user.questions == ['Move 1 email to the Trash: "Invoice" from Anna?']
    assert calls[-1] == ("_gmail_api_trash_message", ("m1",))


def test_deleting_an_email_marks_the_snapshot_inbox(env, google, monkeypatch):
    _, responses = google
    responses["_gmail_api_get_message"] = _mail("Invoice")
    seen = []
    monkeypatch.setattr(
        "openjarvis.snapshot.service.request_refresh",
        lambda source=None: seen.append(source),
    )
    _run(env[1], UserConfirmation(_User(True)), kind="email", items=["m1"])
    assert seen == ["inbox"]
    seen.clear()
    _run(env[1], UserConfirmation(_User(False)), kind="email", items=["m1"])
    assert seen == []  # nothing deleted, nothing changed


def test_deleting_an_event_marks_the_snapshot_calendar(env, google, monkeypatch):
    _, responses = google
    responses["_gcal_api_event_get"] = {
        "summary": "Dentist",
        "start": {"date": "2026-12-14"},
        "end": {"date": "2026-12-15"},
    }
    seen = []
    monkeypatch.setattr(
        "openjarvis.snapshot.service.request_refresh",
        lambda source=None: seen.append(source),
    )
    _run(env[1], UserConfirmation(_User(True)), kind="calendar_event", items=["e1"])
    assert seen == ["calendar"]


def test_denied_email_is_only_read(env, google):
    calls, responses = google
    responses["_gmail_api_get_message"] = _mail("Invoice")
    _run(env[1], UserConfirmation(_User(False)), kind="email", items=["m1"])
    assert [name for name, _ in calls] == ["_gmail_api_get_message"]


def test_subject_cannot_disguise_the_question(env, google):
    _, responses = google
    responses["_gmail_api_get_message"] = _mail('a"\n\x1b[2K\u202e' + "b" * 300)
    user = _User(False)
    _run(env[1], UserConfirmation(user), kind="email", items=["m1"])
    question = user.questions[0]
    assert question.isprintable()
    assert question.count('"') == 2
    assert len(question) < 200


def test_calendar_event(env, google):
    calls, responses = google
    responses["_gcal_api_event_get"] = {
        "summary": "Dentist",
        "start": {"date": "2026-12-14"},
        "end": {"date": "2026-12-15"},
        "recurrence": ["RRULE:FREQ=WEEKLY"],
    }
    user = _User(True)
    result = _run(
        env[1],
        UserConfirmation(user),
        kind="calendar_event",
        items=["e1"],
        calendar_id="w@g",
    )
    assert result.success, result.content
    assert "Dentist" in user.questions[0]
    assert "Monday 14 December 2026" in user.questions[0]
    assert "every repeat" in user.questions[0]
    assert calls[-1] == ("_gcal_api_event_delete", ("w@g", "e1"))


def test_terminal_question_without_a_terminal_is_a_no(monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    assert ask_in_terminal("Delete?") is False
