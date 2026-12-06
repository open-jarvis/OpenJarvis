from openjarvis.learning.harness2.bootstrap import bootstrap_tree
from openjarvis.learning.harness2.tree import _ALLOWED_TOP_LEVEL, validate_tree


def test_bootstrap_has_required_keys():
    tree = bootstrap_tree("jarvis", ["calendar", "messages"], "sir")
    assert set(tree.keys()) == set(_ALLOWED_TOP_LEVEL)


def test_bootstrap_system_contains_honorific_and_sections():
    tree = bootstrap_tree("jarvis", ["calendar", "whatsapp"], "captain")
    system = tree["system.md"]
    assert "captain" in system
    assert "calendar" in system.casefold()
    assert "whatsapp" in system.casefold()


def test_bootstrap_validates_under_default_cap():
    tree = bootstrap_tree(
        "jarvis",
        ["messages", "calendar", "whatsapp", "health", "world", "music"],
        "sir",
    )
    assert not validate_tree(tree, always_on_char_cap=24000)


def test_bootstrap_loads_persona_markdown():
    tree = bootstrap_tree("jarvis", ["calendar"], "sir")
    assert "Jarvis" in tree["system.md"] or "jarvis" in tree["system.md"].casefold()


def test_bootstrap_guardrails_cover_spoken_briefing_rules():
    tree = bootstrap_tree("jarvis", ["calendar"], "sir")
    combined = tree["guardrails.md"].casefold()
    assert "hallucin" in combined or "only facts" in combined or "only report facts" in combined
    assert "200" in tree["guardrails.md"]


def test_bootstrap_tools_reference_collect_payload():
    tools = bootstrap_tree("jarvis", ["calendar"], "sir")["tools.md"].casefold()
    assert "collect" in tools


def test_bootstrap_empty_skill_script_slots():
    tree = bootstrap_tree("jarvis", ["calendar"], "sir")
    assert tree["skills"] == {}
    assert tree["scripts"] == {}
    assert tree["subagents"] == {}
    assert tree["plugins"] == {}