"""SkillManageTool — create, list, load, or delete agent-authored skills."""

from __future__ import annotations

from pathlib import Path, PureWindowsPath
from typing import Any, List

import tomlkit

from openjarvis.core.paths import get_config_dir
from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec


@ToolRegistry.register("skill_manage")
class SkillManageTool(BaseTool):
    """Manage agent-authored procedural skills."""

    def __init__(self, skills_dir: Path | str | None = None) -> None:
        if skills_dir is None:
            skills_dir = get_config_dir() / "skills"
        self._skills_dir = Path(skills_dir).expanduser()

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="skill_manage",
            description="Create, list, load, or delete agent-authored skills.",
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["create", "list", "load", "delete"],
                        "description": "Action to perform.",
                    },
                    "name": {
                        "type": "string",
                        "description": "Skill name (for create/load/delete).",
                    },
                    "description": {
                        "type": "string",
                        "description": "Skill description (for create).",
                    },
                    "steps": {
                        "type": "array",
                        "description": (
                            "List of step dicts with tool_name and optional"
                            " arguments_template (for create)."
                        ),
                    },
                },
                "required": ["action"],
            },
            category="skill",
        )

    def _skill_path(self, name: object) -> Path | None:
        """Return a path for a portable skill filename in the managed directory."""
        if (
            not isinstance(name, str)
            or not name.strip()
            or name in (".", "..")
            or name.endswith((".", " "))
            or any(ord(char) < 32 or char in '/\\:*?"<>|' for char in name)
            or PureWindowsPath(f"{name}.toml").is_reserved()
        ):
            return None
        try:
            root = self._skills_dir.resolve()
            path = root / f"{name}.toml"
            if path.is_symlink() or path.resolve().parent != root:
                return None
        except (OSError, RuntimeError):
            return None
        return path

    def execute(self, **params: Any) -> ToolResult:
        action = params.get("action", "list")
        name = params.get("name", "")
        if action == "create":
            return self._create(
                name, params.get("description", ""), params.get("steps", [])
            )
        elif action == "list":
            return self._list()
        elif action == "load":
            return self._load(name)
        elif action == "delete":
            return self._delete(name)
        return ToolResult(
            tool_name=self.spec.name,
            success=False,
            content=f"Unknown action: {action}",
        )

    def _create(self, name: str, description: str, steps: List[dict]) -> ToolResult:
        path = self._skill_path(name)
        if path is None:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Invalid skill name: {name!r}",
            )
        self._skills_dir.mkdir(parents=True, exist_ok=True)
        skill = tomlkit.table()
        skill.add("name", str(name))
        skill.add("description", str(description))
        steps_array = tomlkit.aot()
        for step in steps:
            step_table = tomlkit.table()
            step_table.add("tool_name", str(step.get("tool_name", "")))
            if "arguments_template" in step:
                step_table.add("arguments_template", str(step["arguments_template"]))
            if "output_key" in step:
                step_table.add("output_key", str(step["output_key"]))
            steps_array.append(step_table)
        if steps:
            skill.add("steps", steps_array)
        doc = tomlkit.document()
        doc.add("skill", skill)
        path.write_text(tomlkit.dumps(doc), encoding="utf-8")
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=f"Created skill: {name}",
        )

    def _list(self) -> ToolResult:
        if not self._skills_dir.exists():
            return ToolResult(
                tool_name=self.spec.name,
                success=True,
                content="No skills directory found.",
            )
        skills = []
        for f in sorted(self._skills_dir.glob("*.toml")):
            skills.append(f.stem)
        if not skills:
            return ToolResult(
                tool_name=self.spec.name,
                success=True,
                content="No skills found.",
            )
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content="Available skills:\n" + "\n".join(f"- {s}" for s in skills),
        )

    def _load(self, name: str) -> ToolResult:
        path = self._skill_path(name)
        if path is None:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Invalid skill name: {name!r}",
            )
        if not path.exists():
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Skill not found: {name}",
            )
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=path.read_text(encoding="utf-8"),
        )

    def _delete(self, name: str) -> ToolResult:
        path = self._skill_path(name)
        if path is None:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Invalid skill name: {name!r}",
            )
        if not path.exists():
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Skill not found: {name}",
            )
        path.unlink()
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=f"Deleted skill: {name}",
        )
