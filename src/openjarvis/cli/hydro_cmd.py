"""``jarvis hydro`` — hands-free always-on voice assistant.

Runs the wake-word voice loop in the foreground: say the assistant's name,
speak, and hear the reply. Everything (wake word, transcription, inference,
synthesis) runs on the local machine.
"""

from __future__ import annotations

import time

import click
from rich.console import Console

from openjarvis.cli._banner import print_banner
from openjarvis.core.config import load_config


def _check_dependencies(console: Console) -> bool:
    """Report the health of every voice dependency. Returns True if all pass."""
    config = load_config()
    voice_cfg = config.channel.voice
    rows = []

    # Wake word model
    wake_ok = False
    wake_detail = ""
    try:
        import openjarvis.speech  # noqa: F401 — trigger registration
        from openjarvis.core.registry import WakeWordRegistry

        if WakeWordRegistry.contains(voice_cfg.wake_backend):
            backend = WakeWordRegistry.create(
                voice_cfg.wake_backend,
                model_path=voice_cfg.wake_model_path,
                threshold=voice_cfg.wake_threshold,
            )
            wake_ok = backend.health()
            if not wake_ok:
                wake_detail = getattr(backend, "_last_error", "") or "unhealthy"
        else:
            wake_detail = f"unknown backend {voice_cfg.wake_backend!r}"
    except Exception as exc:
        wake_detail = str(exc)
    rows.append(("Wake word", wake_ok, wake_detail or voice_cfg.wake_model_path))

    # Speech-to-text
    stt_ok = False
    stt_detail = ""
    try:
        from openjarvis.speech._discovery import get_speech_backend

        stt = get_speech_backend(config)
        stt_ok = stt is not None and stt.health()
        stt_detail = getattr(stt, "backend_id", "") if stt else "no backend available"
    except Exception as exc:
        stt_detail = str(exc)
    rows.append(("Speech-to-text", stt_ok, stt_detail))

    # Text-to-speech
    tts_ok = False
    tts_detail = ""
    try:
        from openjarvis.speech._tts_discovery import get_tts_backend, voice_preferences

        preferred, voice_id, _ = voice_preferences(config)
        tts = get_tts_backend(preferred, attempted=set())
        tts_ok = tts is not None
        if tts:
            tts_detail = f"{getattr(tts, 'backend_id', '?')} ({voice_id})"
        else:
            tts_detail = "no backend available"
    except Exception as exc:
        tts_detail = str(exc)
    rows.append(("Text-to-speech", tts_ok, tts_detail))

    # Microphone
    mic_ok = False
    mic_detail = ""
    try:
        import sounddevice as sd

        sd.check_input_settings(samplerate=16000, channels=1, dtype="int16")
        mic_ok = True
        mic_detail = str(sd.query_devices(kind="input")["name"])
    except Exception as exc:
        mic_detail = str(exc)
    rows.append(("Microphone", mic_ok, mic_detail))

    for name, ok, detail in rows:
        icon = "[green]OK[/green]" if ok else "[red]FAIL[/red]"
        console.print(f"  {icon}  {name:<16} [dim]{detail}[/dim]")
    return all(ok for _, ok, _ in rows)


@click.command("hydro")
@click.option(
    "--agent",
    "agent_name",
    default=None,
    help="Agent handling voice turns (default: channel.default_agent config).",
)
@click.option(
    "--check",
    is_flag=True,
    default=False,
    help="Verify wake word/STT/TTS/microphone health and exit.",
)
def hydro(agent_name: str | None, check: bool) -> None:
    """Start Hydro, the hands-free voice assistant (Ctrl+C to stop)."""
    console = Console()
    config = load_config()
    voice_cfg = config.channel.voice

    if check:
        console.print("[bold]Voice dependency check[/bold]")
        healthy = _check_dependencies(console)
        raise SystemExit(0 if healthy else 1)

    print_banner()
    if not voice_cfg.wake_model_path:
        console.print(
            "[red]No wake word model configured.[/red]\n"
            "Train one for "
            f"{voice_cfg.assistant_name!r} with the livekit-wakeword CLI, then set:\n\n"
            "  [channel.voice]\n"
            '  wake_model_path = "~/.openjarvis/wake_words/hydro.onnx"\n\n'
            "See docs/user-guide/voice-assistant.md for the training steps."
        )
        raise SystemExit(1)

    from openjarvis.channels.voice import VoiceChannel
    from openjarvis.system import SystemBuilder

    builder = SystemBuilder(config)
    effective_agent = agent_name or config.channel.default_agent or ""
    if effective_agent:
        builder.agent(effective_agent)

    console.print("[dim]Loading inference engine and agent…[/dim]")
    try:
        system = builder.build()
    except Exception as exc:
        console.print(f"[red]Failed to build the system: {exc}[/red]")
        raise SystemExit(1) from None

    channel = VoiceChannel(bus=system.bus, config=config)
    system.wire_channel(channel)

    console.print("[dim]Starting the microphone…[/dim]")
    channel.connect()
    from openjarvis.channels._stubs import ChannelStatus

    if channel.status() != ChannelStatus.CONNECTED:
        console.print(
            "[red]Voice channel failed to start.[/red] "
            "Run `jarvis hydro --check` for diagnostics."
        )
        channel.disconnect()
        system.close()
        raise SystemExit(1)

    console.print(
        f"[bold green]Hydro is listening.[/bold green] "
        f"Say [bold]{voice_cfg.assistant_name}[/bold] followed by your request. "
        "[dim]Ctrl+C to stop.[/dim]"
    )
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        console.print("\n[dim]Stopping…[/dim]")
    finally:
        channel.disconnect()
        system.close()


__all__ = ["hydro"]
