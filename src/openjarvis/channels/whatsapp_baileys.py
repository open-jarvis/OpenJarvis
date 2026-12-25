"""WhatsAppBaileysChannel -- bidirectional WhatsApp messaging via Baileys protocol.

Spawns a Node.js subprocess that runs the Baileys bridge (JSON-line protocol
on stdio).  The bridge handles QR-code authentication, message sending, and
incoming-message forwarding.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from openjarvis.channels._stubs import (
    BaseChannel,
    ChannelHandler,
    ChannelMessage,
    ChannelStatus,
)
from openjarvis.core.events import EventBus, EventType
from openjarvis.core.paths import get_config_dir
from openjarvis.core.registry import ChannelRegistry

logger = logging.getLogger(__name__)

# Path to the bundled bridge shipped inside the package.
# In editable installs this lives next to this file; in wheel installs
# it is placed under _node_modules/ to avoid namespace package conflicts.
_BRIDGE_SRC = Path(__file__).resolve().parent / "whatsapp_baileys_bridge"
if not _BRIDGE_SRC.exists():
    _BRIDGE_SRC = (
        Path(__file__).resolve().parents[2]
        / "_node_modules"
        / "whatsapp_baileys_bridge"
    )

# Default runtime directory (npm install + auth state).
_DEFAULT_RUNTIME_DIR = get_config_dir() / "whatsapp_baileys_bridge"

# Voice-note files written by the bridge are named ``<uuid4>.ogg``.
_AUDIO_FILE_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.ogg$"
)
# Maximum number of downloaded voice notes waiting for transcription.
_AUDIO_QUEUE_SIZE = 8

AudioApprover = Callable[[str, str], bool]
AudioTranscriber = Callable[[Path], str]


@ChannelRegistry.register("whatsapp_baileys")
class WhatsAppBaileysChannel(BaseChannel):
    """Bidirectional WhatsApp channel using the Baileys protocol.

    Communicates with a Node.js bridge subprocess over JSON-line stdio.

    Parameters
    ----------
    auth_dir:
        Directory for Baileys auth state persistence.  Defaults to
        ``~/.openjarvis/whatsapp_baileys_bridge/auth``.
    assistant_name:
        Display name used by the assistant in conversations.
    assistant_has_own_number:
        If ``True`` the assistant has a dedicated WhatsApp number and will
        not filter out its own messages.
    bus:
        Optional event bus for publishing channel events.
    audio_dir:
        Directory for temporary voice-note files.  Voice notes are **disabled**
        unless ``audio_dir``, ``audio_approver`` and ``audio_transcriber`` are
        all provided.  The directory is created with mode ``0700`` and any
        leftover files are removed on :meth:`connect`.
    audio_approver:
        ``callable(jid, sender) -> bool``.  Called when a voice note is
        *offered* by the bridge, before anything is downloaded.  Only senders
        for which it returns ``True`` are downloaded.  There is no default:
        without an approver no voice note is ever fetched.
    audio_transcriber:
        ``callable(path) -> str`` turning a downloaded voice-note file
        (Ogg/Opus) into text.  The text is delivered to the registered handlers
        like a normal text message, with ``metadata={"voice": True}``.  The
        file is deleted right after the call, also when it raises.
    """

    channel_id = "whatsapp_baileys"

    def __init__(
        self,
        *,
        auth_dir: str = "",
        assistant_name: str = "Jarvis",
        assistant_has_own_number: bool = False,
        bus: Optional[EventBus] = None,
        audio_dir: str = "",
        audio_approver: Optional[AudioApprover] = None,
        audio_transcriber: Optional[AudioTranscriber] = None,
    ) -> None:
        self._auth_dir = auth_dir
        self._assistant_name = assistant_name
        self._assistant_has_own_number = assistant_has_own_number
        self._bus = bus
        self._handlers: List[ChannelHandler] = []
        self._status = ChannelStatus.DISCONNECTED
        self._process: Optional[subprocess.Popen] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._runtime_dir = _DEFAULT_RUNTIME_DIR
        self._last_qr: str = ""
        self._write_lock = threading.Lock()
        self._audio_dir = audio_dir
        self._audio_approver = audio_approver
        self._audio_transcriber = audio_transcriber
        self._audio_queue: "queue.Queue[Path]" = queue.Queue(maxsize=_AUDIO_QUEUE_SIZE)
        self._audio_thread: Optional[threading.Thread] = None
        self._pending_audio_meta: Dict[str, Dict[str, Any]] = {}

    @property
    def _voice_enabled(self) -> bool:
        return bool(
            self._audio_dir and self._audio_approver and self._audio_transcriber
        )

    # -- bridge lifecycle -------------------------------------------------------

    def _ensure_bridge(self) -> Path:
        """Copy bundled bridge to runtime dir and run ``npm install`` if needed.

        Returns the path to ``dist/bridge.js``.

        Raises
        ------
        RuntimeError
            If ``node`` is not found on ``PATH``.
        """
        if shutil.which("node") is None:
            raise RuntimeError(
                "Node.js is required for WhatsAppBaileysChannel but 'node' "
                "was not found on PATH.  Install Node.js 22+ and try again."
            )

        runtime = self._runtime_dir
        runtime.mkdir(parents=True, exist_ok=True)

        # Copy package.json + dist/ from bundled source if not already present,
        # or if the bundled version is newer.
        pkg_dst = runtime / "package.json"
        pkg_src = _BRIDGE_SRC / "package.json"
        if pkg_src.exists() and (
            not pkg_dst.exists() or pkg_src.stat().st_mtime > pkg_dst.stat().st_mtime
        ):
            shutil.copy2(pkg_src, pkg_dst)

        dist_dst = runtime / "dist"
        dist_src = _BRIDGE_SRC / "dist"
        if dist_src.exists():
            if dist_dst.exists():
                shutil.rmtree(dist_dst)
            shutil.copytree(dist_src, dist_dst)

        # Run npm install if node_modules is missing.
        node_modules = runtime / "node_modules"
        if not node_modules.exists():
            logger.info("Running npm install in %s", runtime)
            subprocess.run(
                ["npm", "install", "--production"],
                cwd=str(runtime),
                check=True,
                capture_output=True,
            )

        bridge_js = runtime / "dist" / "bridge.js"
        if not bridge_js.exists():
            raise RuntimeError(
                f"Bridge entry point not found at {bridge_js}.  "
                "Ensure the bridge TypeScript has been compiled."
            )
        return bridge_js

    # -- BaseChannel interface ---------------------------------------------------

    def connect(self) -> None:
        """Spawn the Node.js bridge subprocess and start the reader thread."""
        if self._status == ChannelStatus.CONNECTED:
            return

        self._status = ChannelStatus.CONNECTING

        try:
            bridge_js = self._ensure_bridge()
        except RuntimeError as exc:
            logger.error("Bridge setup failed: %s", exc)
            self._status = ChannelStatus.ERROR
            return

        auth = self._auth_dir or str(self._runtime_dir / "auth")

        self._stop_event.clear()
        env = None
        if self._voice_enabled:
            try:
                self._prepare_audio_dir()
            except OSError:
                logger.exception("Voice notes disabled: cannot prepare audio_dir")
            else:
                env = {**os.environ, "WA_AUDIO_DIR": self._audio_dir}
                self._start_audio_worker()

        try:
            popen_kwargs: Dict[str, Any] = {}
            if env is not None:
                popen_kwargs["env"] = env
            self._process = subprocess.Popen(
                ["node", str(bridge_js), "--auth-dir", auth],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                **popen_kwargs,
            )
            self._reader_thread = threading.Thread(
                target=self._reader_loop,
                daemon=True,
            )
            self._reader_thread.start()
            logger.info(
                "WhatsApp Baileys bridge started (pid=%s)",
                self._process.pid,
            )
        except Exception:
            logger.exception("Failed to start bridge subprocess")
            self._status = ChannelStatus.ERROR

    def disconnect(self) -> None:
        """Send disconnect command to the bridge and terminate the subprocess."""
        self._stop_event.set()

        if self._process is not None and self._process.stdin is not None:
            try:
                self._write_command({"type": "disconnect"})
            except Exception:
                logger.debug("Could not send disconnect command", exc_info=True)

        if self._process is not None:
            try:
                self._process.terminate()
                self._process.wait(timeout=5.0)
            except Exception:
                logger.debug("Bridge process termination error", exc_info=True)
            self._process = None

        if self._reader_thread is not None:
            self._reader_thread.join(timeout=5.0)
            self._reader_thread = None

        self._status = ChannelStatus.DISCONNECTED

    def send(
        self,
        channel: str,
        content: str,
        *,
        conversation_id: str = "",
        metadata: Dict[str, Any] | None = None,
    ) -> bool:
        """Send a message to a WhatsApp JID via the bridge subprocess."""
        if self._process is None or self._status != ChannelStatus.CONNECTED:
            logger.warning("Cannot send: bridge not connected")
            return False

        try:
            self._write_command(
                {
                    "type": "send",
                    "jid": channel,
                    "text": content,
                }
            )
            self._publish_sent(channel, content, conversation_id)
            return True
        except Exception:
            logger.debug("WhatsApp Baileys send failed", exc_info=True)
            return False

    def status(self) -> ChannelStatus:
        """Return the current connection status."""
        return self._status

    def list_channels(self) -> List[str]:
        """Return available channel identifiers."""
        return ["whatsapp_baileys"]

    def on_message(self, handler: ChannelHandler) -> None:
        """Register a callback for incoming messages."""
        self._handlers.append(handler)

    # -- internal helpers -------------------------------------------------------

    def _write_command(self, cmd: Dict[str, Any]) -> None:
        """Write a JSON-line command to the bridge's stdin."""
        if self._process is None or self._process.stdin is None:
            raise RuntimeError("Bridge process not running")
        line = json.dumps(cmd, separators=(",", ":")) + "\n"
        # Commands come from several threads (callers, reader thread for audio
        # approvals); keep JSON lines from interleaving.
        with self._write_lock:
            self._process.stdin.write(line)
            self._process.stdin.flush()

    def _reader_loop(self) -> None:
        """Background thread: read JSON lines from bridge stdout."""
        proc = self._process
        if proc is None or proc.stdout is None:
            return

        try:
            for raw_line in proc.stdout:
                if self._stop_event.is_set():
                    break

                line = raw_line.strip()
                if not line:
                    continue

                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    logger.debug("Non-JSON line from bridge: %s", line)
                    continue

                self._handle_bridge_event(event)
        except Exception:
            if not self._stop_event.is_set():
                logger.debug("Reader loop error", exc_info=True)
                self._status = ChannelStatus.ERROR

    def _handle_bridge_event(self, event: Dict[str, Any]) -> None:
        """Dispatch a single JSON event from the bridge."""
        event_type = event.get("type", "")

        if event_type == "status":
            new_status = event.get("status", "")
            if new_status == "connected":
                self._status = ChannelStatus.CONNECTED
                logger.info("WhatsApp Baileys bridge connected")
            elif new_status == "disconnected":
                self._status = ChannelStatus.DISCONNECTED

        elif event_type == "qr":
            self._last_qr = event.get("data", "")
            logger.info("WhatsApp QR code received -- scan to authenticate")

        elif event_type == "message":
            self._dispatch(
                ChannelMessage(
                    channel="whatsapp_baileys",
                    sender=event.get("sender", ""),
                    content=event.get("text", ""),
                    message_id=event.get("message_id", ""),
                    conversation_id=event.get("jid", ""),
                )
            )

        elif event_type == "audio_offer":
            self._handle_audio_offer(event)

        elif event_type == "audio":
            self._handle_audio_file(event)

        elif event_type == "audio_error":
            logger.warning(
                "Voice-note download failed: %r", str(event.get("code", ""))[:20]
            )

        elif event_type == "error":
            logger.error("Bridge error: %s", event.get("message", "unknown"))
            self._status = ChannelStatus.ERROR

    def _dispatch(self, cm: ChannelMessage) -> None:
        """Deliver a message to all handlers and publish it on the event bus."""
        for handler in self._handlers:
            try:
                handler(cm)
            except Exception:
                logger.exception("WhatsApp Baileys handler error")
        if self._bus is not None:
            self._bus.publish(
                EventType.CHANNEL_MESSAGE_RECEIVED,
                {
                    "channel": cm.channel,
                    "sender": cm.sender,
                    "content": cm.content,
                    "message_id": cm.message_id,
                },
            )

    # -- voice notes ------------------------------------------------------------

    def _prepare_audio_dir(self) -> None:
        """Create ``audio_dir`` (0700) and remove files left by an earlier run."""
        audio = Path(self._audio_dir)
        audio.mkdir(mode=0o700, parents=True, exist_ok=True)
        audio.chmod(0o700)
        for leftover in audio.iterdir():
            if leftover.is_file() or leftover.is_symlink():
                leftover.unlink(missing_ok=True)

    def _start_audio_worker(self) -> None:
        if self._audio_thread is not None and self._audio_thread.is_alive():
            return
        self._audio_thread = threading.Thread(
            target=self._audio_worker, name="wa-audio", daemon=True
        )
        self._audio_thread.start()

    def _handle_audio_offer(self, event: Dict[str, Any]) -> None:
        """Ask the approver; only then tell the bridge to download."""
        if not self._voice_enabled:
            return
        ref = str(event.get("ref", ""))
        jid = str(event.get("jid", ""))
        sender = str(event.get("sender", ""))
        try:
            approved = bool(self._audio_approver(jid, sender))  # type: ignore[misc]
        except Exception:
            logger.exception("audio_approver raised; voice note rejected")
            return
        if not approved or self._audio_queue.full():
            return
        try:
            self._write_command({"type": "download_audio", "ref": ref})
        except Exception:
            logger.debug("Could not request voice-note download", exc_info=True)

    def _handle_audio_file(self, event: Dict[str, Any]) -> None:
        """Validate a downloaded file and queue it for transcription."""
        if not self._voice_enabled:
            return
        audio_dir = Path(self._audio_dir).resolve()
        path = Path(str(event.get("path", "")))
        # Only touch files the bridge could have created: ``<uuid4>.ogg`` directly
        # inside audio_dir.  Anything else is ignored.
        if not _AUDIO_FILE_RE.match(path.name) or path.parent.resolve() != audio_dir:
            logger.warning("Ignoring voice note with unexpected path")
            return
        # Re-check the approver (defense in depth: sender comes from the bridge).
        jid = str(event.get("jid", ""))
        sender = str(event.get("sender", ""))
        try:
            ok = bool(self._audio_approver(jid, sender))  # type: ignore[misc]
        except Exception:
            ok = False
        if not ok:
            path.unlink(missing_ok=True)
            return
        self._pending_audio_meta[str(path)] = event
        try:
            self._audio_queue.put_nowait(path)
        except queue.Full:
            self._pending_audio_meta.pop(str(path), None)
            path.unlink(missing_ok=True)

    def _audio_worker(self) -> None:
        """Background thread: transcribe queued voice notes one at a time."""
        while not self._stop_event.is_set():
            try:
                path = self._audio_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            event = self._pending_audio_meta.pop(str(path), {})
            try:
                text = (self._audio_transcriber(path) or "").strip()  # type: ignore[misc]
            except Exception:
                logger.exception("Voice-note transcription failed")
                continue
            finally:
                path.unlink(missing_ok=True)
            if not text:
                continue
            self._dispatch(
                ChannelMessage(
                    channel="whatsapp_baileys",
                    sender=str(event.get("sender", "")),
                    content=text,
                    message_id=str(event.get("ref", "")),
                    conversation_id=str(event.get("jid", "")),
                    metadata={"voice": True, "seconds": event.get("seconds")},
                )
            )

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


__all__ = ["WhatsAppBaileysChannel"]
