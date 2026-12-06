from pathlib import Path

import pytest

from openjarvis.learning.harness2.tree import (
    COMPONENT_FILES,
    fingerprint,
    load_tree,
    repair_skill_triggers,
    validate_tree,
    write_tree,
)


def _minimal_tree() -> dict:
    return {
        "system.md": "sys",
        "guardrails.md": "",
        "memory.md": "",
        "tools.md": "",
        "skills": {},
        "scripts": {},
        "subagents": {},
        "plugins": {},
    }


def test_component_files_order():
    assert COMPONENT_FILES == (
        "system.md",
        "guardrails.md",
        "memory.md",
        "tools.md",
    )


def test_validate_rejects_oversized_always_on(tmp_path):
    tree = {
        "system.md": "x" * 100,
        "guardrails.md": "",
        "memory.md": "",
        "tools.md": "",
        "skills": {},
        "scripts": {},
        "subagents": {},
        "plugins": {},
    }
    errs = validate_tree(tree, always_on_char_cap=50)
    assert errs  # over cap


def test_scripts_must_compile():
    tree = _minimal_tree()
    tree["scripts"] = {"bad.py": "def oops("}
    assert any(
        "compile" in e.lower() or "syntax" in e.lower() for e in validate_tree(tree, always_on_char_cap=24000)
    )


def test_fingerprint_stable():
    t = _minimal_tree()
    assert fingerprint(t) == fingerprint(t)


def test_fingerprint_changes_with_content():
    a = _minimal_tree()
    b = _minimal_tree()
    b["system.md"] = "other"
    assert fingerprint(a) != fingerprint(b)


def test_validate_skill_missing_trigger():
    tree = _minimal_tree()
    tree["skills"] = {"triage": "# skill"}
    errs = validate_tree(tree, always_on_char_cap=24000)
    assert any("triage" in e for e in errs)


def test_repair_skill_triggers_adds_reference():
    tree = _minimal_tree()
    tree["skills"] = {"triage": "# skill"}
    fixed = repair_skill_triggers(tree)
    assert "triage" in fixed["tools.md"]
    assert not validate_tree(fixed, always_on_char_cap=24000)


def test_load_write_roundtrip(tmp_path: Path):
    tree = _minimal_tree()
    tree["skills"] = {"digest": "# Digest skill"}
    tree["tools.md"] = "mention digest skill"
    tree["scripts"] = {"ok.py": "x = 1\n"}
    write_tree(tmp_path, tree)
    loaded = load_tree(tmp_path)
    assert loaded == tree


def test_load_tree_reads_skill_md_case_insensitive(tmp_path: Path):
    skill_dir = tmp_path / "skills" / "foo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "skill.md").write_text("body\n", encoding="utf-8")
    for name in COMPONENT_FILES:
        (tmp_path / name).write_text("", encoding="utf-8")
    for sub in ("scripts", "subagents", "plugins"):
        (tmp_path / sub).mkdir()
    loaded = load_tree(tmp_path)
    assert loaded["skills"] == {"foo": "body\n"}


def test_load_tree_rejects_unknown_top_level(tmp_path: Path):
    for name in COMPONENT_FILES:
        (tmp_path / name).write_text("", encoding="utf-8")
    for sub in ("skills", "scripts", "subagents", "plugins"):
        (tmp_path / sub).mkdir()
    (tmp_path / "extra.txt").write_text("nope", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown"):
        load_tree(tmp_path)


def test_validate_rejects_unknown_key():
    tree = _minimal_tree()
    tree["mystery.md"] = "x"
    errs = validate_tree(tree, always_on_char_cap=24000)
    assert any("unknown" in e.lower() for e in errs)


def test_write_tree_prunes_orphan_skills_and_scripts(tmp_path: Path):
    tree = _minimal_tree()
    tree["skills"] = {"keep": "# Keep", "drop": "# Drop"}
    tree["tools.md"] = "keep skill referenced"
    tree["scripts"] = {"good.py": "x = 1\n", "bad.py": "def oops("}
    write_tree(tmp_path, tree)

    tree["skills"] = {"keep": "# Keep"}
    tree["scripts"] = {"good.py": "x = 1\n"}
    write_tree(tmp_path, tree)

    loaded = load_tree(tmp_path)
    assert loaded["skills"] == {"keep": "# Keep"}
    assert loaded["scripts"] == {"good.py": "x = 1\n"}
    assert not validate_tree(loaded, always_on_char_cap=24000)