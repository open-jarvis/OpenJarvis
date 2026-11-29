"""macOS ``say`` TTS backend — uses the system's built-in voices.

No model to download: ``say`` renders with the voices installed in
System Settings (including the high-quality "Enhanced"/"Premium" ones).
Output is a 16-bit mono WAV at 22.05 kHz, which ``play_wav``, the CLI and the
browser frontend all accept as-is.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import List

from openjarvis.core.registry import TTSRegistry
from openjarvis.speech.tts import TTSBackend, TTSResult

_DEFAULT_VOICE = "Aurélie (Enhanced)"
# ``say``'s default speaking rate, in words per minute.
_DEFAULT_RATE = 175
# 44.1 kHz matches the Mac's default output device: no resampling in PortAudio
# or the browser, which is what produced occasional crackle at 22.05 kHz.
_SAMPLE_RATE = 44100


def _say_binary() -> str | None:
    return shutil.which("say")


@TTSRegistry.register("macos_say")
class MacOSSayTTSBackend(TTSBackend):
    """Text-to-speech through macOS ``say``."""

    backend_id = "macos_say"

    def __init__(self, *, voice: str = "") -> None:
        self._voice = voice or _DEFAULT_VOICE

    def synthesize(
        self,
        text: str,
        *,
        voice_id: str = "",
        speed: float = 1.0,
        output_format: str = "mp3",
    ) -> TTSResult:
        say = _say_binary()
        if say is None:
            raise RuntimeError("macOS `say` not found on PATH")
        voice = (voice_id or self._voice).strip()
        if not text.strip():
            return TTSResult(
                audio=b"",
                format="wav",
                voice_id=voice,
                sample_rate=_SAMPLE_RATE,
            )

        rate = max(80, min(400, int(round(_DEFAULT_RATE * max(0.5, min(2.0, speed))))))
        with tempfile.TemporaryDirectory(prefix="openjarvis-say-") as tmp:
            out = Path(tmp) / "speech.wav"
            cmd = [
                say,
                "-v",
                voice,
                "-r",
                str(rate),
                f"--data-format=LEI16@{_SAMPLE_RATE}",
                "-o",
                str(out),
                text,
            ]
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=120, check=False
            )
            if proc.returncode != 0 or not out.exists() or out.stat().st_size <= 44:
                detail = (proc.stderr or proc.stdout or "").strip()
                raise RuntimeError(
                    f"`say` failed (exit {proc.returncode}, voice {voice!r})"
                    + (f": {detail}" if detail else "")
                )
            audio = out.read_bytes()

        duration = max(0.0, (len(audio) - 44) / (2 * _SAMPLE_RATE))
        return TTSResult(
            audio=audio,
            format="wav",
            duration_seconds=duration,
            voice_id=voice,
            sample_rate=_SAMPLE_RATE,
            metadata={"backend": "macos_say", "rate": rate},
        )

    def available_voices(self) -> List[str]:
        say = _say_binary()
        if say is None:
            return []
        try:
            out = subprocess.run(
                [say, "-v", "?"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            ).stdout
        except Exception:  # noqa: BLE001
            return [_DEFAULT_VOICE]
        voices: List[str] = []
        for line in out.splitlines():
            name = re.split(r"\s{2,}", line.strip(), maxsplit=1)[0].strip()
            if name:
                voices.append(name)
        return voices

    def health(self) -> bool:
        return _say_binary() is not None
