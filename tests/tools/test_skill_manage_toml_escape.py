"""skill_manage create must write valid TOML whatever the field contents."""

from __future__ import annotations

from pathlib import Path

import pytest

from openjarvis.skills.loader import load_skill
from openjarvis.tools.skill_manage import SkillManageTool

TRICKY = [
    'Say "hi" to the user',
    r"Path C:\new\dir",
    "line one\nline two",
    "it's a 'quoted' value",
    r"C:\temp\new",
    "mixed \\ \" \n \t and '",
]


@pytest.mark.parametrize("text", TRICKY)
def test_description_round_trips(tmp_path: Path, text: str) -> None:
    tool = SkillManageTool(skills_dir=tmp_path)
    result = tool.execute(action="create", name="tricky", description=text)
    assert result.success

    manifest = load_skill(tmp_path / "tricky.toml")
    assert manifest.name == "tricky"
    assert manifest.description == text


@pytest.mark.parametrize("text", TRICKY)
def test_step_fields_round_trip(tmp_path: Path, text: str) -> None:
    tool = SkillManageTool(skills_dir=tmp_path)
    result = tool.execute(
        action="create",
        name="tricky_steps",
        description="ok",
        steps=[
            {
                "tool_name": "think",
                "arguments_template": text,
                "output_key": text,
            }
        ],
    )
    assert result.success

    manifest = load_skill(tmp_path / "tricky_steps.toml")
    assert len(manifest.steps) == 1
    assert manifest.steps[0].tool_name == "think"
    assert manifest.steps[0].arguments_template == text
    assert manifest.steps[0].output_key == text


@pytest.mark.parametrize("value", [5, {"q": "{a}"}, None])
def test_non_string_step_fields_load_as_strings(tmp_path: Path, value: object) -> None:
    tool = SkillManageTool(skills_dir=tmp_path)
    result = tool.execute(
        action="create",
        name="typed",
        description="ok",
        steps=[{"tool_name": "think", "arguments_template": value}],
    )
    assert result.success

    manifest = load_skill(tmp_path / "typed.toml")
    assert isinstance(manifest.steps[0].arguments_template, str)
    assert manifest.steps[0].arguments_template == str(value)
