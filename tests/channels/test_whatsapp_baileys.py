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
# Voice notes
# ---------------------------------------------------------------------------

_UUID = "123e4567-e89b-42d3-a456-426614174000"


def _voice_channel(tmp_path, approver=None, transcriber=None):
    audio_dir = tmp_path / "audio"
    audio_dir.mkdir()
    ch = WhatsAppBaileysChannel(
        audio_dir=str(audio_dir),
        audio_approver=approver or (lambda jid, sender: True),
        audio_transcriber=transcriber or (lambda path: "hello"),
    )
    ch._process = MagicMock()
    ch._process.stdin = MagicMock()
    return ch, audio_dir


def _offer(jid="1@s.whatsapp.net", sender="1@s.whatsapp.net", ref="r1"):
    return {
        "type": "audio_offer",
        "ref": ref,
        "jid": jid,
        "sender": sender,
        "seconds": 5,
    }


def _written_commands(ch):
    return [json.loads(c.args[0]) for c in ch._process.stdin.write.call_args_list]


class TestVoiceNotes:
    def test_disabled_by_default(self):
        ch = WhatsAppBaileysChannel()
        assert ch._voice_enabled is False
        ch._process = MagicMock()
        ch._process.stdin = MagicMock()
        ch._handle_bridge_event(_offer())
        ch._process.stdin.write.assert_not_called()

    def test_requires_approver_and_transcriber(self, tmp_path):
        only_dir = WhatsAppBaileysChannel(audio_dir=str(tmp_path))
        no_approver = WhatsAppBaileysChannel(
            audio_dir=str(tmp_path), audio_transcriber=lambda p: ""
        )
        no_transcriber = WhatsAppBaileysChannel(
            audio_dir=str(tmp_path), audio_approver=lambda j, s: True
        )
        assert not only_dir._voice_enabled
        assert not no_approver._voice_enabled
        assert not no_transcriber._voice_enabled

    def test_approved_offer_requests_download(self, tmp_path):
        ch, _ = _voice_channel(tmp_path)
        ch._handle_bridge_event(_offer(ref="abc"))
        assert _written_commands(ch) == [{"type": "download_audio", "ref": "abc"}]

    def test_rejected_offer_never_downloads(self, tmp_path):
        ch, _ = _voice_channel(tmp_path, approver=lambda jid, sender: False)
        ch._handle_bridge_event(_offer())
        ch._process.stdin.write.assert_not_called()

    def test_approver_receives_jid_and_sender(self, tmp_path):
        seen = []
        ch, _ = _voice_channel(
            tmp_path, approver=lambda jid, sender: seen.append((jid, sender)) or True
        )
        ch._handle_bridge_event(_offer(jid="a@s.whatsapp.net", sender="b@lid"))
        assert seen == [("a@s.whatsapp.net", "b@lid")]

    def test_approver_exception_rejects(self, tmp_path):
        def boom(jid, sender):
            raise RuntimeError("nope")

        ch, _ = _voice_channel(tmp_path, approver=boom)
        ch._handle_bridge_event(_offer())
        ch._process.stdin.write.assert_not_called()

    def test_audio_file_is_transcribed_and_deleted(self, tmp_path):
        handler = MagicMock()
        ch, audio_dir = _voice_channel(tmp_path, transcriber=lambda p: "Licht an")
        ch.on_message(handler)
        f = audio_dir / f"{_UUID}.ogg"
        f.write_bytes(b"OggS")

        ch._handle_bridge_event(
            {
                "type": "audio",
                "ref": _UUID,
                "jid": "1@s.whatsapp.net",
                "sender": "1@s.whatsapp.net",
                "path": str(f),
                "seconds": 3,
            }
        )
        ch._start_audio_worker()
        for _ in range(100):
            if handler.called:
                break
            threading.Event().wait(0.05)
        ch._stop_event.set()

        msg: ChannelMessage = handler.call_args[0][0]
        assert msg.content == "Licht an"
        assert msg.conversation_id == "1@s.whatsapp.net"
        assert msg.metadata["voice"] is True
        assert not f.exists()

    def test_transcriber_failure_still_deletes_file(self, tmp_path):
        def boom(path):
            raise RuntimeError("stt broke")

        handler = MagicMock()
        ch, audio_dir = _voice_channel(tmp_path, transcriber=boom)
        ch.on_message(handler)
        f = audio_dir / f"{_UUID}.ogg"
        f.write_bytes(b"OggS")
        ch._handle_bridge_event({"type": "audio", "path": str(f), "ref": _UUID})
        ch._start_audio_worker()
        for _ in range(100):
            if not f.exists():
                break
            threading.Event().wait(0.05)
        ch._stop_event.set()

        assert not f.exists()
        handler.assert_not_called()

    @pytest.mark.parametrize(
        "name",
        ["../evil.ogg", "x.ogg", f"{_UUID}.wav", f"{_UUID}.ogg.bak", "a/b.ogg"],
    )
    def test_unexpected_file_names_are_ignored(self, tmp_path, name):
        ch, audio_dir = _voice_channel(tmp_path)
        target = audio_dir / name.replace("/", "_")
        target.write_bytes(b"x")
        ch._handle_bridge_event({"type": "audio", "path": str(target)})
        assert ch._audio_queue.empty()
        assert target.exists()  # not touched either

    def test_file_outside_audio_dir_is_ignored(self, tmp_path):
        ch, _ = _voice_channel(tmp_path)
        outside = tmp_path / f"{_UUID}.ogg"
        outside.write_bytes(b"x")
        ch._handle_bridge_event({"type": "audio", "path": str(outside)})
        assert ch._audio_queue.empty()
        assert outside.exists()

    def test_symlinked_dir_escape_is_ignored(self, tmp_path):
        ch, audio_dir = _voice_channel(tmp_path)
        other = tmp_path / "other"
        other.mkdir()
        (other / f"{_UUID}.ogg").write_bytes(b"x")
        link = audio_dir / "sub"
        link.symlink_to(other)
        ch._handle_bridge_event({"type": "audio", "path": str(link / f"{_UUID}.ogg")})
        assert ch._audio_queue.empty()

    def test_audio_from_unapproved_sender_is_deleted(self, tmp_path):
        ch, audio_dir = _voice_channel(tmp_path, approver=lambda j, s: False)
        f = audio_dir / f"{_UUID}.ogg"
        f.write_bytes(b"x")
        ch._handle_bridge_event({"type": "audio", "path": str(f)})
        assert not f.exists()
        assert ch._audio_queue.empty()

    def test_audio_error_does_not_set_error_status(self, tmp_path):
        ch, _ = _voice_channel(tmp_path)
        ch._handle_bridge_event({"type": "audio_error", "ref": "r", "code": "busy"})
        assert ch.status() != ChannelStatus.ERROR

    def test_voice_events_ignored_when_disabled(self, tmp_path):
        ch = WhatsAppBaileysChannel()
        f = tmp_path / f"{_UUID}.ogg"
        f.write_bytes(b"x")
        ch._handle_bridge_event({"type": "audio", "path": str(f)})
        assert f.exists()

    def test_prepare_audio_dir_permissions_and_cleanup(self, tmp_path):
        ch, audio_dir = _voice_channel(tmp_path)
        (audio_dir / "stale.ogg").write_bytes(b"x")
        audio_dir.chmod(0o755)
        ch._prepare_audio_dir()
        assert (audio_dir.stat().st_mode & 0o777) == 0o700
        assert list(audio_dir.iterdir()) == []

    def test_connect_passes_audio_dir_env_only_when_enabled(self, tmp_path):
        def _run(channel, name):
            channel._runtime_dir = tmp_path / name
            bridge_js = channel._runtime_dir / "dist" / "bridge.js"
            bridge_js.parent.mkdir(parents=True)
            bridge_js.write_text("// bridge")
            (channel._runtime_dir / "node_modules").mkdir()
            proc = MagicMock()
            proc.stdout = StringIO("")
            with (
                patch("shutil.which", return_value="/usr/bin/node"),
                patch("subprocess.Popen", return_value=proc) as popen,
            ):
                channel.connect()
            channel._stop_event.set()
            channel._process = None
            return popen.call_args.kwargs

        plain = _run(WhatsAppBaileysChannel(), "rt1")
        assert "env" not in plain

        audio_dir = tmp_path / "voice"
        enabled = _run(
            WhatsAppBaileysChannel(
                audio_dir=str(audio_dir),
                audio_approver=lambda j, s: True,
                audio_transcriber=lambda p: "",
            ),
            "rt2",
        )
        assert enabled["env"]["WA_AUDIO_DIR"] == str(audio_dir)
        assert (audio_dir.stat().st_mode & 0o777) == 0o700


class TestWriteLock:
    def test_concurrent_writes_do_not_interleave(self):
        ch = WhatsAppBaileysChannel()
        lines = []

        class Pipe:
            def write(self, data):
                # Split the write to expose interleaving if there is no lock.
                half = len(data) // 2
                lines.append(data[:half])
                threading.Event().wait(0.001)
                lines.append(data[half:])

            def flush(self):
                pass

        ch._process = MagicMock()
        ch._process.stdin = Pipe()
        threads = [
            threading.Thread(target=ch._write_command, args=({"type": "x", "n": i},))
            for i in range(20)
        ]
        [t.start() for t in threads]
        [t.join() for t in threads]
        joined = "".join(lines).splitlines()
        assert len(joined) == 20
        assert all(json.loads(line)["type"] == "x" for line in joined)
