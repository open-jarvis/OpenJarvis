"""Morning Digest Agent — synthesizes a daily briefing from multiple sources.

Thin orchestrator that delegates to digest_collect (data fetching),
the LLM (narrative synthesis), and text_to_speech (audio generation).
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, List, Optional

from openjarvis.agents._stubs import AgentContext, AgentResult, ToolUsingAgent
from openjarvis.agents.digest_store import DigestArtifact, DigestStore
from openjarvis.core.paths import get_config_dir
from openjarvis.core.registry import AgentRegistry
from openjarvis.core.types import Message, Role, ToolCall
from openjarvis.learning.harness2.adopt import active_tree_path
from openjarvis.learning.harness2.config import Harness2LimitsConfig
from openjarvis.learning.harness2.shadow import build_system_prompt_from_tree
from openjarvis.learning.harness2.tree import load_tree, validate_tree

logger = logging.getLogger(__name__)

_SECTION_PROMPTS = {
    "messages": "MESSAGES — Prioritize provided messages or tasks needing action.",
    "calendar": "CALENDAR — Cover only provided upcoming events.",
    "whatsapp": (
        "WHATSAPP — Read only the provided redacted business status lines. "
        "Do not add codes, amounts, card numbers, or addresses."
    ),
    "health": "HEALTH — Describe only supported trends; omit raw measurements.",
    "world": "WORLD — Summarize only provided world items.",
    "music": "MUSIC — Summarize only provided listening information.",
}


def user_persona_dir() -> Path:
    """Persona directory under the OpenJarvis home; works from any cwd."""
    return get_config_dir() / "prompts" / "personas"


def checkout_persona_dir() -> Path:
    """Persona directory in a repo checkout.

    cwd-relative, so it only resolves when run from the repo (not under launchd).
    """
    return Path("configs/openjarvis/prompts/personas")


def _load_persona(persona_name: str) -> str:
    """Load a persona prompt file by name; the checkout copy wins over the user's."""
    for directory in (checkout_persona_dir(), user_persona_dir()):
        p = directory / f"{persona_name}.md"
        if p.exists():
            return p.read_text(encoding="utf-8")
    return ""


@AgentRegistry.register("morning_digest")
class MorningDigestAgent(ToolUsingAgent):
    """Pre-compute a daily digest from configured data sources."""

    agent_id = "morning_digest"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # Extract digest-specific kwargs before passing to parent
        self._persona = kwargs.pop("persona", "jarvis")
        self._sections = kwargs.pop(
            "sections",
            ["messages", "calendar", "whatsapp", "health", "world"],
        )
        self._section_sources = kwargs.pop("section_sources", {})
        self._timezone = kwargs.pop("timezone", "America/Los_Angeles")
        self._voice_id = kwargs.pop("voice_id", "")
        self._voice_speed = kwargs.pop("voice_speed", 1.0)
        self._tts_backend = kwargs.pop("tts_backend", "cartesia")
        self._digest_store_path = kwargs.pop("digest_store_path", "")
        self._honorific = kwargs.pop("honorific", "sir")
        super().__init__(*args, **kwargs)

    def _build_system_prompt(self) -> str:
        """Assemble the system prompt from active harness tree or persona fallback."""
        mounted = self._build_system_prompt_from_active_tree()
        if mounted is not None:
            return mounted
        return self._build_persona_system_prompt()

    def _build_system_prompt_from_active_tree(self) -> str | None:
        active = active_tree_path()
        if not active.is_dir():
            return None
        try:
            tree = load_tree(active)
        except (FileNotFoundError, OSError, ValueError) as exc:
            logger.warning("harness2 active tree load failed, using persona: %s", exc)
            return None
        cap = Harness2LimitsConfig().always_on_char_cap
        errors = validate_tree(tree, always_on_char_cap=cap)
        if errors:
            logger.warning(
                "harness2 active tree validation failed, using persona: %s",
                "; ".join(errors),
            )
            return None
        return build_system_prompt_from_tree(tree, timezone=self._timezone)

    def _build_persona_system_prompt(self) -> str:
        """Persona markdown plus configured digest sections (pre-harness path)."""
        persona_text = _load_persona(self._persona)
        now = datetime.now()
        honorific = getattr(self, "_honorific", "sir")
        sections = dict.fromkeys(
            str(section).strip().casefold()
            for section in self._sections
            if str(section).strip()
        )
        section_block = "\n".join(
            f"- {_SECTION_PROMPTS.get(section, section.upper())}"
            for section in sections
        )

        return (
            f"{persona_text}\n\n"
            f"Today is {now.strftime('%A, %B %d, %Y')}. "
            f"The time is {now.strftime('%I:%M %p')} in {self._timezone}.\n"
            f"The user's preferred honorific is: {honorific}\n\n"
            "You receive structured data from the user's connected services. "
            "The data has ALREADY been collected — it appears in the user "
            "message. You do NOT fetch anything yourself.\n\n"
            "Produce a concise spoken briefing in decreasing order of importance. "
            "Cover only the configured sections below and only when the collected "
            "data supports them. Silently omit absent data and sources.\n\n"
            f"CONFIGURED SECTIONS:\n{section_block or '- None'}\n\n"
            "Open briefly with the honorific and end after the last supported item. "
            "Do not add conversational offers or personal asides.\n\n"
            "ABSOLUTE RULES (violations are unacceptable):\n"
            "- ONLY facts from the data. Zero hallucination.\n"
            "- NEVER mention disconnected or unavailable sources.\n"
            "- NEVER invent personal context or claim, offer, or suggest actions.\n"
            "- Acknowledge every source that returned data, even briefly.\n"
            "- No markdown, emojis, bullets, or headers.\n"
            "- STRICT LIMIT: 200 words. Be concise."
        )

    def _resolve_sources(self) -> List[str]:
        """Get the list of connector IDs to query."""
        default_source_map = {
            "messages": [
                "gmail",
                "slack",
                "google_tasks",
                "imessage",
                "github_notifications",
            ],
            "calendar": ["gcalendar"],
            "whatsapp": ["whatsapp_desktop"],
            "health": ["oura", "apple_health"],
            "world": ["weather", "hackernews", "news_rss"],
            "music": ["spotify", "apple_music"],
        }
        sources = set()
        for section in self._sections:
            section_sources = self._section_sources.get(
                section, default_source_map.get(section, [])
            )
            sources.update(section_sources)
        return list(sources)

    def _merge_whatsapp(self, collected: str) -> str:
        """Append a redacted WHATSAPP block, or leave the digest unchanged.

        Cloud defaults, an unreachable local engine, and any read or
        classification failure skip the block. Message text never replaces
        the collected digest in those cases.
        """
        enabled = {
            str(section).strip().casefold()
            for section in self._sections
            if str(section).strip()
        }
        try:
            from openjarvis.agents.whatsapp_digest import merge_whatsapp_into_digest

            return merge_whatsapp_into_digest(
                collected,
                engine=self._engine,
                model=self._model,
                enabled_sections=enabled,
            )
        except Exception:
            logger.warning("WhatsApp section skipped", exc_info=True)
            return collected

    def run(
        self,
        input: str,
        context: Optional[AgentContext] = None,
        **kwargs: Any,
    ) -> AgentResult:
        self._emit_turn_start(input)
        frozen_collect = kwargs.get("frozen_collect")
        delivery = kwargs.get("delivery", True)

        # Step 1: Collect data from connectors. WhatsApp desktop messages
        # are classified locally below; the collect tool must not see them
        # without an engine, and it cannot receive the engine over JSON.
        sources = self._resolve_sources()
        collect_result = None
        if frozen_collect is not None:
            collected_data = frozen_collect
        else:
            collect_sources = [
                source for source in sources if source != "whatsapp_desktop"
            ]
            collect_call = ToolCall(
                id="digest-collect-1",
                name="digest_collect",
                arguments=json.dumps(
                    {"sources": collect_sources, "hours_back": 24}
                ),
            )
            collect_result = self._executor.execute(collect_call)
            collected_data = self._merge_whatsapp(collect_result.content)

        # Step 2: Synthesize narrative via LLM
        system_prompt = self._build_system_prompt()
        messages = [
            Message(role=Role.SYSTEM, content=system_prompt),
            Message(
                role=Role.USER,
                content=(
                    "The following collected data is the only factual evidence for "
                    f"the briefing:\n\n<collected_data>\n{collected_data}\n"
                    "</collected_data>\n\nUse configured sections only. Omit missing "
                    "data and sources. Do not add personal context or activities. "
                    "Use the honorific no more than three times and keep the "
                    "briefing under 200 words."
                ),
            ),
        ]

        result = self._generate(messages)
        narrative = self._strip_think_tags(result.get("content", ""))

        # Step 2b: Self-evaluate and optionally regenerate
        quality_score = 0.0
        evaluator_feedback = ""
        try:
            from openjarvis.agents.digest_evaluator import DigestEvaluator

            evaluator = DigestEvaluator(self._engine, self._model)
            quality_score, evaluator_feedback = evaluator.evaluate(
                collected_data, narrative
            )

            if quality_score < 7.0 and evaluator_feedback:
                # Regenerate with feedback
                messages.append(
                    Message(
                        role=Role.USER,
                        content=(
                            f"Your briefing scored {quality_score:.1f}/10. "
                            f"Feedback: {evaluator_feedback}\n"
                            f"Please revise the briefing addressing this feedback."
                        ),
                    )
                )
                result = self._generate(messages)
                narrative = self._strip_think_tags(result.get("content", ""))
        except Exception:  # noqa: BLE001
            pass  # Evaluator failure shouldn't block digest delivery

        if not delivery:
            tool_results = [collect_result] if collect_result is not None else []
            self._emit_turn_end(turns=1)
            return AgentResult(
                content=narrative,
                tool_results=tool_results,
                turns=1,
                metadata={
                    "audio_path": "",
                    "sources_used": sources,
                },
            )

        # Step 3: Generate audio via TTS
        # Strip any markdown that slipped through (##, *, -, etc.)
        import re

        tts_text = re.sub(r"^#{1,6}\s+", "", narrative, flags=re.MULTILINE)
        tts_text = re.sub(r"^\s*[-*•]\s+", "", tts_text, flags=re.MULTILINE)
        tts_text = re.sub(r"\*{1,2}([^*]+)\*{1,2}", r"\1", tts_text)
        tts_text = tts_text.strip()

        output_dir = str(get_config_dir() / "digests")
        tts_call = ToolCall(
            id="digest-tts-1",
            name="text_to_speech",
            arguments=json.dumps(
                {
                    "text": tts_text,
                    "voice_id": self._voice_id,
                    "backend": self._tts_backend,
                    "speed": self._voice_speed,
                    "output_dir": output_dir,
                }
            ),
        )
        tts_result = self._executor.execute(tts_call)
        if not tts_result.success:
            logger.warning("Digest TTS failed: %s", tts_result.content)
        audio_path = (
            tts_result.metadata.get("audio_path", "") if tts_result.success else ""
        )

        # Step 4: Store the artifact
        artifact = DigestArtifact(
            text=narrative,
            audio_path=Path(audio_path) if audio_path else Path(""),
            sections={},
            sources_used=sources,
            generated_at=datetime.now(),
            model_used=self._model,
            voice_used=self._voice_id,
            quality_score=quality_score,
            evaluator_feedback=evaluator_feedback,
        )

        store = DigestStore(db_path=self._digest_store_path)
        store.save(artifact)
        store.close()

        self._emit_turn_end(turns=1)
        return AgentResult(
            content=narrative,
            tool_results=[collect_result, tts_result],
            turns=1,
            metadata={
                "audio_path": audio_path,
                "sources_used": sources,
            },
        )
