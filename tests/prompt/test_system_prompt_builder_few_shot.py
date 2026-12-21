"""Tests for SystemPromptBuilder skill few-shot injection (Plan 2A)."""

from __future__ import annotations

from openjarvis.core.config import MemoryFilesConfig
from openjarvis.prompt.builder import SystemPromptBuilder


class TestSystemPromptBuilderFewShot:
    def test_no_few_shot_no_section(self):
        builder = SystemPromptBuilder(
            agent_template="You are an agent.",
        )
        prompt = builder.build()
        assert "## Skill Examples" not in prompt

    def test_few_shot_section_appears_in_prompt(self):
        builder = SystemPromptBuilder(
            agent_template="You are an agent.",
            skill_few_shot_examples=[
                "### research-skill\nInput: q1\nOutput: a1",
                "### code-skill\nInput: q2\nOutput: a2",
            ],
        )
        prompt = builder.build()
        assert "## Skill Examples" in prompt
        assert "research-skill" in prompt
        assert "code-skill" in prompt
        assert "Input: q1" in prompt
        assert "Output: a2" in prompt

    def test_empty_few_shot_list_no_section(self):
        builder = SystemPromptBuilder(
            agent_template="You are an agent.",
            skill_few_shot_examples=[],
        )
        prompt = builder.build()
        assert "## Skill Examples" not in prompt


class TestSystemPromptPersonaIsolation:
    def test_local_explicit_private_persona_is_included(self, tmp_path):
        soul = tmp_path / "SOUL.md"
        memory = tmp_path / "MEMORY.md"
        user = tmp_path / "USER.md"
        soul.write_text("local soul", encoding="utf-8")
        memory.write_text("private memory", encoding="utf-8")
        user.write_text("private user", encoding="utf-8")
        builder = SystemPromptBuilder(
            agent_template="Local agent",
            memory_files_config=MemoryFilesConfig(
                soul_path=str(soul),
                memory_path=str(memory),
                user_path=str(user),
            ),
            include_private_persona=True,
        )
        prompt = builder.build()
        assert "local soul" in prompt
        assert "private memory" in prompt
        assert "private user" in prompt

    def test_channel_builder_excludes_private_persona(self, tmp_path):
        soul = tmp_path / "SOUL.md"
        memory = tmp_path / "MEMORY.md"
        user = tmp_path / "USER.md"
        soul.write_text("channel soul", encoding="utf-8")
        memory.write_text("private alice memory", encoding="utf-8")
        user.write_text("private alice profile", encoding="utf-8")
        from openjarvis.tools.request_context import request_context

        builder = SystemPromptBuilder(
            agent_template="Channel agent",
            memory_files_config=MemoryFilesConfig(
                soul_path=str(soul),
                memory_path=str(memory),
                user_path=str(user),
            ),
            include_private_persona=False,
            requester_id="telegram:user:alice",
            lane="interactive",
        )
        with request_context(
            requester_id="telegram:user:alice",
            chat_id="-100",
            lane="interactive",
        ):
            prompt = builder.build()
        assert "channel soul" in prompt
        assert "private alice memory" not in prompt
        assert "private alice profile" not in prompt

    def test_shared_synthetic_and_scheduled_requesters_exclude_private_persona(
        self,
        tmp_path,
    ):
        from openjarvis.tools.request_context import request_context

        memory = tmp_path / "MEMORY.md"
        user = tmp_path / "USER.md"
        memory.write_text("shared secret memory", encoding="utf-8")
        user.write_text("shared secret profile", encoding="utf-8")
        builder = SystemPromptBuilder(
            agent_template="Managed agent",
            memory_files_config=MemoryFilesConfig(
                memory_path=str(memory),
                user_path=str(user),
            ),
        )
        for requester, lane in (
            ("household:shared", "interactive"),
            ("synthetic:worker", "scheduled"),
            ("rest:key:test", "interactive"),
            ("", "interactive"),
        ):
            with request_context(
                requester_id=requester,
                lane=lane,
            ):
                prompt = builder.build()
            assert "shared secret memory" not in prompt
            assert "shared secret profile" not in prompt
