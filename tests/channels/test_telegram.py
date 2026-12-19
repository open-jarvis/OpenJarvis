"""Tests for the TelegramChannel adapter."""

from __future__ import annotations

import asyncio
import os
import sys
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from openjarvis.channels._stubs import ChannelStatus
from openjarvis.channels.telegram import (
    _TELEGRAM_PREDEFINED_COMMANDS,
    TelegramChannel,
)
from openjarvis.core.events import EventBus, EventType
from openjarvis.core.registry import ChannelRegistry
from tests.channels.channel_test_helpers import make_common_channel_tests

# What the Bot API answers for an accepted sendMessage.
_TELEGRAM_OK = '{"ok":true,"result":{"message_id":1}}'


def test_predefined_bot_commands_are_complete():
    names = {name for name, _description in _TELEGRAM_PREDEFINED_COMMANDS}
    assert names == {
        "start",
        "help",
        "status",
        "lights",
        "climate",
        "security",
        "pending",
        "approve",
        "deny",
    }


@pytest.fixture(autouse=True)
def _register_telegram():
    """Re-register after any registry clear."""
    if not ChannelRegistry.contains("telegram"):
        ChannelRegistry.register_value("telegram", TelegramChannel)


TestCommonChannel = make_common_channel_tests(
    TelegramChannel, "telegram", constructor_kwargs={"bot_token": "test-token"}
)


@pytest.mark.parametrize(
    ("allowlist", "accepted"),
    [("111, -222", ["111", "-222"]), ("", [])],
)
def test_configured_allowlist_gates_handlers_and_events(
    tmp_path, monkeypatch, allowlist, accepted
):
    """Follow TOML -> builder -> adapter -> inbound dispatch without a bot API."""
    from openjarvis.core.config import load_config
    from openjarvis.system.builder import SystemBuilder

    config_path = tmp_path / "config.toml"
    config_path.write_text(
        '[channel]\nenabled = true\ndefault_channel = "telegram"\n'
        '[channel.telegram]\nbot_token = "test-token"\n'
        f'allowed_chat_ids = "{allowlist}"\n'
    )
    cfg = load_config(config_path)
    bus = EventBus(record_history=True)
    channel = SystemBuilder(config=cfg)._resolve_channel(cfg, bus)
    assert isinstance(channel, TelegramChannel)
    received = []
    channel.on_message(received.append)

    handlers = []
    app = SimpleNamespace(add_handler=handlers.append)
    builder = MagicMock()
    builder.token.return_value = builder
    builder.build.return_value = app
    telegram_ext = SimpleNamespace(
        ApplicationBuilder=lambda: builder,
        MessageHandler=lambda _filters, callback: SimpleNamespace(callback=callback),
        filters=SimpleNamespace(TEXT=object()),
    )
    monkeypatch.setitem(sys.modules, "telegram.ext", telegram_ext)

    async def deliver_updates(_app, _stop):
        assert len(handlers) == 1
        for chat_id in (999, 111, -222):
            # An allowed sender ID must not authorize an unlisted chat.
            update = SimpleNamespace(
                message=SimpleNamespace(
                    from_user=SimpleNamespace(id=111),
                    text=f"chat-{chat_id}",
                    message_id=1,
                    chat=SimpleNamespace(id=chat_id),
                )
            )
            await handlers[0].callback(update, None)

    monkeypatch.setattr(channel, "_run_polling_lifecycle", deliver_updates)
    channel._poll_loop()

    assert [message.conversation_id for message in received] == accepted
    inbound = [
        event
        for event in bus.history
        if event.event_type == EventType.CHANNEL_MESSAGE_RECEIVED
    ]
    assert [event.data["content"] for event in inbound] == [
        f"chat-{chat_id}" for chat_id in accepted
    ]


class TestInit:
    def test_defaults(self):
        ch = TelegramChannel()
        assert ch._token == ""
        assert ch._parse_mode == "Markdown"
        assert ch._status == ChannelStatus.DISCONNECTED

    def test_env_allowed_chat_ids_fallback(self):
        with patch.dict(
            os.environ,
            {"TELEGRAM_ALLOWED_CHAT_IDS": "111,222"},
        ):
            ch = TelegramChannel(bot_token="test-token")
        assert ch._allowed_chat_ids == "111,222"

    def test_allowed_user_ids_constructor_and_env_fallback(self):
        ch = TelegramChannel(
            bot_token="test-token",
            allowed_user_ids="111,222",
        )
        assert ch._allowed_user_ids == "111,222"

        with patch.dict(
            os.environ,
            {"TELEGRAM_ALLOWED_USER_IDS": "333,444"},
        ):
            env_ch = TelegramChannel(bot_token="test-token")
        assert env_ch._allowed_user_ids == "333,444"

    def test_constructor_token(self):
        ch = TelegramChannel(bot_token="my-token")
        assert ch._token == "my-token"

    def test_env_var_fallback(self):
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "env-token"}):
            ch = TelegramChannel()
            assert ch._token == "env-token"

    def test_constructor_overrides_env(self):
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "env-token"}):
            ch = TelegramChannel(bot_token="explicit-token")
            assert ch._token == "explicit-token"


class TestSend:
    def test_send_success(self):
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
        )

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = _TELEGRAM_OK

        with patch("httpx.post", return_value=mock_response) as mock_post:
            result = ch.send("12345678", "Hello!")
            assert result is True
            mock_post.assert_called_once()
            call_args = mock_post.call_args
            url = call_args[0][0]
            assert "api.telegram.org" in url
            assert "bot123:ABC" in url
            assert "sendMessage" in url
            payload = call_args[1]["json"]
            assert payload["chat_id"] == "12345678"
            assert payload["text"] == "Hello!"
            assert payload["parse_mode"] == "Markdown"

    def test_send_plain_text_when_parse_mode_is_empty(self):
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
            parse_mode="",
        )

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = _TELEGRAM_OK

        with patch("httpx.post", return_value=mock_response) as mock_post:
            result = ch.send("12345678", "שלום")
            assert result is True
            payload = mock_post.call_args[1]["json"]
            assert payload["chat_id"] == "12345678"
            assert payload["text"] == "שלום"
            assert "parse_mode" not in payload

    def test_send_long_hebrew_message_is_chunked_mock_only(self):
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
        )
        text = "שלום" * 5000

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = _TELEGRAM_OK

        with patch("httpx.post", return_value=mock_response) as mock_post:
            result = ch.send("12345678", text)

        assert result is True
        assert mock_post.call_count >= 2
        chunks = [call.kwargs["json"]["text"] for call in mock_post.call_args_list]
        assert "".join(chunks) == text
        assert all(len(chunk) <= 4096 for chunk in chunks)

    def test_long_text_preserves_tabs_spaces_and_newlines(self):
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
        )
        text = ("A" * 4090) + "\t \n " + ("B" * 10)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = _TELEGRAM_OK

        with patch("httpx.post", return_value=mock_response) as mock_post:
            result = ch.send("12345678", text)

        assert result is True
        chunks = [call.kwargs["json"]["text"] for call in mock_post.call_args_list]
        assert "".join(chunks) == text

    def test_send_failure(self):
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
        )

        mock_response = MagicMock()
        mock_response.status_code = 400
        mock_response.text = "Bad Request"

        with patch("httpx.post", return_value=mock_response):
            result = ch.send("12345678", "Hello!")
            assert result is False

    def test_send_retries_429_with_retry_after(self):
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
        )

        rate_limited = MagicMock()
        rate_limited.status_code = 429
        rate_limited.headers = {"Retry-After": "0"}

        success = MagicMock()
        success.status_code = 200
        success.text = _TELEGRAM_OK
        success.headers = {}

        with (
            patch("httpx.post", side_effect=[rate_limited, success]) as mock_post,
            patch("openjarvis.channels.telegram.time.sleep") as mock_sleep,
        ):
            result = ch.send("12345678", "Hello!")

        assert result is True
        assert mock_post.call_count == 2
        mock_sleep.assert_called_once()

    def test_send_stops_after_bounded_429_retries(self):
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
        )

        rate_limited = MagicMock()
        rate_limited.status_code = 429
        rate_limited.headers = {"Retry-After": "0"}

        with (
            patch("httpx.post", return_value=rate_limited) as mock_post,
            patch("openjarvis.channels.telegram.time.sleep"),
        ):
            result = ch.send("12345678", "Hello!")

        assert result is False
        assert mock_post.call_count == 3

    def test_send_exception(self):
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
        )

        with patch("httpx.post", side_effect=ConnectionError("refused")):
            result = ch.send("12345678", "Hello!")
            assert result is False

    def test_send_partial_delivery_is_reported(self):
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
        )
        text = "A" * 4096 + "B"
        first = MagicMock(status_code=200, text='{"ok":true}')
        second = MagicMock(status_code=400, text="Bad Request")

        with patch("httpx.post", side_effect=[first, second]):
            assert ch.send("12345678", text) is False

        status = ch.get_last_send_status()
        assert status["partial"] is True
        assert status["delivered_chunks"] == 1
        assert status["total_chunks"] == 2

    def test_send_rejects_recipient_outside_allowlist(self):
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
        )

        with patch("httpx.post") as mock_post:
            result = ch.send("-999", "Hello!")

        assert result is False
        mock_post.assert_not_called()

    def test_send_allowed_user_recipient(self):
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_user_ids="111",
        )

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = _TELEGRAM_OK

        with patch("httpx.post", return_value=mock_response):
            assert ch.send("111", "Hello!") is True

        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_user_ids="111",
        )
        with patch("httpx.post") as mock_post:
            assert ch.send("222", "Hello!") is False
        mock_post.assert_not_called()

    def test_send_to_rejects_shared_owner(self):
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
        )
        with patch("httpx.post") as mock_post:
            assert (
                ch.send_to(
                    "telegram",
                    "12345678",
                    "Hello!",
                    requester_id="household:shared",
                    chat_id="12345678",
                    owner_id="household:shared",
                    correlation_id="test",
                )
                is False
            )
        mock_post.assert_not_called()

    def test_metadata_cannot_bypass_recipient_allowlist(self):
        ch = TelegramChannel(bot_token="123:ABC", allowed_chat_ids="-111")

        mock_response = MagicMock()
        mock_response.status_code = 200

        with patch("httpx.post", return_value=mock_response) as mock_post:
            assert (
                ch.send(
                    "-222",
                    "Reply!",
                    conversation_id="55",
                    metadata={"telegram_recipient_authorized": True},
                )
                is False
            )
        mock_post.assert_not_called()

    def test_send_no_token(self):
        ch = TelegramChannel()
        result = ch.send("12345678", "Hello!")
        assert result is False

    def test_send_publishes_event(self):
        bus = EventBus(record_history=True)
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
            bus=bus,
        )

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = _TELEGRAM_OK

        with patch("httpx.post", return_value=mock_response):
            ch.send("12345678", "Hello!")

        event_types = [e.event_type for e in bus.history]
        assert EventType.CHANNEL_MESSAGE_SENT in event_types

    def test_send_uses_channel_as_chat_id_under_unified_contract(self):
        """Canonical contract (#515/#516): the first positional ``channel``
        arg is the chat destination, and ``conversation_id`` is the inbound
        message id used as ``reply_to_message_id`` — not the chat id."""
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
        )

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = _TELEGRAM_OK

        with patch("httpx.post", return_value=mock_response) as mock_post:
            result = ch.send("12345678", "Reply!", conversation_id="55")
            assert result is True
            payload = mock_post.call_args[1]["json"]
            # Destination is the chat id from the positional channel arg.
            assert payload["chat_id"] == "12345678"
            # conversation_id becomes the reply reference, not the chat id.
            assert payload["reply_to_message_id"] == "55"

    def test_legacy_send_publishes_resolved_chat_id(self):
        bus = EventBus(record_history=True)
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
            bus=bus,
        )
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = _TELEGRAM_OK

        with patch("httpx.post", return_value=mock_response) as mock_post:
            result = ch.send("", "Reply!", conversation_id="12345678")

        assert result is True
        payload = mock_post.call_args[1]["json"]
        assert payload["chat_id"] == "12345678"
        sent_events = [
            event
            for event in bus.history
            if event.event_type == EventType.CHANNEL_MESSAGE_SENT
        ]
        assert sent_events
        assert sent_events[-1].data["channel"] == "12345678"

    def test_retries_plain_text_for_entity_offset_parse_error(self):
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
        )
        markdown_failure = MagicMock()
        markdown_failure.status_code = 400
        markdown_failure.text = (
            '{"ok":false,"description":"Bad Request: can\'t find end of '
            'the entity starting at byte offset 4"}'
        )
        plain_success = MagicMock()
        plain_success.status_code = 200
        plain_success.text = _TELEGRAM_OK

        with patch(
            "httpx.post",
            side_effect=[markdown_failure, plain_success],
        ) as mock_post:
            result = ch.send("12345678", "hello_world")

        assert result is True
        assert mock_post.call_count == 2
        retry_payload = mock_post.call_args_list[1][1]["json"]
        assert "parse_mode" not in retry_payload

    def test_send_whitespace_content_returns_false_without_request(self):
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
        )

        with patch("httpx.post") as mock_post:
            result = ch.send("12345678", " \n\t ")

        assert result is False
        mock_post.assert_not_called()

    def test_send_empty_content_returns_false_without_request(self):
        """Regression for #783: textwrap.wrap("") returns an empty list,
        so the send loop never runs any HTTP request -- but the method
        still fell through to publish CHANNEL_MESSAGE_SENT and return
        True, falsely reporting success for a message that was never
        transmitted."""
        bus = EventBus(record_history=True)
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
            bus=bus,
        )

        with patch("httpx.post") as mock_post:
            result = ch.send("12345678", "")
            assert result is False
            mock_post.assert_not_called()

        event_types = [e.event_type for e in bus.history]
        assert EventType.CHANNEL_MESSAGE_SENT not in event_types

    def test_send_retries_without_markdown_on_parse_error(self):
        """Regression for #783: Telegram returns 400 with a "can't parse
        entities" body for unparseable Markdown (lone asterisks, unclosed
        code fences, snake_case identifiers). The old code treated this
        the same as any other failure and dropped the message outright
        instead of retrying as plain text."""
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
        )

        markdown_failure = MagicMock()
        markdown_failure.status_code = 400
        markdown_failure.text = (
            '{"ok":false,"description":"Bad Request: can\'t parse entities: '
            "Character '_' is reserved and must be escaped\"}"
        )
        plain_success = MagicMock()
        plain_success.status_code = 200
        plain_success.text = _TELEGRAM_OK

        with patch(
            "httpx.post", side_effect=[markdown_failure, plain_success]
        ) as mock_post:
            result = ch.send("12345678", "some_snake_case_text")
            assert result is True
            assert mock_post.call_count == 2

            first_payload = mock_post.call_args_list[0][1]["json"]
            assert first_payload["parse_mode"] == "Markdown"

            retry_payload = mock_post.call_args_list[1][1]["json"]
            assert "parse_mode" not in retry_payload
            assert retry_payload["text"] == "some_snake_case_text"

    def test_send_non_markdown_failure_does_not_retry(self):
        """A non-retryable 4xx that isn't a Markdown parse error must fail
        outright, not silently retry and mask a real problem.  (5xx/network
        failures are retried a bounded number of times; see
        tests/channels/test_telegram_reliability.py.)"""
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
        )

        forbidden = MagicMock()
        forbidden.status_code = 403
        forbidden.text = '{"ok":false,"description":"Forbidden: bot was blocked"}'

        with patch("httpx.post", return_value=forbidden) as mock_post:
            result = ch.send("12345678", "Hello!")
            assert result is False
            mock_post.assert_called_once()

    def test_send_legacy_conversation_id_only_still_targets_chat(self):
        """Backwards compatibility: a legacy caller passing the chat id via
        ``conversation_id`` (with an empty ``channel``) still delivers."""
        ch = TelegramChannel(
            bot_token="123:ABC",
            allowed_chat_ids="12345678",
        )

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.text = _TELEGRAM_OK

        with patch("httpx.post", return_value=mock_response) as mock_post:
            result = ch.send("", "Hello!", conversation_id="12345678")
            assert result is True
            payload = mock_post.call_args[1]["json"]
            assert payload["chat_id"] == "12345678"
            # When channel is empty, conversation_id is the chat id, so it must
            # not also be used as a self-referential reply id.
            assert "reply_to_message_id" not in payload


class TestStatus:
    def test_no_token_connect_error(self):
        ch = TelegramChannel()
        ch.connect()
        assert ch.status() == ChannelStatus.ERROR


class TestDisconnectStopsRealListener:
    """Regression for #784: disconnect() must actually interrupt the
    running `Application.run_polling()` call (which nothing previously
    observed `_stop_event`), and must not report DISCONNECTED unless the
    listener thread actually terminated -- otherwise a subsequent
    connect() spawns a second poller against the same bot token, and
    Telegram's getUpdates API returns 409 Conflict."""

    def test_disconnect_publishes_stop_via_call_soon_threadsafe(self):
        """The listener owns PTB cleanup; disconnect only signals its loop."""
        ch = TelegramChannel(bot_token="123:ABC")
        ch._status = ChannelStatus.CONNECTED

        mock_loop = MagicMock()
        async_stop_event = MagicMock()
        ch._loop = mock_loop
        ch._async_stop_event = async_stop_event

        mock_thread = MagicMock()
        mock_thread.is_alive.return_value = False
        ch._listener_thread = mock_thread

        ch.disconnect()

        mock_loop.call_soon_threadsafe.assert_called_once_with(async_stop_event.set)
        mock_thread.join.assert_called_once()
        assert ch._listener_thread is None
        assert ch.status() == ChannelStatus.DISCONNECTED

    def test_disconnect_does_not_report_disconnected_if_thread_still_alive(self):
        """If the listener thread is still running after the join timeout,
        disconnect() must not lie about the channel being DISCONNECTED --
        doing so would let a later connect() spawn a duplicate poller."""
        ch = TelegramChannel(bot_token="123:ABC")
        ch._status = ChannelStatus.CONNECTED

        ch._app = MagicMock()
        ch._loop = MagicMock()

        mock_thread = MagicMock()
        mock_thread.is_alive.return_value = True  # join() timed out
        ch._listener_thread = mock_thread

        ch.disconnect()

        assert ch.status() != ChannelStatus.DISCONNECTED
        # Must keep the reference so a future disconnect()/duplicate-guard
        # can still see the thread is running.
        assert ch._listener_thread is mock_thread

    def test_disconnect_without_app_or_loop_still_works(self):
        """Send-only mode (python-telegram-bot not installed, or connect()
        never actually started a listener): _app/_loop are None, so
        disconnect() must fall back to the old join-only behavior instead
        of raising."""
        ch = TelegramChannel(bot_token="123:ABC")
        ch._status = ChannelStatus.CONNECTED

        ch.disconnect()

        assert ch.status() == ChannelStatus.DISCONNECTED

    def test_connect_guards_against_duplicate_listener(self):
        """connect() must not spawn a second polling thread while one is
        already running -- that's exactly what produces the 409 Conflict
        errors described in the issue."""
        ch = TelegramChannel(bot_token="123:ABC")

        existing_thread = MagicMock()
        existing_thread.is_alive.return_value = True
        ch._listener_thread = existing_thread
        ch._status = ChannelStatus.CONNECTED

        with patch("threading.Thread") as mock_thread_cls:
            ch.connect()

        mock_thread_cls.assert_not_called()
        assert ch._listener_thread is existing_thread

    def test_disconnect_before_app_publication_prevents_polling_start(self):
        """A disconnect while ApplicationBuilder.build() runs is not lost."""
        building = threading.Event()
        release_app = threading.Event()
        polling_calls: list[dict] = []

        class FakeApp:
            def add_handler(self, handler):
                pass

            def run_polling(self, **kwargs):
                polling_calls.append(kwargs)

            def stop_running(self):
                raise AssertionError("app was not published when disconnect ran")

        class FakeBuilder:
            def token(self, token):
                return self

            def build(self):
                building.set()
                assert release_app.wait(timeout=2)
                return FakeApp()

        telegram_ext = SimpleNamespace(
            ApplicationBuilder=FakeBuilder,
            MessageHandler=lambda *args: args,
            filters=SimpleNamespace(TEXT=object()),
        )
        ch = TelegramChannel(bot_token="123:ABC")

        with patch.dict(
            sys.modules,
            {
                "telegram": SimpleNamespace(ext=telegram_ext),
                "telegram.ext": telegram_ext,
            },
        ):
            ch.connect()
            assert building.wait(timeout=2)

            disconnect_thread = threading.Thread(target=ch.disconnect)
            disconnect_thread.start()
            assert ch._stop_event.wait(timeout=2)
            release_app.set()
            disconnect_thread.join(timeout=2)

        assert not disconnect_thread.is_alive()
        assert polling_calls == []
        assert ch._listener_thread is None
        assert ch._app is None
        assert ch._loop is None
        assert ch.status() == ChannelStatus.DISCONNECTED

    @pytest.mark.parametrize(
        "blocked_stage",
        ["initialize", "post_init", "start_polling", "start", "steady"],
    )
    def test_disconnect_during_every_async_startup_boundary(self, blocked_stage):
        """A stop cancels every awaited PTB boundary without outside release."""
        entered = threading.Event()
        calls: list[str] = []
        loops: list[asyncio.AbstractEventLoop] = []
        new_event_loop = asyncio.new_event_loop

        async def run_stage(name: str) -> None:
            calls.append(f"{name}:enter")
            if name == blocked_stage:
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    calls.append(f"{name}:cancelled")
            calls.append(f"{name}:exit")

        class FakeUpdater:
            running = False

            async def start_polling(self, *, drop_pending_updates, error_callback=None):
                assert drop_pending_updates is False
                assert callable(error_callback)  # adapter observes getUpdates errors
                await run_stage("start_polling")
                self.running = True

            async def stop(self):
                calls.append("updater:stop")
                self.running = False

        class FakeApp:
            def __init__(self):
                self.updater = FakeUpdater()
                self.running = False

            def add_handler(self, handler):
                calls.append("handler:add")

            async def initialize(self):
                await run_stage("initialize")

            async def post_init(self, app):
                assert app is self
                await run_stage("post_init")

            async def start(self):
                await run_stage("start")
                self.running = True
                if blocked_stage == "steady":
                    entered.set()

            async def stop(self):
                calls.append("app:stop")
                self.running = False

            async def post_stop(self, app):
                assert app is self
                calls.append("app:post_stop")

            async def shutdown(self):
                calls.append("app:shutdown")

            async def post_shutdown(self, app):
                assert app is self
                calls.append("app:post_shutdown")

        app = FakeApp()

        class FakeBuilder:
            def token(self, token):
                assert token == "123:ABC"
                return self

            def build(self):
                return app

        telegram_ext = SimpleNamespace(
            ApplicationBuilder=FakeBuilder,
            MessageHandler=lambda *args: args,
            filters=SimpleNamespace(TEXT=object()),
        )

        def make_event_loop():
            loop = new_event_loop()
            loops.append(loop)
            return loop

        ch = TelegramChannel(bot_token="123:ABC")
        with (
            patch.dict(
                sys.modules,
                {
                    "telegram": SimpleNamespace(ext=telegram_ext),
                    "telegram.ext": telegram_ext,
                },
            ),
            patch(
                "openjarvis.channels.telegram.asyncio.new_event_loop",
                side_effect=make_event_loop,
            ),
        ):
            ch.connect()
            assert entered.wait(timeout=2), calls

            disconnect_thread = threading.Thread(target=ch.disconnect, daemon=True)
            disconnect_thread.start()
            assert ch._stop_event.wait(timeout=2)
            disconnect_thread.join(timeout=2)

        assert not disconnect_thread.is_alive(), calls
        stage_order = ["initialize", "post_init", "start_polling", "start"]
        if blocked_stage in stage_order:
            assert f"{blocked_stage}:cancelled" in calls
            assert f"{blocked_stage}:exit" not in calls
            for later_stage in stage_order[stage_order.index(blocked_stage) + 1 :]:
                assert f"{later_stage}:enter" not in calls
        assert "app:shutdown" in calls
        assert "app:post_shutdown" in calls
        assert len(loops) == 1
        assert loops[0].is_closed()
        assert ch._listener_thread is None
        assert ch._app is None
        assert ch._async_stop_event is None
        assert ch._loop is None
        assert ch.status() == ChannelStatus.DISCONNECTED

    def test_cancelled_initialize_releases_partially_initialized_components(self):
        """PTB's pre-bookkeeping HTTP resources are explicitly shut down."""
        entered = threading.Event()
        calls: list[str] = []

        class FakeComponent:
            def __init__(self, name):
                self.name = name

            async def shutdown(self):
                calls.append(f"{self.name}:shutdown")

        class FakeUpdater(FakeComponent):
            running = False

            def __init__(self):
                super().__init__("updater")

            async def start_polling(self, *, drop_pending_updates, error_callback=None):
                raise AssertionError("polling must not start")

        class FakeApp:
            def __init__(self):
                self._initialized = False
                self.running = False
                self.updater = FakeUpdater()
                self.update_processor = FakeComponent("processor")
                self.bot = FakeComponent("bot")

            def add_handler(self, handler):
                pass

            async def initialize(self):
                calls.append("app:initialize")
                entered.set()
                await asyncio.Event().wait()

            async def shutdown(self):
                # This mirrors PTB: Application.shutdown() is a no-op while
                # _initialized is false, even if Bot.initialize opened clients.
                calls.append("app:shutdown")

        app = FakeApp()

        class FakeBuilder:
            def token(self, token):
                return self

            def build(self):
                return app

        telegram_ext = SimpleNamespace(
            ApplicationBuilder=FakeBuilder,
            MessageHandler=lambda *args: args,
            filters=SimpleNamespace(TEXT=object()),
        )
        ch = TelegramChannel(bot_token="123:ABC")

        with patch.dict(
            sys.modules,
            {
                "telegram": SimpleNamespace(ext=telegram_ext),
                "telegram.ext": telegram_ext,
            },
        ):
            ch.connect()
            assert entered.wait(timeout=2)
            ch.disconnect()

        assert calls == [
            "app:initialize",
            "app:shutdown",
            "updater:shutdown",
            "processor:shutdown",
            "bot:shutdown",
        ]
        assert ch._listener_thread is None
        assert ch._app is None
        assert ch._async_stop_event is None
        assert ch._loop is None
        assert ch.status() == ChannelStatus.DISCONNECTED

    def test_disconnect_is_serialized_with_connect_lifecycle(self):
        """A disconnect cannot slip through while connect owns lifecycle state."""
        ch = TelegramChannel(bot_token="123:ABC")
        attempted = threading.Event()

        def disconnect() -> None:
            attempted.set()
            ch.disconnect()

        with ch._lifecycle_lock:
            worker = threading.Thread(target=disconnect)
            worker.start()
            assert attempted.wait(timeout=2)
            assert not ch._stop_event.wait(timeout=0.05)

        worker.join(timeout=2)
        assert not worker.is_alive()
        assert ch._stop_event.is_set()
        assert ch.status() == ChannelStatus.DISCONNECTED


@pytest.mark.asyncio
async def test_channel_message_dispatch_does_not_run_handler_on_event_loop():
    ch = TelegramChannel(bot_token="tok")
    release = threading.Event()
    worker_threads: list[int] = []

    def handler(_cm):
        worker_threads.append(threading.get_ident())
        release.wait(timeout=2)

    ch.on_message(handler)
    cm = SimpleNamespace(
        channel="telegram",
        sender="111",
        content="hello",
        message_id="1",
        conversation_id="-222",
    )

    task = asyncio.create_task(
        ch._handle_channel_message(
            cm,
            asyncio.Lock(),
        )
    )
    await asyncio.sleep(0.02)
    assert not task.done()
    await asyncio.sleep(0.02)
    release.set()
    await task

    assert worker_threads
    assert worker_threads[0] != threading.get_ident()


def _processing_cm():
    return SimpleNamespace(
        channel="telegram",
        sender="111",
        content="hello",
        message_id="7",
        conversation_id="222",
    )


def test_fast_reply_sends_no_processing_signal():
    ch = TelegramChannel(bot_token="tok", allowed_chat_ids="222")
    ch.on_message(lambda _cm: None)

    with patch("httpx.post") as post:
        ch._dispatch_channel_message(_processing_cm())

    post.assert_not_called()


def test_slow_reply_shows_typing_indicator_then_stops():
    ch = TelegramChannel(bot_token="tok", allowed_chat_ids="222")
    release = threading.Event()
    ch.on_message(lambda _cm: release.wait(timeout=5))
    calls: list[str] = []

    def fake_post(url, **_kwargs):
        calls.append(url.rsplit("/", 1)[1])
        release.set()
        return MagicMock()

    with patch("httpx.post", side_effect=fake_post):
        ch._dispatch_channel_message(_processing_cm())
        count = len(calls)
        threading.Event().wait(0.3)

    assert calls[0] == "sendChatAction"
    assert len(calls) == count


@pytest.mark.parametrize(
    ("allowed", "conversation_id", "expect_signal"),
    [
        ({"allowed_chat_ids": "222"}, "222", True),
        # A sender-only allowlist can admit a group update, but no reply may be
        # sent to that group, so the progress helper must not post there either.
        ({"allowed_user_ids": "111"}, "-100500", False),
        ({}, "222", False),
    ],
)
def test_progress_signal_only_goes_to_allowlisted_chats(
    monkeypatch, allowed, conversation_id, expect_signal
):
    ch = TelegramChannel(bot_token="tok", **allowed)
    ch.on_message(lambda _cm: None)
    started = threading.Event()
    monkeypatch.setattr(
        TelegramChannel, "_signal_processing", lambda self, *a: started.set()
    )
    cm = _processing_cm()
    cm.conversation_id = conversation_id

    ch._dispatch_channel_message(cm)

    assert started.wait(0.5) is expect_signal


class TestAllowedChatIds:
    """Tests for the allowed_chat_ids enforcement in _poll_loop."""

    def _make_update(self, chat_id: str, text: str = "hello"):
        """Build a minimal fake python-telegram-bot Update object."""
        msg = MagicMock()
        msg.text = text
        msg.message_id = 1
        msg.from_user.id = chat_id
        msg.chat.id = chat_id
        update = MagicMock()
        update.message = msg
        return update

    def _invoke_handle_msg(self, ch: TelegramChannel, chat_id: str, text: str = "hi"):
        """Simulate _poll_loop dispatching a message without starting a thread."""
        from openjarvis.channels._stubs import ChannelMessage

        cm = ChannelMessage(
            channel="telegram",
            sender=chat_id,
            content=text,
            message_id="1",
            conversation_id=chat_id,
        )
        if not ch._is_update_allowed(
            cm.conversation_id,
            cm.sender,
        ):
            return False
        if ch._allowed_user_ids:
            _allowed_users = {
                uid.strip() for uid in ch._allowed_user_ids.split(",") if uid.strip()
            }
            if cm.sender not in _allowed_users:
                return False
        for handler in ch._handlers:
            handler(cm)
        return True

    def test_missing_sender_is_rejected_even_without_allowlist(self):
        ch = TelegramChannel(bot_token="tok")
        assert ch._is_update_allowed("-222", "", "group") is False
        assert ch._is_update_allowed("111", "", "private") is False

    def test_group_chat_requires_explicit_sender_allowlist(self):
        ch = TelegramChannel(
            bot_token="tok",
            allowed_chat_ids="-222",
        )
        assert ch._is_update_allowed("-222", "111", "group") is False

        ch._allowed_user_ids = "111"
        assert ch._is_update_allowed("-222", "111", "group") is True
        assert ch._is_update_allowed("-222", "222", "group") is False

    def test_private_chat_can_use_chat_allowlist(self):
        ch = TelegramChannel(
            bot_token="tok",
            allowed_chat_ids="111",
        )
        assert ch._is_update_allowed("111", "111", "private") is True
        assert ch._is_update_allowed("222", "111", "private") is False

    def test_private_chat_legacy_sender_allowlist_is_not_equal_chat_bypass(self):
        ch = TelegramChannel(
            bot_token="tok",
            allowed_chat_ids="111",
            allowed_senders="111",
        )
        assert ch._is_update_allowed("111", "111", "private") is True
        assert ch._is_update_allowed("111", "222", "private") is False

    def test_private_chat_can_use_sender_allowlist(self):
        ch = TelegramChannel(
            bot_token="tok",
            allowed_user_ids="111",
        )
        assert ch._is_update_allowed("111", "111", "private") is True
        assert ch._is_update_allowed("111", "222", "private") is False

    def test_private_chat_with_chat_and_sender_allowlists_requires_both(self):
        ch = TelegramChannel(
            bot_token="tok",
            allowed_chat_ids="-222",
            allowed_user_ids="111",
        )
        assert ch._is_update_allowed("-222", "111", "private") is True
        assert ch._is_update_allowed("-222", "222", "private") is False
        assert ch._is_update_allowed("-333", "111", "private") is False

    def test_session_locks_are_per_session(self):
        ch = TelegramChannel(bot_token="tok")
        first = ch._get_session_lock("telegram:111:-222")
        first_again = ch._get_session_lock("telegram:111:-222")
        second = ch._get_session_lock("telegram:222:-222")
        assert first is first_again
        assert first is not second

    def test_duplicate_update_id_is_claimed_once(self):
        ch = TelegramChannel(bot_token="tok")
        assert ch._claim_update_id("update-55") is True
        assert ch._claim_update_id("update-55") is False
        assert ch._claim_update_id("update-56") is True

    def test_no_allowlist_rejects_private_chat(self):
        """Private chats fail closed when no chat or sender allowlist exists."""
        ch = TelegramChannel(bot_token="tok", allowed_chat_ids="")
        handler = MagicMock()
        ch.on_message(handler)
        dispatched = self._invoke_handle_msg(ch, "99999")
        assert dispatched is False
        handler.assert_not_called()

    def test_allowlist_passes_listed_chat(self):
        """A chat ID present in the allow-list is dispatched to handlers."""
        ch = TelegramChannel(bot_token="tok", allowed_chat_ids="111,222")
        handler = MagicMock()
        ch.on_message(handler)
        dispatched = self._invoke_handle_msg(ch, "111")
        assert dispatched is True
        handler.assert_called_once()

    def test_allowed_user_id_rejects_unlisted_sender(self):
        ch = TelegramChannel(
            bot_token="tok",
            allowed_chat_ids="",
            allowed_user_ids="111",
        )
        assert ch._is_update_allowed("-333", "111") is True
        assert ch._is_update_allowed("-333", "222") is False

    def test_allowlist_blocks_unlisted_chat(self):
        """A chat ID not in the allow-list is silently dropped (not dispatched)."""
        ch = TelegramChannel(bot_token="tok", allowed_chat_ids="111,222")
        handler = MagicMock()
        ch.on_message(handler)
        dispatched = self._invoke_handle_msg(ch, "999")
        assert dispatched is False
        handler.assert_not_called()

    def test_allowlist_trims_whitespace(self):
        """Spaces around IDs in the allow-list are handled gracefully."""
        ch = TelegramChannel(bot_token="tok", allowed_chat_ids=" 111 , 222 ")
        handler = MagicMock()
        ch.on_message(handler)
        dispatched = self._invoke_handle_msg(ch, "111")
        assert dispatched is True
        handler.assert_called_once()


class TestChannelAgentWiring:
    """Tests for the channel → agent handler wired in serve.py."""

    def test_on_message_handler_invoked_on_message(self):
        """on_message callback registered on a channel is called when a message
        arrives."""
        ch = TelegramChannel(bot_token="tok")
        received = []
        ch.on_message(lambda cm: received.append(cm))

        from openjarvis.channels._stubs import ChannelMessage

        cm = ChannelMessage(
            channel="telegram",
            sender="42",
            content="ping",
            message_id="1",
            conversation_id="42",
        )
        for h in ch._handlers:
            h(cm)

        assert len(received) == 1
        assert received[0].content == "ping"

    def test_multiple_handlers_all_invoked(self):
        """Both handlers registered via on_message are called for the same message."""
        ch = TelegramChannel(bot_token="tok")
        calls_a: list = []
        calls_b: list = []
        ch.on_message(lambda cm: calls_a.append(cm))
        ch.on_message(lambda cm: calls_b.append(cm))

        from openjarvis.channels._stubs import ChannelMessage

        cm = ChannelMessage(
            channel="telegram",
            sender="1",
            content="x",
            message_id="1",
            conversation_id="1",
        )
        for h in ch._handlers:
            h(cm)

        assert len(calls_a) == 1
        assert len(calls_b) == 1
