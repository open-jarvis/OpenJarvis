"""Tests for speech pronunciation overrides."""

from __future__ import annotations

from types import SimpleNamespace

from openjarvis.speech.pronunciation import (
    apply_pronunciations,
    compile_pronunciations,
    pronunciations_from_config,
)


def test_replaces_whole_words_case_insensitively():
    compiled = compile_pronunciations({"Régis": "Réjisse"})
    assert apply_pronunciations("Bonjour Régis !", compiled) == "Bonjour Réjisse !"
    assert apply_pronunciations("RÉGIS, tu es là ?", compiled) == "Réjisse, tu es là ?"


def test_leaves_partial_matches_alone():
    compiled = compile_pronunciations({"Régis": "Réjisse"})
    assert apply_pronunciations("Régisseur", compiled) == "Régisseur"


def test_longest_entry_wins():
    compiled = compile_pronunciations({"Régis": "Réjisse", "Jean-Régis": "Jean-R"})
    assert apply_pronunciations("Salut Jean-Régis", compiled) == "Salut Jean-R"


def test_empty_or_invalid_mapping_is_a_noop():
    assert compile_pronunciations({}) is None
    assert compile_pronunciations(None) is None
    assert compile_pronunciations({"": "x", "a": 3}) is None
    assert apply_pronunciations("Bonjour", None) == "Bonjour"


def test_reads_speech_section():
    config = SimpleNamespace(speech=SimpleNamespace(pronunciations={"GIF": "jif"}))
    compiled = pronunciations_from_config(config)
    assert apply_pronunciations("a GIF", compiled) == "a jif"
    assert pronunciations_from_config(SimpleNamespace()) is None


def test_toml_loads_pronunciations(tmp_path):
    from openjarvis.core.config import load_config

    path = tmp_path / "config.toml"
    path.write_text(
        '[speech]\npronunciations = { "Régis" = "Réjisse" }\n', encoding="utf-8"
    )
    config = load_config(path)
    assert config.speech.pronunciations == {"Régis": "Réjisse"}


def test_voice_session_applies_pronunciations():
    from openjarvis.cli._voice_chat import VoiceSession

    speech = SimpleNamespace(pronunciations={"Régis": "Réjisse"})
    config = SimpleNamespace(speech=speech)
    seen = []

    class Backend:
        def synthesize(self, text, **kwargs):
            seen.append(text)
            return "ok"

    session = VoiceSession(config)
    assert session._synthesize(Backend(), "Merci Régis.", {}) == "ok"
    assert seen == ["Merci Réjisse."]
