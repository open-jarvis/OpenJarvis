"""Fakes shared by the Discord call tests: no Discord, audio or models."""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from openjarvis.discord_voice import bridge as mod
from openjarvis.discord_voice.conversation import CallConversation
from openjarvis.discord_voice.segmenter import UtteranceSegmenter


class FakeSpeaker:
    """Stands in for TTS and playback: "audio" is the text, as bytes.

    ``on_play(text)`` (sync or async) runs while that text "plays".
    """

    def __init__(self) -> None:
        self.played: list[str] = []
        self.on_play = None

    def synthesize(self, text: str) -> bytes:
        return text.encode()

    async def play(self, call, pcm: bytes) -> None:
        text = pcm.decode()
        self.played.append(text)
        if self.on_play is not None:
            result = self.on_play(text)
            if inspect.isawaitable(result):
                await result


@pytest.fixture
def speaking_bridge(monkeypatch):
    """A bridge whose speech goes to a FakeSpeaker, and a fresh call."""
    b = mod.DiscordVoiceBridge.__new__(mod.DiscordVoiceBridge)
    b.dv = SimpleNamespace(wake_word="Jarvis", follow_up_seconds=10)
    b._loop = None
    speaker = FakeSpeaker()
    monkeypatch.setattr(b, "_synthesize", speaker.synthesize, raising=False)
    monkeypatch.setattr(b, "_play", speaker.play, raising=False)
    call = mod._Call(
        conversation=CallConversation("Jarvis", follow_up_seconds=10),
        segmenter=UtteranceSegmenter(),
    )
    return b, call, speaker
