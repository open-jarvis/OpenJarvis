"""Tests for tool description override loading."""

from __future__ import annotations

from pathlib import Path

import pytest

from openjarvis.tools import description_loader


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    description_loader.clear_cache()
    yield
    description_loader.clear_cache()


def _write(tmp_path: Path, text: str) -> None:
    tools_dir = tmp_path / "tools"
    tools_dir.mkdir(parents=True, exist_ok=True)
    (tools_dir / "descriptions.toml").write_text(text, encoding="utf-8")


def test_missing_file_returns_empty() -> None:
    assert description_loader._load_overrides() == {}
    assert description_loader.get_tool_description_override("think") is None


def test_basic_overrides(tmp_path: Path) -> None:
    _write(
        tmp_path,
        '[web_search]\ndescription = "Search the web"\n\n'
        "[llm]\ndescription = 'Call a sub-LM'\n",
    )
    assert description_loader.get_tool_description_override("web_search") == (
        "Search the web"
    )
    assert description_loader.get_tool_description_override("llm") == "Call a sub-LM"
    assert description_loader.get_tool_description_override("missing") is None


def test_escaped_quotes_and_newlines_are_decoded(tmp_path: Path) -> None:
    _write(
        tmp_path,
        '[a]\ndescription = "Say \\"hi\\" to the user"\n\n'
        '[b]\ndescription = "Line one\\nLine two"\n',
    )
    overrides = description_loader._load_overrides()
    assert overrides["a"] == 'Say "hi" to the user'
    assert overrides["b"] == "Line one\nLine two"


def test_trailing_comment_is_not_part_of_value(tmp_path: Path) -> None:
    _write(tmp_path, '[calc]\ndescription = "Math # kept" # dropped\n')
    assert description_loader._load_overrides() == {"calc": "Math # kept"}


def test_empty_and_non_string_descriptions_ignored(tmp_path: Path) -> None:
    _write(
        tmp_path,
        '[a]\ndescription = ""\n\n[b]\ndescription = 5\n\n[c]\nother = "x"\n',
    )
    assert description_loader._load_overrides() == {}


def test_invalid_toml_returns_empty(tmp_path: Path) -> None:
    _write(tmp_path, "[broken\ndescription = ")
    assert description_loader._load_overrides() == {}


def test_result_is_cached_until_cleared(tmp_path: Path) -> None:
    _write(tmp_path, '[a]\ndescription = "first"\n')
    assert description_loader.get_tool_description_override("a") == "first"
    _write(tmp_path, '[a]\ndescription = "second"\n')
    assert description_loader.get_tool_description_override("a") == "first"
    description_loader.clear_cache()
    assert description_loader.get_tool_description_override("a") == "second"
