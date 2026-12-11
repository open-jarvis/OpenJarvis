"""``jarvis discord`` -- voice calls with Jarvis over Discord."""

from __future__ import annotations

import logging

import click
from rich.console import Console


@click.group()
def discord() -> None:
    """Talk to Jarvis in a Discord voice channel."""


def _configure_logging(debug: bool) -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    # discord.py logs every gateway event at INFO; keep the bridge's own lines.
    logging.getLogger("discord").setLevel(logging.WARNING)
    # The CLI caps the "openjarvis" logger at WARNING, which hid every call
    # log ("Heard", "Turn timing") from the journal.
    logging.getLogger("openjarvis.discord_voice").setLevel(
        logging.DEBUG if debug else logging.INFO
    )
    if debug:
        # Not discord.gateway: at DEBUG it logs the voice session key.
        logging.getLogger("discord.voice_state").setLevel(logging.DEBUG)


@discord.command("serve")
@click.option(
    "--test-call",
    default="",
    metavar="TEXT",
    help="Ring once right after connecting and say TEXT (to try it out).",
)
@click.option("--debug", is_flag=True, help="Verbose voice/encryption logs.")
def serve(test_call: str, debug: bool) -> None:
    """Run the Discord voice bot (calls you ahead of calendar events)."""
    from openjarvis.core.config import load_config
    from openjarvis.discord_voice import DiscordVoiceError
    from openjarvis.discord_voice.credentials import load_token

    _configure_logging(debug)
    config = load_config()
    try:
        from openjarvis.discord_voice.bridge import DiscordVoiceBridge

        token = load_token(config.discord_voice.credentials_file)
        bridge = DiscordVoiceBridge(config, test_call=test_call)
        bridge.run(token)
    except DiscordVoiceError as exc:
        raise click.ClickException(str(exc)) from None
    except ImportError as exc:
        raise click.ClickException(
            f"Missing dependency ({exc.name}). Install: "
            "pip install 'discord.py[voice]' discord-ext-voice-recv"
        ) from None


@discord.command("status")
def status() -> None:
    """Check the Discord voice setup without connecting."""
    import importlib.util

    from openjarvis.core.config import load_config
    from openjarvis.discord_voice import DiscordVoiceError
    from openjarvis.discord_voice.credentials import load_token

    console = Console()
    dv = load_config().discord_voice

    def row(ok: bool, label: str, detail: str = "") -> None:
        mark = "[green]✓[/green]" if ok else "[red]✗[/red]"
        console.print(f"{mark} {label}" + (f" [dim]{detail}[/dim]" if detail else ""))

    ids = {
        "server": dv.guild_id,
        "voice channel": dv.voice_channel_id,
        "user": dv.user_id,
    }
    for label, value in ids.items():
        row(str(value).strip().isdigit(), f"{label} ID", str(value) or "not set")
    try:
        load_token(dv.credentials_file)
        row(True, "bot token", dv.credentials_file)
    except DiscordVoiceError as exc:
        row(False, "bot token", str(exc))
    for module in ("discord", "discord.ext.voice_recv", "davey", "nacl"):
        try:
            found = importlib.util.find_spec(module) is not None
        except ModuleNotFoundError:
            found = False
        row(found, f"python package {module}")
    try:
        from openjarvis.discord_voice.bridge import check_dave_compat

        check_dave_compat()
        row(True, "E2EE library compatible")
    except Exception as exc:  # noqa: BLE001
        row(False, "E2EE library compatible", str(exc))
    try:
        import discord as discord_lib

        from openjarvis.discord_voice.bridge import _ensure_opus

        _ensure_opus()
        row(discord_lib.opus.is_loaded(), "libopus")
    except Exception as exc:  # noqa: BLE001
        row(False, "libopus", str(exc))
    from openjarvis.connectors.gcalendar import GCalendarConnector

    row(GCalendarConnector().is_connected(), "Google Calendar connected")
    console.print(
        f"Calls {dv.call_minutes_before} min before events; quiet hours "
        f"{dv.quiet_start}–{dv.quiet_end}; wake word “{dv.wake_word}”."
    )
