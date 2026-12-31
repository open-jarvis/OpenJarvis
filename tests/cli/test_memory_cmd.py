"""Tests for ``jarvis memory`` CLI commands."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from openjarvis.cli import cli
from openjarvis.core.registry import MemoryRegistry
from openjarvis.memory.store import LocalFactStore
from openjarvis.tools.storage.sqlite import SQLiteMemory


def _register_sqlite():
    """Re-register sqlite backend (conftest clears registries)."""
    if not MemoryRegistry.contains("sqlite"):
        MemoryRegistry.register_value("sqlite", SQLiteMemory)


def test_memory_index_file(tmp_path: Path, monkeypatch):
    """Index a single text file and check success message."""
    _register_sqlite()
    db_path = str(tmp_path / "mem.db")

    # Create a text file with enough content
    doc = tmp_path / "doc.txt"
    doc.write_text(" ".join(f"word{i}" for i in range(100)))

    mod = importlib.import_module("openjarvis.cli.memory_cmd")
    monkeypatch.setattr(
        mod,
        "_get_backend",
        lambda b=None: SQLiteMemory(db_path=db_path),
    )

    result = CliRunner().invoke(cli, ["memory", "index", str(doc)])
    assert result.exit_code == 0
    assert "Indexed" in result.output or "chunk" in result.output


def test_memory_index_replaces_existing_source(tmp_path: Path, monkeypatch):
    """Re-indexing a file replaces its previous chunks."""
    _register_sqlite()
    db_path = str(tmp_path / "mem.db")
    doc = tmp_path / "doc.txt"
    doc.write_text(" ".join(["legacy"] * 100), encoding="utf-8")

    mod = importlib.import_module("openjarvis.cli.memory_cmd")
    monkeypatch.setattr(
        mod,
        "_get_backend",
        lambda b=None: SQLiteMemory(db_path=db_path),
    )

    first = CliRunner().invoke(cli, ["memory", "index", str(doc)])
    assert first.exit_code == 0

    doc.write_text(" ".join(["updated"] * 100), encoding="utf-8")
    second = CliRunner().invoke(cli, ["memory", "index", str(doc)])
    assert second.exit_code == 0

    backend = SQLiteMemory(db_path=db_path)
    assert backend.count() == 1
    assert backend.retrieve("legacy") == []
    updated = backend.retrieve("updated")
    assert len(updated) == 1
    assert updated[0].source == str(doc)


def test_memory_index_relative_paths_do_not_collide(tmp_path: Path, monkeypatch):
    """``memory index .`` in two folders must keep both folders' files."""
    _register_sqlite()
    db_path = str(tmp_path / "mem.db")
    mod = importlib.import_module("openjarvis.cli.memory_cmd")
    monkeypatch.setattr(
        mod,
        "_get_backend",
        lambda b=None: SQLiteMemory(db_path=db_path),
    )

    for folder, word in (("alpha", "heron"), ("beta", "falcon")):
        project = tmp_path / folder
        project.mkdir()
        (project / "README.md").write_text(f"codename {word}", encoding="utf-8")
        monkeypatch.chdir(project)
        assert CliRunner().invoke(cli, ["memory", "index", "."]).exit_code == 0

    backend = SQLiteMemory(db_path=db_path)
    assert backend.count() == 2
    assert [r.source for r in backend.retrieve("heron")] == [
        str(tmp_path / "alpha" / "README.md")
    ]

    # ".." is folded away, so this is the same entry, not a second copy.
    monkeypatch.chdir(tmp_path)
    again = CliRunner().invoke(cli, ["memory", "index", "beta/../alpha/README.md"])
    assert again.exit_code == 0
    assert backend.count() == 2


@pytest.mark.parametrize(
    ("typed", "name"),
    [(".", "README.md"), ("doc.md", "doc.md"), (".", "sub/b.md")],
    ids=["directory", "single-file", "subfolder"],
)
def test_memory_index_drops_the_entry_filed_as_typed(
    tmp_path: Path, monkeypatch, typed: str, name: str
):
    """Re-indexing after an upgrade must not keep the outdated copy."""
    _register_sqlite()
    db_path = str(tmp_path / "mem.db")
    mod = importlib.import_module("openjarvis.cli.memory_cmd")
    monkeypatch.setattr(
        mod,
        "_get_backend",
        lambda b=None: SQLiteMemory(db_path=db_path),
    )
    doc = tmp_path / name
    doc.parent.mkdir(exist_ok=True)
    doc.write_text("updated", encoding="utf-8")
    # What earlier versions stored: the source exactly as typed.
    before = SQLiteMemory(db_path=db_path)
    before.replace_source(str(Path(name)), [("legacy", None)])
    before.replace_source("other.md", [("legacy elsewhere", None)])

    monkeypatch.chdir(tmp_path)
    assert CliRunner().invoke(cli, ["memory", "index", typed]).exit_code == 0

    backend = SQLiteMemory(db_path=db_path)
    assert [r.source for r in backend.retrieve("updated")] == [str(doc)]
    assert [r.source for r in backend.retrieve("legacy")] == ["other.md"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows ignores letter case")
def test_memory_index_keeps_one_copy_whatever_the_cwd_case(tmp_path: Path, monkeypatch):
    _register_sqlite()
    db_path = str(tmp_path / "mem.db")
    mod = importlib.import_module("openjarvis.cli.memory_cmd")
    monkeypatch.setattr(
        mod,
        "_get_backend",
        lambda b=None: SQLiteMemory(db_path=db_path),
    )
    (tmp_path / "Notes").mkdir()
    (tmp_path / "Notes" / "A.md").write_text("heron", encoding="utf-8")

    # What an earlier version stored for a full path typed in another case.
    typed_before = str(tmp_path / "NOTES" / "a.md")
    SQLiteMemory(db_path=db_path).replace_source(typed_before, [("heron old", None)])
    assert CliRunner().invoke(cli, ["memory", "index", typed_before]).exit_code == 0

    for typed in ("Notes", "notes"):
        monkeypatch.chdir(tmp_path / typed)
        assert CliRunner().invoke(cli, ["memory", "index", "."]).exit_code == 0

    backend = SQLiteMemory(db_path=db_path)
    assert [r.source for r in backend.retrieve("heron")] == [
        str(tmp_path / "Notes" / "A.md")
    ]


def test_memory_search_shows_the_whole_source(tmp_path: Path, monkeypatch):
    """A long path must wrap, not be cut before the file name."""
    _register_sqlite()
    db_path = str(tmp_path / "mem.db")
    SQLiteMemory(db_path=db_path).store("heron", source="/a" * 60 + "/notes.md")
    mod = importlib.import_module("openjarvis.cli.memory_cmd")
    monkeypatch.setattr(
        mod,
        "_get_backend",
        lambda b=None: SQLiteMemory(db_path=db_path),
    )

    result = CliRunner().invoke(
        cli, ["memory", "search", "heron"], env={"COLUMNS": "80"}
    )

    assert result.exit_code == 0
    assert "\u2026" not in result.output


def test_memory_index_nonexistent(tmp_path: Path):
    """Indexing a nonexistent path should fail."""
    _register_sqlite()
    result = CliRunner().invoke(cli, ["memory", "index", str(tmp_path / "nope")])
    assert result.exit_code != 0


def test_memory_index_rejects_non_progress_chunk_values(tmp_path: Path):
    doc = tmp_path / "doc.txt"
    doc.write_text("a b", encoding="utf-8")

    zero_size = CliRunner().invoke(
        cli,
        ["memory", "index", str(doc), "--chunk-size", "0"],
    )
    negative_overlap = CliRunner().invoke(
        cli,
        ["memory", "index", str(doc), "--chunk-overlap", "-1"],
    )

    assert zero_size.exit_code != 0
    assert "0 is not in the range x>=1" in zero_size.output
    assert negative_overlap.exit_code != 0
    assert "-1 is not in the range x>=0" in negative_overlap.output


def test_memory_search_returns_results(tmp_path: Path, monkeypatch):
    """Search returns results from pre-populated backend."""
    _register_sqlite()
    db_path = str(tmp_path / "mem.db")
    backend = SQLiteMemory(db_path=db_path)
    backend.store(
        "Python programming language guide",
        source="guide.md",
    )

    mod = importlib.import_module("openjarvis.cli.memory_cmd")
    monkeypatch.setattr(
        mod,
        "_get_backend",
        lambda b=None: SQLiteMemory(db_path=db_path),
    )

    result = CliRunner().invoke(cli, ["memory", "search", "Python"])
    assert result.exit_code == 0
    assert "Python" in result.output
    backend.close()


def test_memory_search_no_results(tmp_path: Path, monkeypatch):
    """Search with no matches shows appropriate message."""
    _register_sqlite()
    db_path = str(tmp_path / "mem.db")
    backend = SQLiteMemory(db_path=db_path)
    backend.store("some unrelated content about cats")

    mod = importlib.import_module("openjarvis.cli.memory_cmd")
    monkeypatch.setattr(
        mod,
        "_get_backend",
        lambda b=None: SQLiteMemory(db_path=db_path),
    )

    result = CliRunner().invoke(cli, ["memory", "search", "quantum supercollider"])
    assert result.exit_code == 0
    assert "No results" in result.output
    backend.close()


def test_memory_stats_shows_count(tmp_path: Path, monkeypatch):
    """Stats command shows document count."""
    _register_sqlite()
    db_path = str(tmp_path / "mem.db")
    backend = SQLiteMemory(db_path=db_path)
    backend.store("doc one")
    backend.store("doc two")

    mod = importlib.import_module("openjarvis.cli.memory_cmd")
    monkeypatch.setattr(
        mod,
        "_get_backend",
        lambda b=None: SQLiteMemory(db_path=db_path),
    )

    result = CliRunner().invoke(cli, ["memory", "stats"])
    assert result.exit_code == 0
    assert "2" in result.output
    backend.close()


def _patch_fact_store(monkeypatch, tmp_path: Path) -> LocalFactStore:
    """Point ``jarvis memory list/clear`` at a temp fact store."""
    mod = importlib.import_module("openjarvis.cli.memory_cmd")
    store = LocalFactStore(tmp_path / "facts.jsonl")
    monkeypatch.setattr(mod, "_get_fact_store", lambda: store)
    return store


def test_memory_list_empty(tmp_path: Path, monkeypatch):
    _patch_fact_store(monkeypatch, tmp_path)
    result = CliRunner().invoke(cli, ["memory", "list"])
    assert result.exit_code == 0
    assert "No memory facts" in result.output


def test_memory_list_shows_facts(tmp_path: Path, monkeypatch):
    store = _patch_fact_store(monkeypatch, tmp_path)
    store.add("User prefers dark mode")
    store.add("User lives in Berlin")

    result = CliRunner().invoke(cli, ["memory", "list"])
    assert result.exit_code == 0
    assert "dark mode" in result.output
    assert "Berlin" in result.output


def test_memory_list_marks_only_quarantined_facts(tmp_path: Path, monkeypatch):
    store = _patch_fact_store(monkeypatch, tmp_path)
    store.add("clean auto note", source="auto", trust="auto")
    store.add("flagged note", source="auto", trust="untrusted")

    result = CliRunner().invoke(cli, ["memory", "list"])
    assert result.exit_code == 0
    assert "quarantined" in result.output.lower()
    assert "excluded from model recall" in result.output.lower()


def test_memory_list_without_quarantine_shows_no_warning(tmp_path: Path, monkeypatch):
    store = _patch_fact_store(monkeypatch, tmp_path)
    store.add("clean auto note", source="auto", trust="auto")

    result = CliRunner().invoke(cli, ["memory", "list"])
    assert result.exit_code == 0
    assert "quarantined" not in result.output.lower()


def test_memory_trust_promotes_a_quarantined_fact(tmp_path: Path, monkeypatch):
    store = _patch_fact_store(monkeypatch, tmp_path)
    store.add("flagged note", source="auto", trust="untrusted")
    assert store.list()[0].trusted_for_recall is False

    result = CliRunner().invoke(cli, ["memory", "trust", "1"])

    assert result.exit_code == 0
    assert store.list()[0].trust == "trusted"
    assert store.list()[0].trusted_for_recall is True


def test_memory_trust_rejects_an_unknown_index(tmp_path: Path, monkeypatch):
    _patch_fact_store(monkeypatch, tmp_path).add("only note", trust="untrusted")

    result = CliRunner().invoke(cli, ["memory", "trust", "4"])

    assert result.exit_code != 0
    assert "no fact #4" in result.output.lower()


def test_memory_clear_with_confirmation(tmp_path: Path, monkeypatch):
    store = _patch_fact_store(monkeypatch, tmp_path)
    store.add("fact one")
    store.add("fact two")

    result = CliRunner().invoke(cli, ["memory", "clear"], input="y\n")
    assert result.exit_code == 0
    assert "Cleared 2" in result.output
    assert store.count() == 0


def test_memory_clear_aborted(tmp_path: Path, monkeypatch):
    store = _patch_fact_store(monkeypatch, tmp_path)
    store.add("keep me")

    result = CliRunner().invoke(cli, ["memory", "clear"], input="n\n")
    assert result.exit_code == 0
    assert "Aborted" in result.output
    assert store.count() == 1


def test_memory_clear_yes_flag(tmp_path: Path, monkeypatch):
    store = _patch_fact_store(monkeypatch, tmp_path)
    store.add("fact")

    result = CliRunner().invoke(cli, ["memory", "clear", "--yes"])
    assert result.exit_code == 0
    assert "Cleared 1" in result.output
    assert store.count() == 0


def test_memory_clear_empty(tmp_path: Path, monkeypatch):
    _patch_fact_store(monkeypatch, tmp_path)
    result = CliRunner().invoke(cli, ["memory", "clear"])
    assert result.exit_code == 0
    assert "No memory facts to clear" in result.output
