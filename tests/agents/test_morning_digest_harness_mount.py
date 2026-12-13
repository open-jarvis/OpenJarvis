"""MorningDigestAgent mounts harness2 trees/active when valid."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from openjarvis.learning.harness2.adopt import active_tree_path
from openjarvis.learning.harness2.bootstrap import bootstrap_tree
from openjarvis.learning.harness2.paths import harness2_root
from openjarvis.learning.harness2.tree import write_tree

_MARKER = "HARNESS2_ACTIVE_TREE_MARKER_8F034"


def _write_active_tree(home: Path, **overrides: str) -> None:
    tree = bootstrap_tree("jarvis", ["calendar"], "sir")
    tree.update(overrides)
    write_tree(active_tree_path(harness2_root(home)), tree)


@pytest.fixture
def harness_home(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    return tmp_path


def test_build_system_prompt_includes_active_tree_marker(harness_home):
    from openjarvis.agents.morning_digest import MorningDigestAgent

    _write_active_tree(harness_home, **{"system.md": f"{_MARKER}\n\nsys body"})

    agent = MorningDigestAgent(
        MagicMock(),
        "test-model",
        tools=[],
        sections=["world"],
    )
    prompt = agent._build_system_prompt()
    assert _MARKER in prompt


def test_build_system_prompt_falls_back_without_active_tree(harness_home):
    from openjarvis.agents.morning_digest import MorningDigestAgent

    agent = MorningDigestAgent(
        MagicMock(),
        "test-model",
        tools=[],
        honorific="captain",
        sections=["whatsapp"],
    )
    prompt = agent._build_system_prompt()
    assert _MARKER not in prompt
    assert "captain" in prompt
    assert "whatsapp" in prompt.casefold()


def test_build_system_prompt_falls_back_when_active_tree_invalid(
    harness_home, caplog
):
    from openjarvis.agents.morning_digest import MorningDigestAgent

    active = active_tree_path(harness2_root(harness_home))
    active.mkdir(parents=True)
    (active / "system.md").write_text("only system, missing other components\n")

    agent = MorningDigestAgent(
        MagicMock(),
        "test-model",
        tools=[],
        honorific="captain",
        sections=["calendar"],
    )
    with caplog.at_level(
        "WARNING", logger="openjarvis.agents.morning_digest"
    ):
        prompt = agent._build_system_prompt()
    assert _MARKER not in prompt
    assert "calendar" in prompt.casefold()
    assert any("harness2" in r.message.casefold() for r in caplog.records)