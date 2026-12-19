"""Tests for the WhatsAppBaileysChannel adapter."""

from __future__ import annotations

import json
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
        ch = WhatsAppBaileysChannel()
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
        ch = WhatsAppBaileysChannel(bus=bus)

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

        assert ch.status() == ChannelStatus.CONNECTED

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

        assert ch.status() == ChannelStatus.CONNECTED

    def test_handler_exception_does_not_crash(self):
        ch = WhatsAppBaileysChannel()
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


# ---------------------------------------------------------------------------
# Sender allow-list
# ---------------------------------------------------------------------------

OWNER = "15550001111"
LID = "123456789012345"


def _event(jid, sender, alt="", text="hi"):
    return {
        "type": "message",
        "jid": jid,
        "sender": sender,
        "sender_alt": alt,
        "text": text,
        "message_id": "m1",
    }


def _channel(tmp_path, allowed=OWNER):
    ch = WhatsAppBaileysChannel(auth_dir=str(tmp_path), allowed_senders=allowed)
    received = []
    ch.on_message(received.append)
    return ch, received


def _map(tmp_path, lid=LID, content=json.dumps(OWNER)):
    (tmp_path / f"lid-mapping-{lid}_reverse.json").write_text(content)


class TestSenderAllowList:
    def test_open_by_default(self, tmp_path):
        ch, got = _channel(tmp_path, allowed="")
        ch._handle_bridge_event(_event("x@g.us", "y@s.whatsapp.net"))
        assert len(got) == 1

    def test_listed_phone_dm_passes(self, tmp_path):
        ch, got = _channel(tmp_path)
        jid = f"{OWNER}@s.whatsapp.net"
        ch._handle_bridge_event(_event(jid, jid))
        assert len(got) == 1

    def test_listed_phone_dm_with_device_suffix_passes(self, tmp_path):
        ch, got = _channel(tmp_path)
        ch._handle_bridge_event(
            _event(f"{OWNER}@s.whatsapp.net", f"{OWNER}:7@s.whatsapp.net")
        )
        assert len(got) == 1

    def test_plus_in_config_is_ignored(self, tmp_path):
        ch, got = _channel(tmp_path, allowed=f" +{OWNER} , 4915000000000")
        jid = f"{OWNER}@s.whatsapp.net"
        ch._handle_bridge_event(_event(jid, jid))
        assert len(got) == 1

    def test_unlisted_phone_dropped(self, tmp_path):
        ch, got = _channel(tmp_path)
        jid = "15559998888@s.whatsapp.net"
        ch._handle_bridge_event(_event(jid, jid))
        assert got == []

    def test_lid_resolved_through_sender_alt(self, tmp_path):
        ch, got = _channel(tmp_path)
        jid = f"{LID}@lid"
        ch._handle_bridge_event(_event(jid, jid, alt=f"{OWNER}:3@s.whatsapp.net"))
        assert len(got) == 1

    def test_lid_resolved_through_mapping_file(self, tmp_path):
        _map(tmp_path)
        ch, got = _channel(tmp_path)
        jid = f"{LID}:7@lid"
        ch._handle_bridge_event(_event(jid, jid))
        assert len(got) == 1

    def test_alt_that_is_a_lid_is_not_trusted(self, tmp_path):
        ch, got = _channel(tmp_path)
        jid = f"{LID}@lid"
        ch._handle_bridge_event(_event(jid, jid, alt="999@lid"))
        assert got == []

    def test_lid_without_alt_or_mapping_dropped(self, tmp_path):
        ch, got = _channel(tmp_path)
        jid = f"{LID}@lid"
        ch._handle_bridge_event(_event(jid, jid))
        assert got == []

    @pytest.mark.parametrize("content", ["not json", '"abc"', "{}", "[]", ""])
    def test_bad_mapping_file_dropped(self, tmp_path, content):
        _map(tmp_path, content=content)
        ch, got = _channel(tmp_path)
        jid = f"{LID}@lid"
        ch._handle_bridge_event(_event(jid, jid))
        assert got == []

    def test_lid_mapped_to_unlisted_number_dropped(self, tmp_path):
        _map(tmp_path, content=json.dumps("15559998888"))
        ch, got = _channel(tmp_path)
        jid = f"{LID}@lid"
        ch._handle_bridge_event(_event(jid, jid))
        assert got == []

    def test_group_message_from_listed_member_dropped(self, tmp_path):
        _map(tmp_path)
        ch, got = _channel(tmp_path)
        group = "120363000000000000@g.us"
        ch._handle_bridge_event(_event(group, f"{OWNER}@s.whatsapp.net"))
        ch._handle_bridge_event(
            _event(group, f"{LID}@lid", alt=f"{OWNER}@s.whatsapp.net")
        )
        assert got == []

    @pytest.mark.parametrize(
        "jid,sender",
        [
            ("status@broadcast", f"{OWNER}@s.whatsapp.net"),
            ("1203@newsletter", "1203@newsletter"),
            (f"{OWNER}@hosted", f"{OWNER}@hosted"),
            (f"{OWNER}@s.whatsapp.net", ""),
            ("", ""),
        ],
    )
    def test_non_direct_or_empty_dropped(self, tmp_path, jid, sender):
        ch, got = _channel(tmp_path)
        ch._handle_bridge_event(_event(jid, sender))
        assert got == []

    def test_rejection_logs_id_not_content(self, tmp_path, caplog):
        ch, got = _channel(tmp_path)
        jid = f"{LID}@lid"
        with caplog.at_level("WARNING"):
            ch._handle_bridge_event(_event(jid, jid, text="secret text"))
        assert LID in caplog.text
        assert "secret text" not in caplog.text

    def test_dropped_message_does_not_reach_bus(self, tmp_path):
        bus = EventBus()
        seen = []
        bus.subscribe(EventType.CHANNEL_MESSAGE_RECEIVED, seen.append)
        ch = WhatsAppBaileysChannel(
            auth_dir=str(tmp_path), allowed_senders=OWNER, bus=bus
        )
        jid = "15559998888@s.whatsapp.net"
        ch._handle_bridge_event(_event(jid, jid))
        assert seen == []

    def test_open_channel_warns_on_connect(self, caplog):
        ch = WhatsAppBaileysChannel()
        with patch.object(ch, "_ensure_bridge", return_value="/x/bridge.js"):
            with patch("subprocess.Popen"), caplog.at_level("WARNING"):
                ch.connect()
                ch.disconnect()
        assert "no allowed_senders" in caplog.text
