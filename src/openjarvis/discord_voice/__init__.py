"""Talk to Jarvis over Discord voice (``jarvis discord serve``).

A bot joins a voice channel on the user's server, pings them, and holds a
spoken conversation with that one user: speech-to-text, the configured agent
with its tools, and text-to-speech. It also rings ahead of calendar events.
"""

from __future__ import annotations


class DiscordVoiceError(RuntimeError):
    """Configuration or connection problem the user has to fix."""


__all__ = ["DiscordVoiceError"]
