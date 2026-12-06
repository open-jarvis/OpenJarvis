"""Harness² component tree load, validate, fingerprint, and skill-trigger repair."""

from __future__ import annotations

import copy
import hashlib
import shutil
from pathlib import Path
from typing import Any

COMPONENT_FILES = ("system.md", "guardrails.md", "memory.md", "tools.md")

_TREE_DIRS = ("skills", "scripts", "subagents", "plugins")
_ALLOWED_TOP_LEVEL = frozenset({*_TREE_DIRS, *COMPONENT_FILES})

_SKILL_FILENAMES = ("SKILL.md", "skill.md")
_SUBAGENT_PLUGIN_FILENAMES = ("AGENT.md", "agent.md", "PLUGIN.md", "plugin.md")


def always_on_text(tree: dict[str, Any]) -> str:
    return "".join(str(tree.get(name, "")) for name in COMPONENT_FILES)


def repair_skill_triggers(tree: dict[str, Any]) -> dict[str, Any]:
    repaired = copy.deepcopy(tree)
    combined = always_on_text(repaired)
    tools = str(repaired.get("tools.md", ""))
    skills: dict[str, str] = repaired.get("skills") or {}
    for name in skills:
        if name in combined:
            continue
        line = f"- Use skill `{name}` when relevant.\n"
        if name not in tools:
            if tools and not tools.endswith("\n"):
                tools += "\n"
            tools += line
            combined += line
    repaired["tools.md"] = tools
    return repaired


def validate_tree(tree: dict[str, Any], *, always_on_char_cap: int) -> list[str]:
    errors: list[str] = []

    for key in tree:
        if key not in _ALLOWED_TOP_LEVEL:
            errors.append(f"unknown top-level key: {key}")

    for key in _ALLOWED_TOP_LEVEL:
        if key not in tree:
            errors.append(f"missing required key: {key}")

    for name in COMPONENT_FILES:
        if name in tree and not isinstance(tree[name], str):
            errors.append(f"{name} must be a string")

    for dirname in _TREE_DIRS:
        if dirname in tree and not isinstance(tree[dirname], dict):
            errors.append(f"{dirname} must be a dict")

    combined = always_on_text(tree)
    if len(combined) > always_on_char_cap:
        errors.append(
            f"always-on text exceeds cap ({len(combined)} > {always_on_char_cap})",
        )

    skills: dict[str, Any] = tree.get("skills") or {}
    for name in skills:
        if name not in combined:
            errors.append(f"skill {name!r} not referenced in always-on text")

    scripts: dict[str, Any] = tree.get("scripts") or {}
    for filename, source in scripts.items():
        if not filename.endswith(".py"):
            errors.append(f"scripts/{filename}: must be a .py file")
            continue
        if not isinstance(source, str):
            errors.append(f"scripts/{filename}: source must be a string")
            continue
        try:
            compile(source, filename, "exec")
        except SyntaxError as exc:
            errors.append(f"scripts/{filename}: compile failed: {exc}")

    return errors


def _canonical_entries(tree: dict[str, Any]) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for name in COMPONENT_FILES:
        entries.append((name, str(tree.get(name, ""))))
    for skill_name in sorted((tree.get("skills") or {}).keys()):
        entries.append((f"skills/{skill_name}/SKILL.md", str(tree["skills"][skill_name])))
    for script_name in sorted((tree.get("scripts") or {}).keys()):
        entries.append((f"scripts/{script_name}", str(tree["scripts"][script_name])))
    for sub_name in sorted((tree.get("subagents") or {}).keys()):
        entries.append((f"subagents/{sub_name}.md", str(tree["subagents"][sub_name])))
    for plugin_name in sorted((tree.get("plugins") or {}).keys()):
        entries.append((f"plugins/{plugin_name}.md", str(tree["plugins"][plugin_name])))
    return entries


def fingerprint(tree: dict[str, Any]) -> str:
    digest = hashlib.sha256()
    for path, content in _canonical_entries(tree):
        digest.update(path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(content.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def _read_skill_file(skill_dir: Path) -> str | None:
    for fname in _SKILL_FILENAMES:
        candidate = skill_dir / fname
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8")
    return None


def _read_named_slot(slot_dir: Path, preferred_names: tuple[str, ...]) -> str | None:
    for fname in preferred_names:
        candidate = slot_dir / fname
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8")
    for md in sorted(slot_dir.glob("*.md")):
        return md.read_text(encoding="utf-8")
    return None


def load_tree(path: Path | str) -> dict[str, str | dict]:
    root = Path(path)
    if not root.is_dir():
        raise FileNotFoundError(f"tree directory not found: {root}")

    for entry in root.iterdir():
        if entry.name.startswith("."):
            continue
        if entry.name not in _ALLOWED_TOP_LEVEL:
            raise ValueError(f"unknown tree entry: {entry.name}")

    tree: dict[str, str | dict] = {}
    for name in COMPONENT_FILES:
        component_path = root / name
        if not component_path.is_file():
            raise FileNotFoundError(f"missing component file: {component_path}")
        tree[name] = component_path.read_text(encoding="utf-8")

    skills: dict[str, str] = {}
    skills_dir = root / "skills"
    if skills_dir.is_dir():
        for skill_dir in sorted(skills_dir.iterdir()):
            if not skill_dir.is_dir():
                raise ValueError(f"unexpected file under skills/: {skill_dir.name}")
            body = _read_skill_file(skill_dir)
            if body is not None:
                skills[skill_dir.name] = body
    tree["skills"] = skills

    scripts: dict[str, str] = {}
    scripts_dir = root / "scripts"
    if scripts_dir.is_dir():
        for py_file in sorted(scripts_dir.glob("*.py")):
            scripts[py_file.name] = py_file.read_text(encoding="utf-8")
    tree["scripts"] = scripts

    subagents: dict[str, str] = {}
    subagents_dir = root / "subagents"
    if subagents_dir.is_dir():
        for slot_dir in sorted(subagents_dir.iterdir()):
            if not slot_dir.is_dir():
                raise ValueError(f"unexpected file under subagents/: {slot_dir.name}")
            body = _read_named_slot(slot_dir, _SUBAGENT_PLUGIN_FILENAMES[:2])
            if body is not None:
                subagents[slot_dir.name] = body
    tree["subagents"] = subagents

    plugins: dict[str, str] = {}
    plugins_dir = root / "plugins"
    if plugins_dir.is_dir():
        for slot_dir in sorted(plugins_dir.iterdir()):
            if not slot_dir.is_dir():
                raise ValueError(f"unexpected file under plugins/: {slot_dir.name}")
            body = _read_named_slot(slot_dir, _SUBAGENT_PLUGIN_FILENAMES[2:])
            if body is not None:
                plugins[slot_dir.name] = body
    tree["plugins"] = plugins

    return tree


def _prune_children(parent: Path, keep_names: set[str]) -> None:
    if not parent.is_dir():
        return
    for child in parent.iterdir():
        if child.name not in keep_names:
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()


def write_tree(path: Path | str, tree: dict[str, Any]) -> None:
    root = Path(path)
    root.mkdir(parents=True, exist_ok=True)

    for name in COMPONENT_FILES:
        (root / name).write_text(str(tree.get(name, "")), encoding="utf-8")

    skills_dir = root / "skills"
    skills_dir.mkdir(exist_ok=True)
    skill_names = set((tree.get("skills") or {}).keys())
    _prune_children(skills_dir, skill_names)
    for skill_name, body in sorted((tree.get("skills") or {}).items()):
        skill_path = skills_dir / skill_name
        skill_path.mkdir(exist_ok=True)
        (skill_path / "SKILL.md").write_text(str(body), encoding="utf-8")

    scripts_dir = root / "scripts"
    scripts_dir.mkdir(exist_ok=True)
    script_names = set((tree.get("scripts") or {}).keys())
    _prune_children(scripts_dir, script_names)
    for filename, body in sorted((tree.get("scripts") or {}).items()):
        (scripts_dir / filename).write_text(str(body), encoding="utf-8")

    subagents_dir = root / "subagents"
    subagents_dir.mkdir(exist_ok=True)
    subagent_names = set((tree.get("subagents") or {}).keys())
    _prune_children(subagents_dir, subagent_names)
    for name, body in sorted((tree.get("subagents") or {}).items()):
        slot = subagents_dir / name
        slot.mkdir(exist_ok=True)
        (slot / "agent.md").write_text(str(body), encoding="utf-8")

    plugins_dir = root / "plugins"
    plugins_dir.mkdir(exist_ok=True)
    plugin_names = set((tree.get("plugins") or {}).keys())
    _prune_children(plugins_dir, plugin_names)
    for name, body in sorted((tree.get("plugins") or {}).items()):
        slot = plugins_dir / name
        slot.mkdir(exist_ok=True)
        (slot / "plugin.md").write_text(str(body), encoding="utf-8")