"""WhatsAppBaileysChannel -- bidirectional WhatsApp messaging via Baileys protocol.

Spawns a Node.js subprocess that runs the Baileys bridge (JSON-line protocol
on stdio).  The bridge handles QR-code authentication, message sending, and
incoming-message forwarding.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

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
    """

    channel_id = "whatsapp_baileys"

    def __init__(
        self,
        *,
        auth_dir: str = "",
        assistant_name: str = "Jarvis",
        assistant_has_own_number: bool = False,
        allowed_senders: str = "",
        require_authorized_senders: bool = True,
        bus: Optional[EventBus] = None,
    ) -> None:
        self._auth_dir = auth_dir
        self._assistant_name = assistant_name
        self._assistant_has_own_number = assistant_has_own_number
        self._allowed_senders = allowed_senders or os.environ.get(
            "WHATSAPP_ALLOWED_SENDERS", ""
        )
        self._require_authorized_senders = require_authorized_senders
        self._bus = bus
        self._handlers: List[ChannelHandler] = []
        self._status = ChannelStatus.DISCONNECTED
        self._process: Optional[subprocess.Popen] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._lifecycle_lock = threading.RLock()
        self._runtime_dir = _DEFAULT_RUNTIME_DIR
        self._last_qr: str = ""

    # -- bridge lifecycle -------------------------------------------------------

    def _ensure_bridge(self) -> Path:
        with self._lifecycle_lock:
            return self._ensure_bridge_locked()

    def _ensure_bridge_locked(self) -> Path:
        """Copy bundled bridge to runtime dir and run ``npm install`` if needed.

        Returns the path to ``dist/bridge.js``.

        Raises
        ------
        RuntimeError
            If ``node`` or ``npm`` is unavailable, or npm install fails.
        """
        if shutil.which("node") is None:
            raise RuntimeError(
                "Node.js is required for WhatsAppBaileysChannel but 'node' "
                "was not found on PATH.  Install Node.js 22+ and try again."
            )

        runtime = self._runtime_dir
        runtime.mkdir(parents=True, exist_ok=True)

        # Copy pinned package metadata + dist/ from the bundled source if not
        # already present, or if its content differs.
        pkg_dst = runtime / "package.json"
        pkg_src = _BRIDGE_SRC / "package.json"
        if pkg_src.exists():
            pkg_changed = (
                not pkg_dst.exists() or pkg_dst.read_bytes() != pkg_src.read_bytes()
            )
            if pkg_changed:
                shutil.copy2(pkg_src, pkg_dst)
        lock_dst = runtime / "package-lock.json"
        lock_src = _BRIDGE_SRC / "package-lock.json"
        lock_changed = False
        lock_hash = ""
        if lock_src.exists():
            lock_hash = hashlib.sha256(lock_src.read_bytes()).hexdigest()
            lock_changed = (
                not lock_dst.exists() or lock_dst.read_bytes() != lock_src.read_bytes()
            )
            if lock_changed:
                shutil.copy2(lock_src, lock_dst)

        dist_dst = runtime / "dist"
        dist_src = _BRIDGE_SRC / "dist"
        if dist_src.exists():
            if dist_dst.exists():
                shutil.rmtree(dist_dst)
            shutil.copytree(dist_src, dist_dst)

        # Run npm install if node_modules is missing.
        node_modules = runtime / "node_modules"
        lock_marker = runtime / ".package-lock.sha256"
        marker_hash = ""
        if lock_marker.exists():
            try:
                marker_hash = lock_marker.read_text(encoding="utf-8").strip()
            except OSError:
                marker_hash = ""
        needs_install = (
            not node_modules.exists()
            or lock_changed
            or bool(lock_hash and marker_hash != lock_hash)
        )
        if needs_install:
            if shutil.which("npm") is None:
                raise RuntimeError(
                    "npm is required for WhatsAppBaileysChannel but 'npm' "
                    "was not found on PATH.  Install npm and try again."
                )
            if not lock_dst.exists():
                raise RuntimeError(
                    "WhatsAppBaileysChannel requires a bundled package-lock.json "
                    "for reproducible bridge installation."
                )
            logger.info("Running npm ci in %s", runtime)
            try:
                subprocess.run(
                    [
                        "npm",
                        "ci",
                        "--omit=dev",
                        "--ignore-scripts",
                        "--no-audit",
                        "--no-fund",
                    ],
                    cwd=str(runtime),
                    check=True,
                    capture_output=True,
                )
            except FileNotFoundError as exc:
                raise RuntimeError(
                    "npm is required for WhatsAppBaileysChannel but 'npm' "
                    "could not be executed."
                ) from exc
            except subprocess.CalledProcessError as exc:
                raise RuntimeError(
                    f"npm ci failed in {runtime} with exit code {exc.returncode}."
                ) from exc
            except OSError as exc:
                raise RuntimeError(f"Unable to run npm ci in {runtime}: {exc}") from exc
            if lock_hash:
                lock_marker.write_text(lock_hash + "\n", encoding="utf-8")
                lock_marker.chmod(0o600)

        bridge_js = runtime / "dist" / "bridge.js"
        if not bridge_js.exists():
            raise RuntimeError(
                f"Bridge entry point not found at {bridge_js}.  "
                "Ensure the bridge TypeScript has been compiled."
            )
        return bridge_js

    # -- BaseChannel interface ---------------------------------------------------

    def connect(self) -> None:
        with self._lifecycle_lock:
            self._connect_locked()

    def _connect_locked(self) -> None:
        """Spawn the Node.js bridge subprocess and start the reader thread."""
        if self._process is not None:
            poll = getattr(self._process, "poll", None)
            if callable(poll):
                if poll() is None:
                    if self._status == ChannelStatus.CONNECTED:
                        return
                    self._terminate_process()
                else:
                    self._process = None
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

        try:
            self._stop_event.clear()
            self._process = subprocess.Popen(
                ["node", str(bridge_js), "--auth-dir", auth],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            self._reader_thread = threading.Thread(
                target=self._reader_loop,
                daemon=True,
            )
            self._reader_thread.start()
            self._stderr_thread = threading.Thread(
                target=self._stderr_loop,
                daemon=True,
            )
            self._stderr_thread.start()
            logger.info(
                "WhatsApp Baileys bridge started (pid=%s)",
                self._process.pid,
            )
        except Exception:
            logger.exception("Failed to start bridge subprocess")
            self._status = ChannelStatus.ERROR

    def _terminate_process(self) -> None:
        process = self._process
        if process is None:
            return
        try:
            if process.stdin is not None:
                try:
                    self._write_command({"type": "disconnect"})
                except Exception:
                    pass
            process.terminate()
            try:
                process.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2.0)
        except (OSError, subprocess.SubprocessError):
            logger.debug("Bridge process termination error", exc_info=True)
        finally:
            self._process = None

    def disconnect(self) -> None:
        with self._lifecycle_lock:
            self._disconnect_locked()

    def _disconnect_locked(self) -> None:
        """Send disconnect command to the bridge and terminate the subprocess."""
        self._stop_event.set()

        if self._process is not None and self._process.stdin is not None:
            try:
                self._write_command({"type": "disconnect"})
            except Exception:
                logger.debug("Could not send disconnect command", exc_info=True)

        self._terminate_process()

        if self._reader_thread is not None:
            self._reader_thread.join(timeout=5.0)
            self._reader_thread = None
        if self._stderr_thread is not None:
            self._stderr_thread.join(timeout=5.0)
            self._stderr_thread = None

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
        with self._lifecycle_lock:
            if self._process is None or self._status != ChannelStatus.CONNECTED:
                logger.warning("Cannot send: bridge not connected")
                return False

            try:
                jid = str(channel or "").strip()
                if jid and "@" not in jid:
                    normalized = jid[1:] if jid.startswith("+") else jid
                    if (
                        not normalized
                        or not normalized.isascii()
                        or not normalized.isdigit()
                    ):
                        logger.warning("Cannot send: invalid WhatsApp recipient")
                        return False
                    jid = f"{normalized}@s.whatsapp.net"
                elif jid:
                    recipient, separator, domain = jid.rpartition("@")
                    if not recipient or separator != "@" or not domain:
                        logger.warning("Cannot send: invalid WhatsApp recipient")
                        return False
                else:
                    logger.warning("Cannot send: missing WhatsApp recipient")
                    return False
                self._write_command(
                    {
                        "type": "send",
                        "jid": jid,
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

    def is_sender_allowed(self, sender: str) -> bool:
        """Return whether a WhatsApp sender is authorized."""
        from openjarvis.smart_home.auth import is_sender_allowed

        return is_sender_allowed(
            sender,
            self._allowed_senders,
            require_authorization=self._require_authorized_senders,
        )

    # -- internal helpers -------------------------------------------------------

    def _write_command(self, cmd: Dict[str, Any]) -> None:
        """Write a JSON-line command to the bridge's stdin."""
        if self._process is None or self._process.stdin is None:
            raise RuntimeError("Bridge process not running")
        line = json.dumps(cmd, separators=(",", ":")) + "\n"
        self._process.stdin.write(line)
        self._process.stdin.flush()

    def _stderr_loop(self) -> None:
        """Drain bridge stderr so a noisy subprocess cannot block on a pipe."""
        proc = self._process
        if proc is None or proc.stderr is None:
            return
        try:
            for raw_line in proc.stderr:
                if self._stop_event.is_set():
                    break
                line = str(raw_line).strip()
                if line:
                    logger.warning("WhatsApp bridge stderr: %s", line[:500])
        except Exception:
            if not self._stop_event.is_set():
                logger.debug("WhatsApp bridge stderr drain stopped", exc_info=True)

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
        finally:
            if self._process is proc:
                if self._stop_event.is_set():
                    self._status = ChannelStatus.DISCONNECTED
                else:
                    logger.warning("WhatsApp Baileys bridge exited unexpectedly")
                    self._status = ChannelStatus.ERROR
                with self._lifecycle_lock:
                    if self._process is proc:
                        if not self._stop_event.is_set():
                            try:
                                poll = getattr(proc, "poll", None)
                                if callable(poll):
                                    if poll() is None:
                                        proc.terminate()
                                        try:
                                            proc.wait(timeout=5.0)
                                        except subprocess.TimeoutExpired:
                                            proc.kill()
                                            proc.wait(timeout=2.0)
                            except (OSError, subprocess.SubprocessError):
                                logger.debug(
                                    "Failed to clean up exited Baileys process",
                                    exc_info=True,
                                )
                self._process = None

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
            sender = event.get("sender", "") or event.get("jid", "")
            if not self.is_sender_allowed(sender):
                logger.warning("Rejected unauthorized WhatsApp Baileys sender")
                return
            cm = ChannelMessage(
                channel="whatsapp_baileys",
                sender=sender,
                content=event.get("text", ""),
                message_id=event.get("message_id", ""),
                conversation_id=event.get("jid", ""),
            )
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

        elif event_type == "error":
            logger.error("Bridge error: %s", event.get("message", "unknown"))
            self._status = ChannelStatus.ERROR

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
