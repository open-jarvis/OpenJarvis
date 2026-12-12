"""Load the Discord bot token without ever echoing it."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from openjarvis.discord_voice import DiscordVoiceError

TOKEN_KEY = "DISCORD_BOT_TOKEN"


def load_token(credentials_file: str) -> str:
    """Return the bot token from the environment or ``credentials_file``.

    The file holds ``DISCORD_BOT_TOKEN=<token>`` and must not be readable by
    other users. Error messages never include file contents.
    """
    from_env = os.environ.get(TOKEN_KEY, "").strip()
    if from_env:
        return from_env
    path = Path(credentials_file).expanduser()
    if not path.is_file():
        raise DiscordVoiceError(f"No bot token: set {TOKEN_KEY} or create {path}")
    if path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise DiscordVoiceError(f"{path} is readable by others; run: chmod 600 {path}")
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, sep, value = line.partition("=")
        if sep and key.strip() == TOKEN_KEY:
            token = value.strip().strip("'\"")
            if token:
                return token
    raise DiscordVoiceError(
        f"{path} has no '{TOKEN_KEY}=...' line. Recreate it with: printf "
        f"'{TOKEN_KEY}=%s\\n' 'YOUR_TOKEN' > {path} && chmod 600 {path}"
    )
