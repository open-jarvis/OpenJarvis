"""Piper TTS backend: model resolution, graceful disabling, synthesis wiring.

These tests never import the real ``piper_tts`` package or load a real model;
a stub module is injected into ``sys.modules``.
"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from openjarvis.core.registry import TTSRegistry


class _FakeVoice:
    def __init__(self, model_path: str) -> None:
        self.model_path = model_path
        self.config = types.SimpleNamespace(sample_rate=16000)

    def synthesize_wav(self, text, wav_file, syn_config=None, set_wav_format=True):
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(self.config.sample_rate)
        wav_file.writeframes(b"\x00\x00" * 200)


def _install_fake_piper(monkeypatch, *, synth_config_sink=None):
    """Inject a stub ``piper_tts`` module and return the recorded load calls."""
    loaded: list[str] = []

    def load(model_path):
        loaded.append(str(model_path))
        return _FakeVoice(str(model_path))

    def synthesis_config(**kwargs):
        if synth_config_sink is not None:
            synth_config_sink.update(kwargs)
        return types.SimpleNamespace(**kwargs)

    fake = types.SimpleNamespace(
        PiperVoice=types.SimpleNamespace(load=staticmethod(load)),
        SynthesisConfig=synthesis_config,
    )
    monkeypatch.setitem(sys.modules, "piper_tts", fake)
    return loaded


def _make_voice(tmp_path: Path, stem: str = "it_IT-riccardo-x_low") -> Path:
    model = tmp_path / f"{stem}.onnx"
    model.write_bytes(b"fake-onnx")
    return model


def test_piper_registered():
    from openjarvis.speech.piper_tts import PiperTTSBackend

    TTSRegistry.register_value("piper", PiperTTSBackend)
    assert TTSRegistry.contains("piper")


def test_piper_in_fallback_chain():
    from openjarvis.speech._tts_discovery import (
        BACKEND_DEFAULT_VOICE,
        TTS_BACKEND_ORDER,
        default_voice_for,
    )

    # Local group leads with piper (lighter than kokoro, no torch).
    assert TTS_BACKEND_ORDER[0] == "piper"
    assert default_voice_for("piper") == BACKEND_DEFAULT_VOICE["piper"]


def test_piper_health_false_without_model(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENJARVIS_PIPER_DIR", str(tmp_path))
    monkeypatch.delenv("PIPER_MODEL", raising=False)
    _install_fake_piper(monkeypatch)

    from openjarvis.speech.piper_tts import PiperTTSBackend

    backend = PiperTTSBackend()
    assert backend.health() is False
    assert backend.available_voices() == []


def test_piper_health_true_with_single_model(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENJARVIS_PIPER_DIR", str(tmp_path))
    monkeypatch.delenv("PIPER_MODEL", raising=False)
    _make_voice(tmp_path, "foo")
    _install_fake_piper(monkeypatch)

    from openjarvis.speech.piper_tts import PiperTTSBackend

    backend = PiperTTSBackend()
    assert backend.health() is True
    assert backend.available_voices() == ["foo"]


def test_piper_synthesize_resolves_named_voice(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENJARVIS_PIPER_DIR", str(tmp_path))
    monkeypatch.delenv("PIPER_MODEL", raising=False)
    _make_voice(tmp_path, "foo")
    loaded = _install_fake_piper(monkeypatch)

    from openjarvis.speech.piper_tts import PiperTTSBackend

    result = PiperTTSBackend().synthesize("Ciao", voice_id="foo")

    assert loaded == [str(tmp_path / "foo.onnx")]
    assert result.format == "wav"
    assert result.voice_id == "foo"
    assert result.sample_rate == 16000
    assert result.audio[:4] == b"RIFF"
    assert result.metadata["backend"] == "piper"


def test_piper_synthesize_missing_model_raises(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENJARVIS_PIPER_DIR", str(tmp_path))
    monkeypatch.delenv("PIPER_MODEL", raising=False)
    _install_fake_piper(monkeypatch)

    from openjarvis.speech.piper_tts import PiperTTSBackend

    with pytest.raises(RuntimeError, match="No Piper voice model found"):
        PiperTTSBackend().synthesize("Ciao")


def test_piper_speed_maps_to_length_scale(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENJARVIS_PIPER_DIR", str(tmp_path))
    monkeypatch.delenv("PIPER_MODEL", raising=False)
    _make_voice(tmp_path, "foo")
    sink: dict = {}
    _install_fake_piper(monkeypatch, synth_config_sink=sink)

    from openjarvis.speech.piper_tts import PiperTTSBackend

    PiperTTSBackend().synthesize("Ciao", voice_id="foo", speed=2.0)
    assert sink == {"length_scale": 0.5}


def test_piper_explicit_model_path_wins(monkeypatch, tmp_path):
    explicit = _make_voice(tmp_path, "explicit")
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    _make_voice(other_dir, "ignored")
    monkeypatch.setenv("OPENJARVIS_PIPER_DIR", str(other_dir))
    loaded = _install_fake_piper(monkeypatch)

    from openjarvis.speech.piper_tts import PiperTTSBackend

    result = PiperTTSBackend(model_path=str(explicit)).synthesize("Ciao")
    assert loaded == [str(explicit)]
    assert result.voice_id == "explicit"
