"""The user's time zone reaches system prompts."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from openjarvis.core.config import SystemPromptConfig
from openjarvis.prompt.builder import SystemPromptBuilder
from openjarvis.prompt.time_context import (
    current_time_section,
    reset_request_timezone,
    set_request_timezone,
    valid_timezone,
)

NOW = datetime(2026, 11, 6, 8, 54, tzinfo=timezone.utc)


@pytest.fixture
def request_tz():
    tokens = []

    def _set(name):
        tokens.append(set_request_timezone(name))

    yield _set
    for token in reversed(tokens):
        reset_request_timezone(token)


def test_request_zone_converts_utc_to_local(request_tz) -> None:
    request_tz("Africa/Cairo")
    section = current_time_section(now=NOW)
    assert "Africa/Cairo (UTC+02:00)" in section
    assert "2026-11-06 10:54" in section
    assert "Unless the user asks otherwise" in section
    assert "Preserve date-only values and all-day event dates" in section


def test_request_zone_beats_config(request_tz) -> None:
    request_tz("Asia/Tokyo")
    assert "Asia/Tokyo (UTC+09:00)" in current_time_section("Africa/Cairo", now=NOW)


def test_config_zone_used_without_request_zone() -> None:
    section = current_time_section("America/New_York", now=NOW)
    assert "America/New_York (UTC-05:00)" in section
    assert "2026-11-06 03:54" in section


def test_unknown_zones_are_ignored(request_tz) -> None:
    assert valid_timezone("Not/AZone") is None
    assert valid_timezone("../../etc/passwd") is None
    request_tz("Not/AZone")
    assert "Europe/Berlin" in current_time_section("Europe/Berlin", now=NOW)


def test_builder_appends_time_after_cached_prefix(tmp_path, request_tz) -> None:
    request_tz("Africa/Cairo")
    builder = SystemPromptBuilder(
        "You are Jarvis.", system_prompt_config=SystemPromptConfig()
    )
    prompt = builder.build()
    assert prompt.startswith("You are Jarvis.\n\n## Current Time")
    assert "Africa/Cairo" in prompt
    names = [s.name for s in builder.sections()]
    assert names[-1] == "current_time"


def test_builder_can_turn_time_off() -> None:
    cfg = SystemPromptConfig(include_current_time=False)
    builder = SystemPromptBuilder("You are Jarvis.", system_prompt_config=cfg)
    assert builder.build() == "You are Jarvis."
    assert builder.current_time_section() == ""


@pytest.mark.parametrize("enabled", [True, False])
def test_time_settings_loaded_from_config(tmp_path, enabled):
    from openjarvis.core.config import load_config

    path = tmp_path / "config.toml"
    path.write_text(
        '[system_prompt]\ntimezone = "America/New_York"\n'
        f"include_current_time = {str(enabled).lower()}\n"
    )
    config = load_config(path)
    builder = SystemPromptBuilder("Jarvis", system_prompt_config=config.system_prompt)
    if enabled:
        assert "America/New_York" in builder.current_time_section()
    else:
        assert builder.build() == "Jarvis"


def test_background_runs_use_config_without_a_request() -> None:
    token = set_request_timezone("Africa/Cairo")
    reset_request_timezone(token)
    assert "Europe/Berlin" in current_time_section("Europe/Berlin", now=NOW)


@pytest.mark.parametrize(
    ("zone", "now", "offset", "local"),
    [
        (
            "America/New_York",
            datetime(2026, 7, 6, 8, 54, tzinfo=timezone.utc),
            "UTC-04:00",
            "2026-07-06 04:54",
        ),
        ("Asia/Kolkata", NOW, "UTC+05:30", "2026-11-06 14:24"),
        ("America/St_Johns", NOW, "UTC-03:30", "2026-11-06 05:24"),
    ],
)
def test_dst_and_fractional_offsets(zone, now, offset, local):
    section = current_time_section(zone, now=now)
    assert offset in section
    assert local in section


# --- clock out of the system prompt (prompt-cache friendly) -------------------


def test_section_without_clock_keeps_zone_and_rules() -> None:
    section = current_time_section("Africa/Cairo", now=NOW, clock=False)
    assert "Africa/Cairo (UTC+02:00)" in section
    assert "Unless the user asks otherwise" in section
    assert "10:54" not in section


def test_clock_note_has_local_time_and_zone() -> None:
    from openjarvis.prompt.time_context import current_time_note

    note = current_time_note("Africa/Cairo", now=NOW)
    assert "2026-11-06 10:54" in note
    assert "Friday" in note


def test_builder_without_clock_is_stable_across_minutes(monkeypatch) -> None:
    import openjarvis.prompt.time_context as tc

    builder = SystemPromptBuilder(
        "You are Jarvis.", system_prompt_config=SystemPromptConfig()
    )
    monkeypatch.setattr(tc, "_now", lambda zone: NOW)
    first = builder.build(clock=False)
    monkeypatch.setattr(tc, "_now", lambda zone: NOW.replace(minute=59))
    assert builder.build(clock=False) == first
    assert "## Current Time" in first


def test_agent_puts_clock_on_latest_user_message() -> None:
    from unittest.mock import MagicMock

    from openjarvis.agents.orchestrator import OrchestratorAgent
    from openjarvis.core.types import Role

    builder = SystemPromptBuilder(
        "You are Jarvis.", system_prompt_config=SystemPromptConfig()
    )
    agent = OrchestratorAgent(
        MagicMock(), "m", prompt_builder=builder, temperature=0.7, max_tokens=64
    )
    messages = agent._build_messages("What time is it?")
    system, user = messages[0], messages[-1]
    assert system.role == Role.SYSTEM and user.role == Role.USER
    assert "## Current Time" in system.content
    assert "current local time is" not in system.content
    assert user.content.startswith("What time is it?")
    assert "Current local time:" in user.content


def test_agent_without_time_leaves_user_message_alone() -> None:
    from unittest.mock import MagicMock

    from openjarvis.agents.orchestrator import OrchestratorAgent

    cfg = SystemPromptConfig(include_current_time=False)
    builder = SystemPromptBuilder("You are Jarvis.", system_prompt_config=cfg)
    agent = OrchestratorAgent(
        MagicMock(), "m", prompt_builder=builder, temperature=0.7, max_tokens=64
    )
    assert agent._build_messages("hi")[-1].content == "hi"


# --- memory files edited while the agent is running ---------------------------


def test_builder_picks_up_edited_memory_files(tmp_path) -> None:
    from openjarvis.core.config import MemoryFilesConfig
    from openjarvis.prompt.builder import memory_files_changed

    memory = tmp_path / "MEMORY.md"
    memory.write_text("Likes tea.", encoding="utf-8")
    builder = SystemPromptBuilder(
        "You are Jarvis.",
        memory_files_config=MemoryFilesConfig(
            soul_path=str(tmp_path / "SOUL.md"),
            memory_path=str(memory),
            user_path=str(tmp_path / "USER.md"),
        ),
        system_prompt_config=SystemPromptConfig(include_current_time=False),
    )
    assert "Likes tea." in builder.build()
    memory.write_text("Likes coffee.", encoding="utf-8")
    # Plain writes stay frozen (prompt-cache stability)...
    assert "Likes tea." in builder.build()
    # ...until an edit through the Memory page announces the change.
    memory_files_changed()
    prompt = builder.build()
    assert "Likes coffee." in prompt and "Likes tea." not in prompt
    (tmp_path / "USER.md").write_text("Name: Nikos", encoding="utf-8")
    memory_files_changed()
    assert "## User Profile\n\nName: Nikos" in builder.build()
