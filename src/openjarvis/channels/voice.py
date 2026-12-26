"""VoiceChannel — always-on local voice assistant channel.

A hands-free channel: the microphone listens continuously for a wake word
(the assistant's name, "Hydro" by default), the utterance that follows is
transcribed locally and dispatched as a :class:`ChannelMessage`, and the
reply produced through the usual ``JarvisSystem.wire_channel`` path is
spoken back through the local TTS backend in :meth:`send`.

Because the processing loop, the agent call and the playback all run on the
channel's own thread, input is naturally gated while the assistant is busy;
frames captured while the assistant was speaking are additionally discarded
by timestamp so Hydro never answers its own voice.
"""

from __future__ import annotations

import logging
import queue
import re
import threading
import time
import uuid
from collections import deque
from enum import Enum
from typing import Any, Dict, List, Optional

from openjarvis.channels._stubs import (
    BaseChannel,
    ChannelHandler,
    ChannelMessage,
    ChannelStatus,
)
from openjarvis.core.config import VoiceChannelConfig
from openjarvis.core.events import EventBus, EventType
from openjarvis.core.registry import ChannelRegistry

logger = logging.getLogger(__name__)

# Replies are spoken sentence by sentence so playback starts after the first
# chunk instead of after the whole reply. Mirrors cli/_voice_chat.py.
_SENTENCE_BREAK = re.compile(r"(?<=[.!?…])\s+")
_MIN_SPEECH_CHUNK_CHARS = 20

# How long after the end of playback input stays ignored, so the tail of the
# assistant's own voice decaying in the room cannot trigger a new turn.
_POST_PLAYBACK_GATE_SECONDS = 0.4


class VoiceState(str, Enum):
    """States of the always-on voice loop."""

    IDLE = "idle"  # listening for the wake word
    LISTENING = "listening"  # recording the utterance after a detection
    PROCESSING = "processing"  # transcribing / waiting for the agent
    SPEAKING = "speaking"  # playing back the reply
    MUTED = "muted"
    ERROR = "error"


def split_for_speech(text: str) -> List[str]:
    """Split a reply into sentence-sized chunks for incremental playback."""
    chunks: List[str] = []
    pending = ""
    for sentence in _SENTENCE_BREAK.split(text.strip()):
        pending = f"{pending} {sentence}".strip()
        if len(pending) >= _MIN_SPEECH_CHUNK_CHARS:
            chunks.append(pending)
            pending = ""
    if pending:
        chunks.append(pending)
    return chunks or [text]


def speakable_text(text: str) -> str:
    """Strip markup that must not be read aloud (markdown, code, links)."""
    text = re.sub(r"```[^\n]*\n?.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", "lien", text)
    # Headings, bullets and quotes at line starts — but never hyphens inside
    # words ("est-il" must survive).
    text = re.sub(r"(?m)^\s*[#>\-+•*]+\s+", "", text)
    text = re.sub(r"[*_]+", "", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


@ChannelRegistry.register("voice")
class VoiceChannel(BaseChannel):
    """Always-on wake-word voice channel running fully on the local machine.

    Parameters
    ----------
    bus:
        Optional event bus for publishing channel events.
    config:
        The full ``JarvisConfig``. STT/TTS backends are resolved from it
        lazily through the usual discovery helpers.
    voice_config:
        Overrides ``config.channel.voice`` when given explicitly.
    capture, wake_backend, stt_backend, tts_backend:
        Injectable dependencies, primarily for tests. When omitted they are
        built from the configuration on first use.
    """

    channel_id = "voice"

    def __init__(
        self,
        *,
        bus: Optional[EventBus] = None,
        config: Any = None,
        voice_config: Optional[VoiceChannelConfig] = None,
        capture: Any = None,
        wake_backend: Any = None,
        stt_backend: Any = None,
        tts_backend: Any = None,
    ) -> None:
        self._bus = bus
        self._config = config
        if voice_config is not None:
            self._voice_cfg = voice_config
        elif config is not None:
            self._voice_cfg = config.channel.voice
        else:
            self._voice_cfg = VoiceChannelConfig()

        self._capture = capture
        self._wake_backend = wake_backend
        self._stt_backend = stt_backend
        self._tts_backend = tts_backend
        self._tts_attempted: set = set()

        self._handlers: List[ChannelHandler] = []
        self._status = ChannelStatus.DISCONNECTED
        self._state = VoiceState.IDLE
        self._stop_event = threading.Event()
        self._started_event = threading.Event()
        self._start_error: Optional[str] = None
        self._thread: Optional[threading.Thread] = None
        self._playback_lock = threading.Lock()

        self._input_gate_until = 0.0
        frame_seconds = 0.08  # 1280 samples at 16 kHz
        self._frame_seconds = frame_seconds
        self._preroll: deque = deque(
            maxlen=max(1, int(self._voice_cfg.preroll_seconds / frame_seconds))
        )
        self._utterance: List[bytes] = []
        self._utterance_started_at = 0.0
        self._speech_started = False
        self._silence_frames = 0
        self._follow_up = False

    # -- connection lifecycle ---------------------------------------------------

    def connect(self) -> None:
        """Start the always-on listening thread."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._started_event.clear()
        self._start_error = None
        self._status = ChannelStatus.CONNECTING
        self._state = VoiceState.IDLE
        self._thread = threading.Thread(
            target=self._run, name="voice-channel", daemon=True
        )
        self._thread.start()
        if not self._started_event.wait(timeout=15):
            self._status = ChannelStatus.ERROR
            logger.error("Voice channel startup timed out")
            return
        if self._start_error is not None:
            self._status = ChannelStatus.ERROR
            logger.error("Voice channel failed to start: %s", self._start_error)

    def disconnect(self) -> None:
        """Stop listening and release the microphone."""
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=5)
        self._thread = None
        self._status = ChannelStatus.DISCONNECTED

    # -- send / receive --------------------------------------------------------

    def send(
        self,
        channel: str,
        content: str,
        *,
        conversation_id: str = "",
        metadata: Dict[str, Any] | None = None,
    ) -> bool:
        """Speak *content* through the local TTS backend. Returns True on success.

        There is a single audio output for this channel, so the destination
        identifier is ignored. Playback is serialized: concurrent callers
        (the voice loop, notifications) wait for the ongoing utterance.
        """
        if not content or not content.strip():
            return True
        if self._status != ChannelStatus.CONNECTED:
            # Speaking only makes sense while the channel runs; this also
            # keeps contract tests on unconnected channels silent.
            return False
        with self._playback_lock:
            self._set_state(VoiceState.SPEAKING)
            try:
                self._speak(content)
                ok = True
            except Exception:
                logger.exception("Voice playback failed")
                ok = False
            finally:
                self._gate_input(_POST_PLAYBACK_GATE_SECONDS)
                self._publish_sent(channel, content, conversation_id)
                # When send() runs on an external thread (notifications), the
                # voice loop is not there to pick the next state.
                if threading.current_thread() is not self._thread and (
                    self._state == VoiceState.SPEAKING
                ):
                    self._set_state(VoiceState.IDLE)
        return ok

    def status(self) -> ChannelStatus:
        """Return the current connection status."""
        return self._status

    def list_channels(self) -> List[str]:
        """Return available channel identifiers."""
        return ["voice"]

    def on_message(self, handler: ChannelHandler) -> None:
        """Register a callback for incoming messages."""
        self._handlers.append(handler)

    # -- voice-specific helpers -------------------------------------------------

    @property
    def voice_state(self) -> VoiceState:
        """The current state of the voice loop."""
        return self._state

    def mute(self) -> None:
        """Stop reacting to the wake word until :meth:`unmute`."""
        self._set_state(VoiceState.MUTED)

    def unmute(self) -> None:
        """Resume wake word detection."""
        if self._state == VoiceState.MUTED:
            self._set_state(VoiceState.IDLE)

    # -- dependency resolution ----------------------------------------------------

    def _get_config(self) -> Any:
        if self._config is None:
            from openjarvis.core.config import load_config

            self._config = load_config()
        return self._config

    def _get_capture(self) -> Any:
        if self._capture is None:
            from openjarvis.speech.capture import MicCapture

            cfg = self._voice_cfg
            self._capture = MicCapture(
                sample_rate=16000,
                device=cfg.input_device or None,
            )
        return self._capture

    def _get_wake(self) -> Any:
        if self._wake_backend is None:
            import openjarvis.speech  # noqa: F401 — trigger registration
            from openjarvis.core.registry import WakeWordRegistry

            cfg = self._voice_cfg
            backend_cls = WakeWordRegistry.get(cfg.wake_backend)
            self._wake_backend = backend_cls(
                model_path=cfg.wake_model_path,
                threshold=cfg.wake_threshold,
            )
        return self._wake_backend

    def _get_stt(self) -> Any:
        if self._stt_backend is None:
            from openjarvis.speech._discovery import get_speech_backend

            self._stt_backend = get_speech_backend(self._get_config())
        return self._stt_backend

    def _get_tts(self) -> Any:
        if self._tts_backend is None:
            from openjarvis.speech._tts_discovery import (
                get_tts_backend,
                voice_preferences,
            )

            preferred, _, _ = voice_preferences(self._get_config())
            self._tts_backend = get_tts_backend(
                preferred, attempted=self._tts_attempted
            )
        return self._tts_backend

    # -- the always-on loop -------------------------------------------------------

    def _run(self) -> None:
        capture = None
        try:
            capture = self._get_capture()
            capture.start()
            # Surface wake model errors at startup rather than per frame.
            wake = self._get_wake()
            if not wake.health():
                detail = getattr(wake, "_last_error", None) or "wake backend unhealthy"
                raise RuntimeError(str(detail))
            self._status = ChannelStatus.CONNECTED
        except Exception as exc:
            self._start_error = str(exc)
            self._state = VoiceState.ERROR
            logger.error("Voice channel startup failed: %s", exc)
            self._started_event.set()
            if capture is not None:
                capture.stop()
            return
        self._started_event.set()
        logger.info(
            "Voice channel listening for the wake word (%s)",
            self._voice_cfg.assistant_name,
        )
        try:
            while not self._stop_event.is_set():
                try:
                    pcm, captured_at = capture.read(timeout=0.5)
                except queue.Empty:
                    continue
                if captured_at < self._input_gate_until:
                    continue
                if self._state == VoiceState.IDLE:
                    self._feed_idle(pcm)
                elif self._state == VoiceState.LISTENING:
                    self._feed_listening(pcm)
        except Exception:
            logger.exception("Voice loop crashed")
            self._state = VoiceState.ERROR
            self._status = ChannelStatus.ERROR
        finally:
            capture.stop()

    def _feed_idle(self, pcm: bytes) -> None:
        self._preroll.append(pcm)
        try:
            detection = self._get_wake().process(pcm)
        except Exception as exc:
            logger.error("Wake word backend error: %s", exc)
            self._state = VoiceState.ERROR
            self._status = ChannelStatus.ERROR
            return
        if detection is None:
            return
        logger.info(
            "Wake word detected: %s (score %.2f)", detection.model, detection.score
        )
        self._get_wake().reset()
        self._begin_listening(follow_up=False)
        if self._voice_cfg.acknowledgement_beep:
            self._beep()
            self._gate_input(0.25)

    def _feed_listening(self, pcm: bytes) -> None:
        from openjarvis.speech.capture import pcm_rms

        self._utterance.append(pcm)
        if pcm_rms(pcm) > self._voice_cfg.silence_threshold:
            self._speech_started = True
            self._silence_frames = 0
        else:
            self._silence_frames += 1

        elapsed = time.monotonic() - self._utterance_started_at
        if not self._speech_started:
            timeout = (
                self._voice_cfg.follow_up_seconds
                if self._follow_up
                else self._voice_cfg.startup_timeout_seconds
            )
            if elapsed >= timeout:
                logger.debug("No speech after wake word — back to idle")
                self._utterance = []
                self._enter_idle()
            return

        silence_elapsed = self._silence_frames * self._frame_seconds
        done = elapsed >= self._voice_cfg.max_utterance_seconds or (
            silence_elapsed >= self._voice_cfg.silence_seconds
        )
        if done:
            frames = self._utterance
            self._utterance = []
            self._handle_utterance(frames)

    def _begin_listening(self, *, follow_up: bool) -> None:
        self._utterance = [] if follow_up else list(self._preroll)
        self._preroll.clear()
        self._utterance_started_at = time.monotonic()
        self._speech_started = False
        self._silence_frames = 0
        self._follow_up = follow_up
        self._set_state(VoiceState.LISTENING)

    def _enter_idle(self) -> None:
        try:
            self._get_wake().reset()
        except Exception:
            logger.debug("Wake reset failed", exc_info=True)
        self._follow_up = False
        self._set_state(VoiceState.IDLE)

    def _handle_utterance(self, frames: List[bytes]) -> None:
        self._set_state(VoiceState.PROCESSING)
        try:
            text = self._transcribe(frames)
        except Exception as exc:
            logger.error("Transcription failed: %s", exc)
            self._enter_idle()
            return
        if self._voice_cfg.strip_wake_word:
            text = self._strip_wake_word(text)
        if not text:
            logger.debug("Nothing transcribed — ignoring")
            self._enter_idle()
            return

        logger.info("Voice input: %s", text)
        message = ChannelMessage(
            channel="voice",
            sender="voice-user",
            content=text,
            message_id=uuid.uuid4().hex,
            conversation_id="voice",
            metadata={"wake_backend": self._voice_cfg.wake_backend},
        )
        for handler in self._handlers:
            try:
                handler(message)
            except Exception:
                logger.exception("Voice message handler error")
        self._after_turn()

    def _after_turn(self) -> None:
        if self._stop_event.is_set():
            return
        if self._voice_cfg.follow_up_seconds > 0:
            self._begin_listening(follow_up=True)
        else:
            self._enter_idle()

    # -- speech in/out ------------------------------------------------------------

    def _transcribe(self, frames: List[bytes]) -> str:
        from openjarvis.speech.capture import frames_to_wav

        stt = self._get_stt()
        if stt is None:
            raise RuntimeError(
                "No speech-to-text backend available — install the speech extras"
            )
        wav = frames_to_wav(frames, sample_rate=16000)
        language = (getattr(self._get_config().speech, "language", "") or "").strip()
        result = stt.transcribe(wav, format="wav", language=language or None)
        return (result.text or "").strip()

    def _strip_wake_word(self, text: str) -> str:
        """Remove a leading wake word left over from the preroll audio."""
        name = re.escape(self._voice_cfg.assistant_name.lower())
        pattern = rf"^\s*(?:hey\s+|dis\s+|ok\s+)?{name}\b\s*[,.!?]?\s*"
        return re.sub(pattern, "", text, flags=re.IGNORECASE).strip()

    def _speak(self, text: str) -> None:
        from openjarvis.speech._tts_discovery import (
            default_voice_for,
            voice_preferences,
        )
        from openjarvis.speech.voice_io import play_wav

        tts = self._get_tts()
        if tts is None:
            raise RuntimeError(
                "No TTS backend available — install the voice extras (kokoro)"
            )
        want_backend, voice_id, speed = voice_preferences(self._get_config())
        active = getattr(tts, "backend_id", "") or ""
        if active != want_backend:
            voice_id = default_voice_for(active)
        synth_kwargs: Dict[str, Any] = {"output_format": "wav", "speed": speed}
        if voice_id:
            synth_kwargs["voice_id"] = voice_id

        for chunk in split_for_speech(speakable_text(text)):
            if not chunk:
                continue
            result = tts.synthesize(chunk, **synth_kwargs)
            play_wav(result.audio, sample_rate=result.sample_rate)

    def _beep(self) -> None:
        """Short acknowledgement tone after a wake word detection."""
        try:
            import numpy as np
            import sounddevice as sd

            sample_rate = 16000
            duration = 0.12
            t = np.linspace(0, duration, int(sample_rate * duration), endpoint=False)
            tone = (0.2 * np.sin(2 * np.pi * 880 * t)).astype("float32")
            sd.play(tone, sample_rate)
            sd.wait()
        except Exception:
            logger.debug("Acknowledgement beep failed", exc_info=True)

    # -- internal helpers -----------------------------------------------------------

    def _gate_input(self, seconds: float) -> None:
        """Ignore audio captured before now + *seconds* (anti-feedback)."""
        self._input_gate_until = max(self._input_gate_until, time.time() + seconds)

    def _set_state(self, state: VoiceState) -> None:
        if self._state is state:
            return
        logger.debug("Voice state: %s -> %s", self._state.value, state.value)
        self._state = state

    def _publish_sent(self, channel: str, content: str, conversation_id: str) -> None:
        """Publish a CHANNEL_MESSAGE_SENT event on the bus."""
        if self._bus is not None:
            self._bus.publish(
                EventType.CHANNEL_MESSAGE_SENT,
                {
                    "channel": channel,
                    "content": content,
                    "conversation_id": conversation_id,
                },
            )


__all__ = ["VoiceChannel", "VoiceState", "speakable_text", "split_for_speech"]
