"""Bootstrap a harness tree from the current morning-digest persona assembly."""

from __future__ import annotations

from openjarvis.agents.morning_digest import _SECTION_PROMPTS, _load_persona

_GUARDRAILS = """\
ABSOLUTE RULES (violations are unacceptable):
- ONLY facts from the collected data. Zero hallucination.
- NEVER mention disconnected or unavailable sources.
- NEVER invent personal context or claim, offer, or suggest actions.
- Acknowledge every source that returned data, even briefly.
- No markdown, emojis, bullets, or headers — this is spoken aloud.
- STRICT LIMIT: 200 words. Be concise.
- Open briefly with the honorific and end after the last supported item.
- Do not add conversational offers or personal asides.
"""

_TOOLS = """\
Data usage:
- Structured service data is delivered in the user message as a frozen collect payload.
- The collect step has ALREADY run; do not fetch or call connectors during synthesis.
- Cover only configured sections when the payload supports them.
- Silently omit absent data and empty sections; never mention missing sources.
- Prioritize items in decreasing order of importance within the word limit.
"""


def _normalized_sections(sections: list[str]) -> list[str]:
    seen: dict[str, None] = {}
    for section in sections:
        key = str(section).strip().casefold()
        if key:
            seen[key] = None
    return list(seen)


def _section_block(sections: list[str]) -> str:
    lines = [
        f"- {_SECTION_PROMPTS.get(section, section.upper())}"
        for section in _normalized_sections(sections)
    ]
    return "\n".join(lines) if lines else "- None"


def bootstrap_tree(persona: str, sections: list[str], honorific: str) -> dict:
    """Build an initial component tree from persona markdown and digest settings."""
    persona_text = _load_persona(persona)
    section_block = _section_block(sections)
    honorific = str(honorific).strip() or "sir"

    system_md = (
        f"{persona_text.rstrip()}\n\n"
        f"The user's preferred honorific is: {honorific}\n\n"
        "You receive structured data from the user's connected services. "
        "The data has ALREADY been collected — it appears in the user "
        "message. You do NOT fetch anything yourself.\n\n"
        "Produce a concise spoken briefing in decreasing order of importance. "
        "Cover only the configured sections below and only when the collected "
        "data supports them. Silently omit absent data and sources.\n\n"
        f"CONFIGURED SECTIONS:\n{section_block}\n"
    )

    return {
        "system.md": system_md,
        "guardrails.md": _GUARDRAILS,
        "memory.md": "",
        "tools.md": _TOOLS,
        "skills": {},
        "scripts": {},
        "subagents": {},
        "plugins": {},
    }