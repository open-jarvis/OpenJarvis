"""Tests for the WhatsAppBaileysChannel adapter."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
from io import StringIO
from unittest.mock import MagicMock, patch

import pytest

from openjarvis.channels._stubs import ChannelMessage, ChannelStatus
from openjarvis.channels.whatsapp_baileys import WhatsAppBaileysChannel
from openjarvis.core.events import EventBus, EventType
from openjarvis.core.registry import ChannelRegistry


@pytest.fixture(autouse=True)
def _register_whatsapp_baileys():
    """Re-register after any registry clear."""
    if not ChannelRegistry.contains("whatsapp_baileys"):
        ChannelRegistry.register_value("whatsapp_baileys", WhatsAppBaileysChannel)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


class TestRegistration:
    def test_registry_key(self):
        assert ChannelRegistry.contains("whatsapp_baileys")

    def test_channel_id(self):
        ch = WhatsAppBaileysChannel()
        assert ch.channel_id == "whatsapp_baileys"


# ---------------------------------------------------------------------------
# Init
# ---------------------------------------------------------------------------


class TestInit:
    def test_defaults(self):
        ch = WhatsAppBaileysChannel()
        assert ch._auth_dir == ""
        assert ch._assistant_name == "Jarvis"
        assert ch._assistant_has_own_number is False
        assert ch._require_authorized_senders is True
        assert ch.is_sender_allowed("456@s.whatsapp.net") is False
        assert ch._status == ChannelStatus.DISCONNECTED
        assert ch._process is None
        assert ch._handlers == []

    def test_custom_params(self):
        ch = WhatsAppBaileysChannel(
            auth_dir="/tmp/auth",
            assistant_name="Bot",
            assistant_has_own_number=True,
        )
        assert ch._auth_dir == "/tmp/auth"
        assert ch._assistant_name == "Bot"
        assert ch._assistant_has_own_number is True


# ---------------------------------------------------------------------------
# _ensure_bridge
# ---------------------------------------------------------------------------


class TestEnsureBridge:
    def test_raises_when_node_not_found(self):
        ch = WhatsAppBaileysChannel()
        with patch("shutil.which", return_value=None):
            with pytest.raises(RuntimeError, match="Node.js is required"):
                ch._ensure_bridge()

    def test_uses_locked_ci_install(self, tmp_path):
        ch = WhatsAppBaileysChannel()
        ch._runtime_dir = tmp_path
        bridge_dir = tmp_path / "dist"
        bridge_dir.mkdir()
        (bridge_dir / "bridge.js").write_text("// bridge")

        with (
            patch("shutil.which", return_value="/usr/bin/npm"),
            patch("subprocess.run") as mock_run,
        ):
            bridge_js = ch._ensure_bridge()

        assert (tmp_path / "package-lock.json").exists()
        assert bridge_js.exists()
        command = mock_run.call_args.args[0]
        assert command[:2] == ["npm", "ci"]

    def test_stale_runtime_lock_is_replaced_by_source_content(self, tmp_path):
        source = tmp_path / "source"
        source.mkdir()
        (source / "package.json").write_text('{"name":"bridge"}')
        source_lock = source / "package-lock.json"
        source_lock.write_text('{"lockfileVersion":3,"expected":"source"}')
        (source / "dist").mkdir()
        (source / "dist" / "bridge.js").write_text("// bridge")

        runtime = tmp_path / "runtime"
        runtime.mkdir()
        (runtime / "node_modules").mkdir()
        runtime_lock = runtime / "package-lock.json"
        runtime_lock.write_text('{"lockfileVersion":3,"stale":true}')
        os.utime(runtime_lock, (2_000_000_000, 2_000_000_000))
        source_hash = hashlib.sha256(source_lock.read_bytes()).hexdigest()
        (runtime / ".package-lock.sha256").write_text(source_hash + "\n")

        ch = WhatsAppBaileysChannel()
        ch._runtime_dir = runtime
        with (
            patch(
                "openjarvis.channels.whatsapp_baileys._BRIDGE_SRC",
                source,
            ),
            patch("shutil.which", return_value="/usr/bin/npm"),
            patch("subprocess.run") as mock_run,
        ):
            ch._ensure_bridge()

        assert runtime_lock.read_text().startswith(
            '{"lockfileVersion":3,"expected":"source"}'
        )
        command = mock_run.call_args.args[0]
        assert command[:2] == ["npm", "ci"]
        assert "--ignore-scripts" in command

    def test_changed_lockfile_reinstalls_existing_node_modules(self, tmp_path):
        source = tmp_path / "source"
        source.mkdir()
        (source / "package.json").write_text('{"name":"bridge"}')
        (source / "package-lock.json").write_text('{"lockfileVersion":3}')
        (source / "dist").mkdir()
        (source / "dist" / "bridge.js").write_text("// bridge")

        runtime = tmp_path / "runtime"
        runtime.mkdir()
        (runtime / "node_modules").mkdir()

        ch = WhatsAppBaileysChannel()
        ch._runtime_dir = runtime
        with (
            patch(
                "openjarvis.channels.whatsapp_baileys._BRIDGE_SRC",
                source,
            ),
            patch("shutil.which", return_value="/usr/bin/npm"),
            patch("subprocess.run") as mock_run,
        ):
            ch._ensure_bridge()

        command = mock_run.call_args.args[0]
        assert command[:2] == ["npm", "ci"]


# ---------------------------------------------------------------------------
# Connect / Disconnect lifecycle
# ---------------------------------------------------------------------------


class TestConnectDisconnect:
    def test_connect_spawns_subprocess(self, tmp_path):
        ch = WhatsAppBaileysChannel()
        ch._runtime_dir = tmp_path

        mock_proc = MagicMock()
        mock_proc.stdin = MagicMock()
        mock_proc.stdout = StringIO("")
        mock_proc.stderr = MagicMock()
        mock_proc.pid = 12345

        bridge_js = tmp_path / "dist" / "bridge.js"
        bridge_js.parent.mkdir(parents=True, exist_ok=True)
        bridge_js.write_text("// bridge")

        with (
            patch("shutil.which", return_value="/usr/bin/node"),
            patch("subprocess.run"),  # npm install
            patch("subprocess.Popen", return_value=mock_proc) as mock_popen,
        ):
            # Pretend node_modules already exists to skip npm install.
            (tmp_path / "node_modules").mkdir()
            ch.connect()

            mock_popen.assert_called_once()
            call_args = mock_popen.call_args
            assert "node" in call_args[0][0][0]
            assert str(bridge_js) in call_args[0][0][1]

        # Cleanup.
        ch._stop_event.set()
        ch._process = None

    def test_connect_sets_error_when_node_missing(self):
        ch = WhatsAppBaileysChannel()
        with patch("shutil.which", return_value=None):
            ch.connect()
            assert ch.status() == ChannelStatus.ERROR

    def test_connect_sets_error_when_npm_missing(self, tmp_path):
        ch = WhatsAppBaileysChannel()
        ch._runtime_dir = tmp_path

        def which(executable):
            return "/usr/bin/node" if executable == "node" else None

        with (
            patch("shutil.which", side_effect=which),
            patch("subprocess.run", side_effect=FileNotFoundError("npm")),
            patch("subprocess.Popen") as mock_popen,
        ):
            ch.connect()

        mock_popen.assert_not_called()
        assert ch.status() == ChannelStatus.ERROR

    def test_disconnect_terminates_process(self):
        ch = WhatsAppBaileysChannel()
        mock_proc = MagicMock()
        mock_proc.stdin = MagicMock()
        ch._process = mock_proc
        ch._status = ChannelStatus.CONNECTED

        ch.disconnect()

        mock_proc.terminate.assert_called_once()
        assert ch.status() == ChannelStatus.DISCONNECTED
        assert ch._process is None

    def test_disconnect_when_not_connected(self):
        ch = WhatsAppBaileysChannel()
        ch.disconnect()
        assert ch.status() == ChannelStatus.DISCONNECTED

    def test_disconnect_kills_process_after_wait_timeout(self):
        ch = WhatsAppBaileysChannel()
        mock_proc = MagicMock()
        mock_proc.stdin = MagicMock()
        mock_proc.wait.side_effect = [subprocess.TimeoutExpired("node", 5), 0]
        ch._process = mock_proc
        ch._status = ChannelStatus.CONNECTED

        ch.disconnect()

        mock_proc.terminate.assert_called_once()
        mock_proc.kill.assert_called_once()


# ---------------------------------------------------------------------------
# Send
# ---------------------------------------------------------------------------


class TestSend:
    def test_send_writes_json_to_stdin(self):
        ch = WhatsAppBaileysChannel()
        mock_proc = MagicMock()
        mock_proc.stdin = MagicMock()
        ch._process = mock_proc
        ch._status = ChannelStatus.CONNECTED

        result = ch.send("123456@s.whatsapp.net", "Hello!")
        assert result is True

        written = mock_proc.stdin.write.call_args[0][0]
        payload = json.loads(written.strip())
        assert payload["type"] == "send"
        assert payload["jid"] == "123456@s.whatsapp.net"
        assert payload["text"] == "Hello!"

    @pytest.mark.parametrize(
        "recipient",
        ["abc123", "+١٢٣٤٥", "123abc", "@"],
    )
    def test_send_rejects_malformed_recipient(self, recipient):
        ch = WhatsAppBaileysChannel()
        mock_proc = MagicMock()
        mock_proc.stdin = MagicMock()
        ch._process = mock_proc
        ch._status = ChannelStatus.CONNECTED

        assert ch.send(recipient, "Hello!") is False
        mock_proc.stdin.write.assert_not_called()

    def test_send_fails_when_not_connected(self):
        ch = WhatsAppBaileysChannel()
        result = ch.send("123456@s.whatsapp.net", "Hello!")
        assert result is False

    def test_send_publishes_event(self):
        bus = EventBus(record_history=True)
        ch = WhatsAppBaileysChannel(bus=bus)
        mock_proc = MagicMock()
        mock_proc.stdin = MagicMock()
        ch._process = mock_proc
        ch._status = ChannelStatus.CONNECTED

        ch.send("123@s.whatsapp.net", "Hi!")
        event_types = [e.event_type for e in bus.history]
        assert EventType.CHANNEL_MESSAGE_SENT in event_types


# ---------------------------------------------------------------------------
# on_message
# ---------------------------------------------------------------------------


class TestOnMessage:
    def test_handler_registration(self):
        ch = WhatsAppBaileysChannel()
        handler = MagicMock()
        ch.on_message(handler)
        assert handler in ch._handlers


# ---------------------------------------------------------------------------
# list_channels / status
# ---------------------------------------------------------------------------


class TestListChannelsAndStatus:
    def test_list_channels(self):
        ch = WhatsAppBaileysChannel()
        assert ch.list_channels() == ["whatsapp_baileys"]

    def test_initial_status(self):
        ch = WhatsAppBaileysChannel()
        assert ch.status() == ChannelStatus.DISCONNECTED


# ---------------------------------------------------------------------------
# _reader_loop + _handle_bridge_event
# ---------------------------------------------------------------------------


class TestReaderLoop:
    def test_parses_message_event(self):
        ch = WhatsAppBaileysChannel(
            allowed_senders="456@s.whatsapp.net",
            require_authorized_senders=True,
        )
        handler = MagicMock()
        ch.on_message(handler)

        event = {
            "type": "message",
            "jid": "123@s.whatsapp.net",
            "sender": "456@s.whatsapp.net",
            "text": "Hello from WhatsApp",
            "message_id": "msg-001",
        }
        ch._handle_bridge_event(event)

        handler.assert_called_once()
        msg: ChannelMessage = handler.call_args[0][0]
        assert msg.channel == "whatsapp_baileys"
        assert msg.sender == "456@s.whatsapp.net"
        assert msg.content == "Hello from WhatsApp"
        assert msg.message_id == "msg-001"
        assert msg.conversation_id == "123@s.whatsapp.net"

    def test_parses_status_connected(self):
        ch = WhatsAppBaileysChannel()
        ch._handle_bridge_event({"type": "status", "status": "connected"})
        assert ch.status() == ChannelStatus.CONNECTED

    def test_parses_status_disconnected(self):
        ch = WhatsAppBaileysChannel()
        ch._status = ChannelStatus.CONNECTED
        ch._handle_bridge_event({"type": "status", "status": "disconnected"})
        assert ch.status() == ChannelStatus.DISCONNECTED

    def test_parses_qr_event(self):
        ch = WhatsAppBaileysChannel()
        ch._handle_bridge_event({"type": "qr", "data": "qr-code-string"})
        assert ch._last_qr == "qr-code-string"

    def test_parses_error_event(self):
        ch = WhatsAppBaileysChannel()
        ch._handle_bridge_event({"type": "error", "message": "something broke"})
        assert ch.status() == ChannelStatus.ERROR

    def test_message_event_publishes_to_bus(self):
        bus = EventBus(record_history=True)
        ch = WhatsAppBaileysChannel(
            allowed_senders="456@s.whatsapp.net",
            require_authorized_senders=True,
            bus=bus,
        )

        ch._handle_bridge_event(
            {
                "type": "message",
                "jid": "123@s.whatsapp.net",
                "sender": "456@s.whatsapp.net",
                "text": "Bus test",
                "message_id": "msg-002",
            }
        )

        event_types = [e.event_type for e in bus.history]
        assert EventType.CHANNEL_MESSAGE_RECEIVED in event_types

    def test_reader_loop_processes_lines(self):
        ch = WhatsAppBaileysChannel()
        ch._stop_event = threading.Event()

        lines = [
            json.dumps({"type": "status", "status": "connected"}) + "\n",
            json.dumps(
                {
                    "type": "message",
                    "jid": "j",
                    "sender": "s",
                    "text": "t",
                    "message_id": "m",
                }
            )
            + "\n",
        ]

        mock_proc = MagicMock()
        mock_proc.stdout = lines
        ch._process = mock_proc

        ch._reader_loop()

        assert ch.status() == ChannelStatus.ERROR
        assert ch._process is None

    def test_reader_loop_eof_marks_bridge_error(self):
        ch = WhatsAppBaileysChannel()
        ch._stop_event = threading.Event()
        mock_proc = MagicMock()
        mock_proc.stdout = []
        ch._process = mock_proc
        ch._status = ChannelStatus.CONNECTED

        ch._reader_loop()

        assert ch.status() == ChannelStatus.ERROR
        assert ch._process is None

    def test_reader_loop_skips_non_json(self):
        ch = WhatsAppBaileysChannel()
        ch._stop_event = threading.Event()

        lines = [
            "not json at all\n",
            json.dumps({"type": "status", "status": "connected"}) + "\n",
        ]

        mock_proc = MagicMock()
        mock_proc.stdout = lines
        ch._process = mock_proc

        ch._reader_loop()

        assert ch.status() == ChannelStatus.ERROR
        assert ch._process is None

    def test_handler_exception_does_not_crash(self):
        ch = WhatsAppBaileysChannel(
            allowed_senders="s",
            require_authorized_senders=True,
        )
        bad_handler = MagicMock(side_effect=ValueError("boom"))
        ch.on_message(bad_handler)

        # Should not raise.
        ch._handle_bridge_event(
            {
                "type": "message",
                "jid": "j",
                "sender": "s",
                "text": "t",
                "message_id": "m",
            }
        )
        bad_handler.assert_called_once()
