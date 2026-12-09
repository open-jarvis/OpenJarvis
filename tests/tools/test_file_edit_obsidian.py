"""File-editing and Obsidian tools: folder limits, edits, undo."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from openjarvis.tools.file_edit import (
    ChangeJournal,
    FileMoveTool,
    FileReplaceTextTool,
    FileSaveTool,
    FilesListTool,
    FileTrashTool,
    FileUndoTool,
)
from openjarvis.tools.obsidian_tools import (
    ObsidianFindNotesTool,
    ObsidianOpenTool,
    ObsidianReadNoteTool,
    ObsidianReplaceTextTool,
    ObsidianWriteNoteTool,
    daily_note_path,
)


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = (tmp_path / "Documents").resolve()
    root.mkdir()
    journal = ChangeJournal(str(tmp_path / "backups"), max_entries=50)
    trashed: list[Path] = []

    def fake_trash(path):
        trashed.append(path)
        path.unlink()

    monkeypatch.setattr("openjarvis.tools.file_edit.trash", fake_trash)
    return root, journal, trashed


def _tool(cls, root, journal):
    return cls(roots=[root], journal=journal)


def test_writes_ask_for_confirmation_and_listing_does_not(env):
    root, journal, _ = env
    for cls in (FileSaveTool, FileReplaceTextTool, FileMoveTool, FileTrashTool):
        assert _tool(cls, root, journal).spec.requires_confirmation
    assert not _tool(FilesListTool, root, journal).spec.requires_confirmation
    assert str(root) in _tool(FileSaveTool, root, journal).spec.description


@pytest.mark.parametrize(
    "path",
    ["/etc/hosts", "../outside.txt", ".bashrc", ".git/config", "notes/.hidden.md"],
)
def test_refuses_paths_outside_or_hidden(env, path):
    root, journal, _ = env
    result = _tool(FileSaveTool, root, journal).execute(path=path, content="x")
    assert not result.success
    assert not (root.parent / "outside.txt").exists()


def test_refuses_secret_files(env):
    root, journal, _ = env
    result = _tool(FileSaveTool, root, journal).execute(path="prod.env", content="x")
    assert not result.success and "secrets" in result.content


def test_create_append_overwrite_and_undo(env):
    root, journal, _ = env
    save = _tool(FileSaveTool, root, journal)
    assert save.execute(path="todo.txt", content="milk").success
    assert not save.execute(path="todo.txt", content="again").success  # create only
    assert save.execute(path="todo.txt", content="eggs", mode="append").success
    assert (root / "todo.txt").read_text() == "milk\neggs"
    assert save.execute(path="todo.txt", content="new", mode="overwrite").success

    undo = _tool(FileUndoTool, root, journal)
    assert undo.execute(path="todo.txt").success
    assert (root / "todo.txt").read_text() == "milk\neggs"
    assert undo.execute().success
    assert (root / "todo.txt").read_text() == "milk"
    assert undo.execute().success  # undo the creation
    assert not (root / "todo.txt").exists()
    assert not undo.execute().success  # nothing left


def test_replace_text_needs_unique_exact_match(env):
    root, journal, _ = env
    (root / "plan.md").write_text("a b a")
    edit = _tool(FileReplaceTextTool, root, journal)
    assert not edit.execute(path="plan.md", old_text="zzz", new_text="y").success
    assert not edit.execute(path="plan.md", old_text="a", new_text="y").success
    assert edit.execute(path="plan.md", old_text="b", new_text="B").success
    assert edit.execute(
        path="plan.md", old_text="a", new_text="A", replace_all=True
    ).success
    assert (root / "plan.md").read_text() == "A B A"


def test_refuses_binary_files(env):
    root, journal, _ = env
    (root / "img.bin").write_bytes(b"\x00\x01")
    edit = _tool(FileReplaceTextTool, root, journal)
    assert (
        "not a text file"
        in edit.execute(path="img.bin", old_text="a", new_text="b").content
    )


def test_move_into_folder_and_undo(env):
    root, journal, _ = env
    (root / "a.txt").write_text("hi")
    (root / "archive").mkdir()
    move = _tool(FileMoveTool, root, journal)
    assert move.execute(path="a.txt", destination="archive").success
    assert (root / "archive" / "a.txt").exists()
    assert not move.execute(path="archive/a.txt", destination="/tmp/x").success
    assert _tool(FileUndoTool, root, journal).execute().success
    assert (root / "a.txt").read_text() == "hi"


def test_trash_and_restore(env):
    root, journal, trashed = env
    (root / "old.txt").write_text("keep me")
    assert _tool(FileTrashTool, root, journal).execute(path="old.txt").success
    assert trashed == [root / "old.txt"]
    assert _tool(FileUndoTool, root, journal).execute().success
    assert (root / "old.txt").read_text() == "keep me"


def test_list_hides_dotfiles(env):
    root, journal, _ = env
    (root / ".secret").write_text("x")
    (root / "visible.txt").write_text("x")
    out = _tool(FilesListTool, root, journal).execute().content
    assert "visible.txt" in out and ".secret" not in out


# --- Obsidian -------------------------------------------------------------------


@pytest.fixture
def vault(env):
    root, journal, _ = env
    v = root / "Ideas"
    (v / ".obsidian").mkdir(parents=True)
    (v / "Welcome.md").write_text("# Welcome\nThis is your new vault.\n")
    (v / "Projects").mkdir()
    (v / "Projects" / "Trip.md").write_text("Pack passport\n")
    return v, journal


def _ob(cls, vault):
    v, journal = vault
    return cls(vault=v, journal=journal)


def test_find_and_read_notes(vault):
    out = _ob(ObsidianFindNotesTool, vault).execute(query="passport").content
    assert out.startswith("Projects/Trip.md")
    assert "Welcome" in _ob(ObsidianReadNoteTool, vault).execute(note="welcome").content
    assert not _ob(ObsidianReadNoteTool, vault).execute(note="nope").success


def test_write_note_create_append_and_daily(vault, monkeypatch):
    v, _ = vault
    write = _ob(ObsidianWriteNoteTool, vault)
    assert write.execute(note="Trip", text="- tickets").success
    assert (v / "Projects" / "Trip.md").read_text() == "Pack passport\n- tickets\n"
    assert write.execute(note="Shopping", text="- milk", mode="create").success
    assert (v / "Shopping.md").exists()
    assert not write.execute(note="Shopping", text="x", mode="create").success
    assert write.execute(note="daily", text="Called mum").success
    assert daily_note_path(v).read_text() == "Called mum\n"
    assert not write.execute(note="../escape", text="x").success
    assert not write.execute(note=".obsidian/app", text="x").success


def test_daily_note_honours_plugin_settings(vault):
    v, _ = vault
    (v / ".obsidian" / "daily-notes.json").write_text(
        '{"folder": "Journal", "format": "DD-MM-YYYY"}'
    )
    assert daily_note_path(v, date(2026, 12, 9)) == v / "Journal" / "09-12-2026.md"
    (v / ".obsidian" / "daily-notes.json").write_text('{"format": "dddd, MMMM Do"}')
    assert daily_note_path(v, date(2026, 12, 9)).name == "2026-12-09.md"


def test_replace_text_in_note_confirms_and_undoes(vault):
    v, journal = vault
    edit = _ob(ObsidianReplaceTextTool, vault)
    assert edit.spec.requires_confirmation
    assert edit.execute(note="Trip", old_text="passport", new_text="ID").success
    assert (v / "Projects" / "Trip.md").read_text() == "Pack ID\n"
    FileUndoTool(roots=[v], journal=journal).execute()
    assert (v / "Projects" / "Trip.md").read_text() == "Pack passport\n"


def test_open_uses_obsidian_uri(vault, monkeypatch):
    calls = []
    monkeypatch.setattr(
        "openjarvis.tools.obsidian_tools.subprocess.Popen",
        lambda args, **kw: calls.append(args),
    )
    assert _ob(ObsidianOpenTool, vault).execute(note="Trip").success
    assert calls == [["xdg-open", "obsidian://open?vault=Ideas&file=Projects/Trip"]]
