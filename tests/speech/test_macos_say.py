"""Tests for the macOS ``say`` TTS backend."""

from __future__ import annotations

import io
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from openjarvis.speech.macos_say import MacOSSayTTSBackend


def _write_fake_wav(cmd: list[str]) -> None:
    out = Path(cmd[cmd.index("-o") + 1])
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(44100)
        wf.writeframes(b"\x00\x00" * 4410)  # 0.1 s of silence
    out.write_bytes(buf.getvalue())


class TestMacOSSayTTS:
    def test_health_without_say(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("shutil.which", lambda _name: None)
        assert MacOSSayTTSBackend().health() is False

    def test_health_with_say(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("shutil.which", lambda _name: "/usr/bin/say")
        assert MacOSSayTTSBackend().health() is True

    def test_synthesize_produces_wav(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("shutil.which", lambda _name: "/usr/bin/say")
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
            calls.append(cmd)
            _write_fake_wav(cmd)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr("subprocess.run", fake_run)

        result = MacOSSayTTSBackend().synthesize(
            "Bonjour", voice_id="Aurélie (Enhanced)", speed=1.0
        )

        assert result.format == "wav"
        assert result.sample_rate == 44100
        assert result.voice_id == "Aurélie (Enhanced)"
        assert result.audio.startswith(b"RIFF")
        assert result.duration_seconds == pytest.approx(0.1, abs=0.02)
        assert calls[0][:2] == ["/usr/bin/say", "-v"]
        assert "Aurélie (Enhanced)" in calls[0]

    def test_empty_text_skips_synthesis(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("shutil.which", lambda _name: "/usr/bin/say")
        called = False

        def fake_run(*_args: object, **_kwargs: object) -> SimpleNamespace:
            nonlocal called
            called = True
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr("subprocess.run", fake_run)

        result = MacOSSayTTSBackend().synthesize("   ")
        assert result.audio == b""
        assert called is False

    def test_failed_say_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("shutil.which", lambda _name: "/usr/bin/say")
        monkeypatch.setattr(
            "subprocess.run",
            lambda *_a, **_k: SimpleNamespace(
                returncode=1, stdout="", stderr="voice not found"
            ),
        )

        with pytest.raises(RuntimeError, match="voice not found"):
            MacOSSayTTSBackend().synthesize("Bonjour")

    def test_available_voices_parses_say_output(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("shutil.which", lambda _name: "/usr/bin/say")
        stdout = (
            "Aurélie (Enhanced)  fr_FR    # Bonjour, je m’appelle Aurélie.\n"
            "Thomas              fr_FR    # Bonjour, je m’appelle Thomas.\n"
        )
        monkeypatch.setattr(
            "subprocess.run",
            lambda *_a, **_k: SimpleNamespace(returncode=0, stdout=stdout, stderr=""),
        )

        assert MacOSSayTTSBackend().available_voices() == [
            "Aurélie (Enhanced)",
            "Thomas",
        ]
