"""Tests for the ZeppNotifyChannel adapter (send-only, Zepp/Amazfit watch)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from openjarvis.channels._stubs import ChannelStatus
from openjarvis.channels.zepp_notify import ZeppNotifyChannel
from openjarvis.core.events import EventBus, EventType
from openjarvis.core.registry import ChannelRegistry


@pytest.fixture(autouse=True)
def _register_zepp_notify():
    """Re-register after any registry clear."""
    if not ChannelRegistry.contains("zepp_notify"):
        ChannelRegistry.register_value("zepp_notify", ZeppNotifyChannel)


class TestRegistration:
    def test_registry_key(self):
        assert ChannelRegistry.contains("zepp_notify")

    def test_channel_id(self):
        ch = ZeppNotifyChannel(url="https://relay.local/notify")
        assert ch.channel_id == "zepp_notify"

    def test_list_channels(self):
        ch = ZeppNotifyChannel()
        assert ch.list_channels() == ["zepp_notify"]


class TestInit:
    def test_defaults(self):
        ch = ZeppNotifyChannel()
        assert ch._url == ""
        assert ch._token == ""
        assert ch._title_prefix == ""
        assert ch._status == ChannelStatus.DISCONNECTED

    def test_constructor_params(self):
        ch = ZeppNotifyChannel(
            url="https://relay.local/notify",
            token="s3cr3t",
            title_prefix="Jarvis",
        )
        assert ch._url == "https://relay.local/notify"
        assert ch._token == "s3cr3t"
        assert ch._title_prefix == "Jarvis"


class TestConnect:
    def test_connect_with_url(self):
        ch = ZeppNotifyChannel(url="https://relay.local/notify")
        ch.connect()
        assert ch.status() == ChannelStatus.CONNECTED

    def test_connect_no_url_fails_soft(self):
        ch = ZeppNotifyChannel()
        ch.connect()
        assert ch.status() == ChannelStatus.ERROR


class TestSend:
    def test_send_success_payload(self):
        ch = ZeppNotifyChannel(url="https://relay.local/notify")

        mock_response = MagicMock()
        mock_response.status_code = 200

        with patch("httpx.post", return_value=mock_response) as mock_post:
            result = ch.send("watch", "Backup completato!")
            assert result is True
            mock_post.assert_called_once()
            call_args = mock_post.call_args
            assert call_args[0][0] == "https://relay.local/notify"
            payload = call_args[1]["json"]
            assert payload["source"] == "openjarvis"
            assert payload["target"] == "watch"
            assert payload["body"] == "Backup completato!"
            assert payload["title"] == "OpenJarvis"

    def test_send_with_metadata_title_and_prefix(self):
        ch = ZeppNotifyChannel(
            url="https://relay.local/notify", title_prefix="Jarvis"
        )

        mock_response = MagicMock()
        mock_response.status_code = 200

        with patch("httpx.post", return_value=mock_response) as mock_post:
            ch.send("watch", "Battery low", metadata={"title": "Alert"})
            payload = mock_post.call_args[1]["json"]
            assert payload["title"] == "Jarvis Alert"
            assert payload["metadata"] == {"title": "Alert"}

    def test_send_with_token(self):
        ch = ZeppNotifyChannel(url="https://relay.local/notify", token="s3cr3t")

        mock_response = MagicMock()
        mock_response.status_code = 200

        with patch("httpx.post", return_value=mock_response) as mock_post:
            ch.send("watch", "Hello!")
            headers = mock_post.call_args[1]["headers"]
            assert headers["Authorization"] == "Bearer s3cr3t"

    def test_send_without_token(self):
        ch = ZeppNotifyChannel(url="https://relay.local/notify")

        mock_response = MagicMock()
        mock_response.status_code = 200

        with patch("httpx.post", return_value=mock_response) as mock_post:
            ch.send("watch", "Hello!")
            headers = mock_post.call_args[1]["headers"]
            assert "Authorization" not in headers

    def test_send_includes_conversation_id(self):
        ch = ZeppNotifyChannel(url="https://relay.local/notify")

        mock_response = MagicMock()
        mock_response.status_code = 200

        with patch("httpx.post", return_value=mock_response) as mock_post:
            ch.send("watch", "Hello!", conversation_id="thread-1")
            payload = mock_post.call_args[1]["json"]
            assert payload["conversation_id"] == "thread-1"

    def test_send_failure_status(self):
        ch = ZeppNotifyChannel(url="https://relay.local/notify")

        mock_response = MagicMock()
        mock_response.status_code = 500

        with patch("httpx.post", return_value=mock_response):
            assert ch.send("watch", "Hello!") is False

    def test_send_exception_fails_soft(self):
        ch = ZeppNotifyChannel(url="https://relay.local/notify")

        with patch("httpx.post", side_effect=ConnectionError("refused")):
            assert ch.send("watch", "Hello!") is False

    def test_send_no_url(self):
        ch = ZeppNotifyChannel()
        assert ch.send("watch", "Hello!") is False

    def test_send_publishes_event(self):
        bus = EventBus(record_history=True)
        ch = ZeppNotifyChannel(url="https://relay.local/notify", bus=bus)

        mock_response = MagicMock()
        mock_response.status_code = 200

        with patch("httpx.post", return_value=mock_response):
            ch.send("watch", "Hello!")

        event_types = [e.event_type for e in bus.history]
        assert EventType.CHANNEL_MESSAGE_SENT in event_types


class TestDisconnect:
    def test_disconnect(self):
        ch = ZeppNotifyChannel(url="https://relay.local/notify")
        ch._status = ChannelStatus.CONNECTED
        ch.disconnect()
        assert ch.status() == ChannelStatus.DISCONNECTED


class TestChannelKwargs:
    def test_build_kwargs_from_config(self):
        from openjarvis.core.config import ChannelConfig
        from openjarvis.system._channel_kwargs import build_channel_kwargs

        cfg = ChannelConfig()
        cfg.zepp_notify.url = "https://relay.local/notify"
        cfg.zepp_notify.token = "tok"
        cfg.zepp_notify.title_prefix = "Jarvis"

        kwargs = build_channel_kwargs(cfg, "zepp_notify")
        assert kwargs == {
            "url": "https://relay.local/notify",
            "token": "tok",
            "title_prefix": "Jarvis",
        }

    def test_build_kwargs_empty_when_unset(self):
        from openjarvis.core.config import ChannelConfig
        from openjarvis.system._channel_kwargs import build_channel_kwargs

        cfg = ChannelConfig()
        assert build_channel_kwargs(cfg, "zepp_notify") == {}
