"""Tests for #380 per-invocation persona scope (_resolve_persona)."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from openjarvis.core.config import MemoryFilesConfig
from openjarvis.core.paths import get_config_dir
from openjarvis.prompt.builder import SystemPromptBuilder


def test_empty_persona_passes_through_global_defaults():
    mf = MemoryFilesConfig()
    out = SystemPromptBuilder._resolve_persona(mf)
    assert out.soul_path == mf.soul_path  # unchanged = backward compatible


def test_none_persona_disables_all_files():
    out = SystemPromptBuilder._resolve_persona(MemoryFilesConfig(persona_name="none"))
    assert out.soul_path == "" and out.memory_path == "" and out.user_path == ""


def test_named_persona_resolves_to_personas_dir():
    out = SystemPromptBuilder._resolve_persona(MemoryFilesConfig(persona_name="coder"))
    base = get_config_dir() / "personas" / "coder"
    assert Path(out.soul_path) == base / "SOUL.md"
    assert Path(out.memory_path) == base / "MEMORY.md"
    assert Path(out.user_path) == base / "USER.md"


@pytest.mark.parametrize("bad", ["../etc", "a/b", "..\\win", "/abs", "x/../y"])
def test_path_traversal_rejected(bad):
    with pytest.raises(ValueError):
        SystemPromptBuilder._resolve_persona(MemoryFilesConfig(persona_name=bad))


def test_none_persona_build_does_not_raise(tmp_path, monkeypatch):
    """Regression (#497): `--persona none` resolves to empty file paths; building
    the prompt must not raise IsADirectoryError when those empty paths are read
    (Path("") is "." — reading a directory raised before the empty-path guard).
    """
    import dataclasses

    from openjarvis.core.config import load_config

    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path / "home"))
    cfg = load_config(tmp_path / "missing-config.toml")
    mf = dataclasses.replace(cfg.memory_files, persona_name="none")
    builder = SystemPromptBuilder(
        agent_template=cfg.agent.default_system_prompt or "",
        memory_files_config=mf,
        system_prompt_config=cfg.system_prompt,
    )
    out = builder.build()
    assert isinstance(out, str)


def test_private_persona_isolated_across_requesters_household_and_scheduled_lane(
    tmp_path,
):
    """One reused builder must re-evaluate private persona scope per request."""
    from openjarvis.tools.request_context import request_context

    soul = tmp_path / "SOUL.md"
    memory = tmp_path / "MEMORY.md"
    user = tmp_path / "USER.md"
    soul.write_text("public soul", encoding="utf-8")
    memory.write_text("PRIVATE LOCAL MEMORY", encoding="utf-8")
    user.write_text("PRIVATE LOCAL PROFILE", encoding="utf-8")

    builder = SystemPromptBuilder(
        agent_template="Scoped agent",
        memory_files_config=MemoryFilesConfig(
            soul_path=str(soul),
            memory_path=str(memory),
            user_path=str(user),
        ),
        include_private_persona=True,
    )

    with request_context(requester_id="rest:local", lane="interactive"):
        local_prompt = builder.build()

    assert "PRIVATE LOCAL MEMORY" in local_prompt
    assert "PRIVATE LOCAL PROFILE" in local_prompt

    for requester, lane in (
        ("telegram:user:alice", "interactive"),
        ("telegram:user:bob", "interactive"),
        ("household:shared", "interactive"),
        ("rest:local", "scheduled"),
    ):
        with request_context(
            requester_id=requester,
            owner_id=requester,
            shared_namespace=(
                "household:shared" if requester == "household:shared" else ""
            ),
            lane=lane,
        ):
            isolated_prompt = builder.build()
        assert "PRIVATE LOCAL MEMORY" not in isolated_prompt
        assert "PRIVATE LOCAL PROFILE" not in isolated_prompt


def test_concurrent_builders_do_not_mix_requester_persona(tmp_path):
    from openjarvis.tools.request_context import request_context

    soul = tmp_path / "SOUL.md"
    memory = tmp_path / "MEMORY.md"
    user = tmp_path / "USER.md"
    soul.write_text("public soul", encoding="utf-8")
    memory.write_text("PRIVATE CONCURRENT MEMORY", encoding="utf-8")
    user.write_text("PRIVATE CONCURRENT PROFILE", encoding="utf-8")
    builder = SystemPromptBuilder(
        agent_template="Concurrent agent",
        memory_files_config=MemoryFilesConfig(
            soul_path=str(soul),
            memory_path=str(memory),
            user_path=str(user),
        ),
        include_private_persona=True,
    )

    def build(requester: str) -> tuple[str, str]:
        with request_context(requester_id=requester, lane="interactive"):
            return requester, builder.build()

    with ThreadPoolExecutor(max_workers=8) as pool:
        prompts = list(
            pool.map(
                build,
                [
                    "rest:local",
                    "telegram:user:alice",
                    "rest:local",
                    "telegram:user:bob",
                ]
                * 20,
            )
        )

    for requester, prompt in prompts:
        if requester == "rest:local":
            assert "PRIVATE CONCURRENT MEMORY" in prompt
        else:
            assert "PRIVATE CONCURRENT MEMORY" not in prompt


def test_static_channel_requester_never_implicitly_authorizes_private_persona(tmp_path):
    soul = tmp_path / "SOUL.md"
    memory = tmp_path / "MEMORY.md"
    user = tmp_path / "USER.md"
    soul.write_text("public soul", encoding="utf-8")
    memory.write_text("PRIVATE CHANNEL MEMORY", encoding="utf-8")
    user.write_text("PRIVATE CHANNEL PROFILE", encoding="utf-8")

    builder = SystemPromptBuilder(
        agent_template="Channel agent",
        memory_files_config=MemoryFilesConfig(
            soul_path=str(soul),
            memory_path=str(memory),
            user_path=str(user),
        ),
        include_private_persona=True,
        requester_id="telegram:user:alice",
        lane="interactive",
    )

    assert "PRIVATE CHANNEL MEMORY" not in builder.build()
    assert "PRIVATE CHANNEL PROFILE" not in builder.build()
