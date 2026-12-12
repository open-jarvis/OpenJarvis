"""Tests for the Piper TTS backend (piper itself is mocked)."""

from __future__ import annotations

import sys
import types

import pytest

from openjarvis.core.registry import TTSRegistry


@pytest.fixture
def fake_piper(monkeypatch):
    calls = {"load": [], "download": [], "length_scale": []}

    class SynthesisConfig:
        def __init__(self, length_scale=None):
            self.length_scale = length_scale

    class FakeVoice:
        def synthesize_wav(self, text, wav_file, syn_config=None):
            calls["length_scale"].append(syn_config.length_scale)
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(22050)
            wav_file.writeframes(b"\x00\x00" * 2205)

    class PiperVoice:
        @staticmethod
        def load(path, use_cuda=False):
            calls["load"].append(str(path))
            return FakeVoice()

    def download_voice(name, download_dir):
        calls["download"].append(name)
        (download_dir / f"{name}.onnx").write_bytes(b"x")
        (download_dir / f"{name}.onnx.json").write_text("{}")

    piper = types.ModuleType("piper")
    piper.PiperVoice = PiperVoice
    piper.SynthesisConfig = SynthesisConfig
    dl = types.ModuleType("piper.download_voices")
    dl.download_voice = download_voice
    monkeypatch.setitem(sys.modules, "piper", piper)
    monkeypatch.setitem(sys.modules, "piper.download_voices", dl)
    return calls


def test_registered():
    from openjarvis.speech.piper_tts import PiperTTSBackend

    TTSRegistry.register_value("piper", PiperTTSBackend)
    assert TTSRegistry.contains("piper")


def test_downloads_once_and_synthesizes_wav(tmp_path, fake_piper):
    from openjarvis.speech.piper_tts import PiperTTSBackend

    backend = PiperTTSBackend(voices_dir=tmp_path)
    assert backend.health()
    result = backend.synthesize("Bonjour", voice_id="fr_FR-tom-medium", speed=2.0)
    backend.synthesize("Encore", voice_id="fr_FR-tom-medium")

    assert fake_piper["download"] == ["fr_FR-tom-medium"]
    assert len(fake_piper["load"]) == 1
    assert fake_piper["length_scale"] == [0.5, 1.0]
    assert result.format == "wav"
    assert result.sample_rate == 22050
    assert result.duration_seconds == pytest.approx(0.1)
    assert result.metadata["backend"] == "piper"


def test_rejects_non_wav(tmp_path, fake_piper):
    from openjarvis.speech.piper_tts import PiperTTSBackend

    with pytest.raises(ValueError):
        PiperTTSBackend(voices_dir=tmp_path).synthesize("x", output_format="mp3")


def test_missing_local_model_path(tmp_path, fake_piper):
    from openjarvis.speech.piper_tts import PiperTTSBackend

    with pytest.raises(RuntimeError, match="not found"):
        PiperTTSBackend(voices_dir=tmp_path).synthesize(
            "x", voice_id=str(tmp_path / "nope.onnx")
        )
