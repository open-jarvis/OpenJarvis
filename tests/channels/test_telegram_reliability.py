"""Telegram end-to-end reliability, verified at mock/unit level only.

Nothing here touches the network or a real bot: ``httpx.post`` is replaced by a
scripted fake (and a guard fixture fails any test that forgets to), updates are
fed to ``TelegramChannel._process_update`` as fake PTB ``Update`` objects, and
``time.sleep`` is recorded instead of slept.

What can only be verified live (not here): real getUpdates long-polling against
api.telegram.org, real 409 Conflict between two pollers, Telegram's actual
rate-limit/size behaviour, and the real message text rendering in a client.
"""

from __future__ import annotations

import asyncio
import json as jsonlib
import logging
import sys
import threading
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import MagicMock

import httpx
import pytest

from openjarvis.channels import telegram as tg_mod
from openjarvis.channels._stubs import ChannelStatus
from openjarvis.channels.telegram import (
    TelegramChannel,
    redact_telegram_secrets,
    split_telegram_text,
)
from openjarvis.core.events import EventBus, EventType

TOKEN = "987654321:AAFakeTokenForTestsOnly_0123456789abcdef"
TOKEN_URL = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
CHAT = "424242424"
OTHER_CHAT = "999000111"


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, status_code: int = 200, text: str = "", headers=None) -> None:
        self.status_code = status_code
        self.text = text or (jsonlib.dumps({"ok": True}) if status_code == 200 else "")
        self.headers = headers or {}

    def json(self) -> Any:
        return jsonlib.loads(self.text)


def api_error(
    status: int,
    description: str,
    *,
    retry_after: float | None = None,
    headers: Dict[str, str] | None = None,
) -> FakeResponse:
    body: Dict[str, Any] = {
        "ok": False,
        "error_code": status,
        "description": description,
    }
    if retry_after is not None:
        body["parameters"] = {"retry_after": retry_after}
    return FakeResponse(status, jsonlib.dumps(body), headers=headers)


class FakeHttp:
    """Scripted ``httpx.post``: each call consumes one step (default 200 OK)."""

    def __init__(self) -> None:
        self.script: List[Any] = []
        self.calls: List[Dict[str, Any]] = []

    def post(self, url: str, json: Any = None, timeout: Any = None, **_kw: Any):
        self.calls.append({"url": url, "json": dict(json or {}), "timeout": timeout})
        step = self.script.pop(0) if self.script else FakeResponse(200)
        if isinstance(step, BaseException):
            raise step
        return step

    @property
    def payloads(self) -> List[Dict[str, Any]]:
        return [call["json"] for call in self.calls]


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """Fail loudly if any test reaches for a real HTTP client."""

    def blocked(*_a: Any, **_k: Any):
        raise AssertionError("network access is disabled in this test module")

    monkeypatch.setattr(httpx, "post", blocked)
    monkeypatch.setattr(httpx.Client, "send", blocked)
    monkeypatch.setattr(httpx.AsyncClient, "send", blocked)
    # The "still working" typing indicator posts from a helper thread.
    monkeypatch.setattr(TelegramChannel, "_signal_processing", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def _inherit_root_log_level():
    """These tests assert INFO stage lines through caplog.

    ``jarvis`` CLI tests pin the "openjarvis" logger to WARNING for the whole
    process, which would hide them depending on test order; inherit the root
    level (the one caplog controls) instead, and put the old level back.
    """
    logger = logging.getLogger("openjarvis")
    previous = logger.level
    logger.setLevel(logging.NOTSET)
    yield
    logger.setLevel(previous)


@pytest.fixture
def http(monkeypatch) -> FakeHttp:
    fake = FakeHttp()
    monkeypatch.setattr(httpx, "post", fake.post)
    return fake


@pytest.fixture
def sleeps(monkeypatch) -> List[float]:
    recorded: List[float] = []
    monkeypatch.setattr(tg_mod.time, "sleep", lambda seconds: recorded.append(seconds))
    return recorded


def make_channel(**overrides: Any) -> TelegramChannel:
    kwargs: Dict[str, Any] = {
        "bot_token": TOKEN,
        "allowed_chat_ids": CHAT,
        "allowed_user_ids": CHAT,
    }
    kwargs.update(overrides)
    return TelegramChannel(**kwargs)


def make_update(
    update_id: int = 7001,
    text: str | None = "שלום",
    *,
    chat_id: str = CHAT,
    sender_id: str | None = CHAT,
    chat_type: str = "private",
    message_id: int = 55,
    **content: Any,
) -> SimpleNamespace:
    message = SimpleNamespace(
        text=text,
        message_id=message_id,
        chat=SimpleNamespace(id=int(chat_id), type=chat_type),
        from_user=None if sender_id is None else SimpleNamespace(id=int(sender_id)),
        **content,
    )
    return SimpleNamespace(update_id=update_id, message=message)


def process(channel: TelegramChannel, update: Any) -> None:
    asyncio.run(channel._process_update(update))


def stages(caplog) -> List[Dict[str, str]]:
    """Parse the structured ``telegram_event`` log lines."""
    parsed: List[Dict[str, str]] = []
    for record in caplog.records:
        message = record.getMessage()
        if not message.startswith("telegram_event "):
            continue
        fields = dict(
            part.split("=", 1) for part in message[len("telegram_event ") :].split(" ")
        )
        fields["_level"] = record.levelname
        parsed.append(fields)
    return parsed


def stage_names(caplog) -> List[str]:
    return [line["stage"] for line in stages(caplog)]


def everything_logged(caplog) -> str:
    """Every textual surface of every captured record, incl. tracebacks."""
    chunks = [caplog.text]
    for record in caplog.records:
        chunks.extend(
            [
                record.getMessage(),
                str(record.msg),
                str(record.args),
                str(record.exc_text or ""),
                str(record.exc_info or ""),
                record.name,
            ]
        )
    return "\n".join(chunks)


# ---------------------------------------------------------------------------
# 1. Polling + inbound reception
# ---------------------------------------------------------------------------


class TestPollingAndOffsets:
    """Offsets/backoff are owned by python-telegram-bot; these tests pin the
    behaviour the adapter relies on, against the installed library version."""

    def test_poller_never_drops_pending_updates_on_start(self):
        """start_polling(drop_pending_updates=False): nothing is skipped on boot.

        The adapter also passes its error callback so a 409 Conflict or network
        error is recorded in ``diagnostics()`` instead of only a library log.
        """
        import inspect

        source = inspect.getsource(tg_mod.TelegramChannel._run_polling_lifecycle)
        assert "drop_pending_updates=False" in source
        assert "drop_pending_updates=True" not in source
        assert "error_callback=self._on_polling_error" in source

    def test_updater_confirms_offset_and_confirms_again_on_shutdown(self):
        """offset == last update_id + 1, re-sent each poll; the final
        get_updates on stop() acknowledges everything fetched, so a restart
        neither re-receives nor skips confirmed updates."""
        telegram = pytest.importorskip("telegram")
        ext = pytest.importorskip("telegram.ext")

        class FakeBot:
            def __init__(self, batches):
                self.batches = list(batches)
                self.offsets: List[Any] = []
                self.delete_webhook_calls: List[Any] = []

            async def initialize(self):
                pass

            async def shutdown(self):
                pass

            async def delete_webhook(self, drop_pending_updates=None):
                self.delete_webhook_calls.append(drop_pending_updates)

            async def get_updates(self, offset=None, **_kw):
                self.offsets.append(offset)
                if self.batches:
                    return self.batches.pop(0)
                await asyncio.sleep(0.01)  # long-poll stand-in: no busy loop
                return ()

        bot = FakeBot(
            [
                [telegram.Update(update_id=10), telegram.Update(update_id=11)],
                [telegram.Update(update_id=12)],
            ]
        )

        async def scenario():
            queue: asyncio.Queue = asyncio.Queue()
            updater = ext.Updater(bot, queue)
            await updater.initialize()
            await updater.start_polling(drop_pending_updates=False)
            for _ in range(300):
                if len(bot.offsets) >= 3:
                    break
                await asyncio.sleep(0.01)
            await updater.stop()
            await updater.shutdown()
            return [queue.get_nowait().update_id for _ in range(queue.qsize())]

        delivered = asyncio.run(scenario())

        assert delivered == [10, 11, 12]
        assert bot.delete_webhook_calls == [False]  # pending updates kept
        assert bot.offsets[:3] == [0, 12, 13]  # last update_id + 1
        assert bot.offsets[-1] == 13  # acknowledged on graceful stop

    @pytest.mark.filterwarnings("ignore::DeprecationWarning")
    def test_network_retry_loop_backoff_is_bounded_and_never_busy(self, monkeypatch):
        """409 Conflict / network errors / 429 RetryAfter: reported, retried,
        backed off (<=30s), RetryAfter honoured, loop never aborts or spins."""
        pytest.importorskip("telegram")
        from telegram.error import Conflict, NetworkError, RetryAfter, TimedOut

        networkloop = pytest.importorskip("telegram.ext._utils.networkloop")

        script: List[BaseException] = [
            Conflict("terminated by other getUpdates request"),
            NetworkError("connection reset"),
            NetworkError("connection reset"),
            RetryAfter(7),
            TimedOut("read timed out"),
        ] + [NetworkError("down")] * 12
        state = {"running": True}
        reported: List[BaseException] = []
        slept: List[float] = []
        real_sleep = asyncio.sleep

        async def fake_sleep(seconds: float) -> None:
            slept.append(seconds)
            await real_sleep(0)

        async def action() -> None:
            if script:
                raise script.pop(0)
            state["running"] = False

        monkeypatch.setattr(networkloop.asyncio, "sleep", fake_sleep)
        asyncio.run(
            networkloop.network_retry_loop(
                action_cb=action,
                on_err_cb=reported.append,
                description="Polling Updates",
                interval=0.0,
                is_running=lambda: state["running"],
                max_retries=-1,
                repeat_on_success=True,
            )
        )

        assert script == [] and state["running"] is False  # survived every error
        assert isinstance(reported[0], Conflict)  # 409 is surfaced, not hidden
        assert slept[:3] == [1, 1.5, 2.25]  # exponential backoff from 1s
        assert 7.5 in slept  # RetryAfter(7) + 0.5s slack
        assert all(0 < delay <= 30 for delay in slept)  # bounded, never a spin

    def test_update_id_memory_is_fifo_bounded(self):
        """The in-memory duplicate guard is bounded and evicts oldest-first, so
        a recent update id is never forgotten while an old one is evicted."""
        ch = make_channel()
        limit = tg_mod._MAX_TRACKED_UPDATE_IDS
        for update_id in range(limit + 5):
            assert ch._claim_update_id(str(update_id)) is True
        assert len(ch._processed_update_ids) == limit
        assert ch._claim_update_id(str(limit + 4)) is False  # newest still guarded
        assert ch._claim_update_id("0") is True  # oldest evicted first

    def test_duplicate_update_is_dispatched_once(self, http):
        ch = make_channel()
        handler = MagicMock()
        ch.on_message(handler)

        process(ch, make_update(7001))
        process(ch, make_update(7001))  # Telegram re-delivers the same update
        process(ch, make_update(7002))

        assert handler.call_count == 2
        assert [m.args[0].metadata["update_id"] for m in handler.call_args_list] == [
            "7001",
            "7002",
        ]

    def test_edited_and_channel_post_updates_are_ignored(self, http):
        ch = make_channel()
        handler = MagicMock()
        ch.on_message(handler)

        process(ch, SimpleNamespace(update_id=1, message=None))  # edited / channel

        handler.assert_not_called()
        assert http.calls == []


# ---------------------------------------------------------------------------
# 2. Authorization (fail closed)
# ---------------------------------------------------------------------------


class TestAuthorizationFailsClosed:
    @pytest.mark.parametrize(
        ("overrides", "update_kwargs"),
        [
            pytest.param(
                {}, {"chat_id": OTHER_CHAT, "sender_id": OTHER_CHAT}, id="chat"
            ),
            pytest.param({}, {"sender_id": OTHER_CHAT}, id="sender-in-good-chat"),
            pytest.param({}, {"sender_id": None}, id="anonymous-sender"),
            pytest.param(
                {},
                {"chat_id": "-1001234567890", "chat_type": "supergroup"},
                id="group-with-authorized-user",
            ),
            pytest.param(
                {"allowed_chat_ids": "-1001234567890", "allowed_user_ids": ""},
                {"chat_id": "-1001234567890", "chat_type": "group"},
                id="group-with-chat-allowlist-only",
            ),
            pytest.param(
                {"allowed_chat_ids": "", "allowed_user_ids": ""},
                {},
                id="no-allowlist-at-all",
            ),
            pytest.param(
                {"allowed_chat_ids": "-1009998887776", "allowed_user_ids": ""},
                {"chat_id": "-1009998887776", "chat_type": "channel"},
                id="channel-chat",
            ),
        ],
    )
    @pytest.mark.parametrize("content", ["text", "voice"])
    def test_unauthorized_update_is_silent(
        self, http, caplog, overrides, update_kwargs, content
    ):
        caplog.set_level(logging.DEBUG)
        bus = EventBus(record_history=True)
        ch = make_channel(bus=bus, **overrides)
        handler = MagicMock()
        ch.on_message(handler)
        if content == "voice":
            update = make_update(text=None, voice=SimpleNamespace(), **update_kwargs)
        else:
            update = make_update(**update_kwargs)

        process(ch, update)

        handler.assert_not_called()  # no agent run => no session write downstream
        assert http.calls == []  # no reply of any kind
        assert not any(
            e.event_type == EventType.CHANNEL_MESSAGE_RECEIVED for e in bus.history
        )
        assert len(ch._processed_update_ids) == 0  # nothing remembered either
        assert stage_names(caplog) == ["received", "rejected"]
        assert stages(caplog)[-1]["_level"] == "WARNING"

    def test_authorized_private_chat_is_dispatched(self, http):
        ch = make_channel()
        handler = MagicMock()
        ch.on_message(handler)

        process(ch, make_update())

        handler.assert_called_once()
        message = handler.call_args.args[0]
        assert message.conversation_id == CHAT and message.sender == CHAT

    def test_reply_goes_to_the_same_authorized_chat(self, http):
        ch = make_channel()
        ch.on_message(
            lambda cm: ch.send(
                cm.conversation_id, "תשובה", conversation_id=cm.message_id
            )
        )

        process(ch, make_update(message_id=55))

        assert len(http.calls) == 1
        payload = http.payloads[0]
        assert payload["chat_id"] == CHAT
        assert payload["reply_to_message_id"] == "55"

    def test_send_refuses_chat_outside_allowlist(self, http, caplog):
        caplog.set_level(logging.DEBUG)
        ch = make_channel()

        assert ch.send(OTHER_CHAT, "leak?") is False

        assert http.calls == []
        failed = [s for s in stages(caplog) if s["stage"] == "delivery_failed"]
        assert failed and failed[0]["error_class"] == "RecipientNotAllowed"


# ---------------------------------------------------------------------------
# 3. Delivery
# ---------------------------------------------------------------------------


class TestDeliverySplitting:
    def test_long_text_is_split_losslessly_at_line_boundaries(self):
        text = "\n".join(f"שורה {i} " + "x" * 60 for i in range(400))
        chunks = split_telegram_text(text)

        assert "".join(chunks) == text
        assert len(chunks) >= 6
        assert all(len(chunk) <= 4096 for chunk in chunks)
        assert all(chunk.endswith("\n") for chunk in chunks[:-1])

    def test_text_without_boundaries_is_hard_cut_losslessly(self):
        text = "א" * 10000
        chunks = split_telegram_text(text)
        assert "".join(chunks) == text
        assert [len(c) for c in chunks] == [4096, 4096, 1808]

    def test_astral_characters_stay_within_utf16_budget(self):
        text = "😀" * 3000  # 2 UTF-16 units each
        chunks = split_telegram_text(text)
        assert "".join(chunks) == text
        assert all(tg_mod._utf16_len(chunk) <= 4096 for chunk in chunks)

    def test_exactly_at_limit_is_one_chunk(self):
        assert split_telegram_text("a" * 4096) == ["a" * 4096]
        assert len(split_telegram_text("a" * 4097)) == 2

    def test_send_posts_every_chunk_in_order_to_the_same_chat(self, http):
        ch = make_channel()
        text = ("מילה " * 2000).strip()  # ~10k chars, spaces to split on

        assert ch.send(CHAT, text, conversation_id="55") is True

        assert len(http.calls) >= 3
        assert "".join(p["text"] for p in http.payloads) == text
        assert all(len(p["text"]) <= 4096 for p in http.payloads)
        assert {p["chat_id"] for p in http.payloads} == {CHAT}
        status = ch.get_last_send_status()
        assert status["success"] and status["delivered_chunks"] == len(http.calls)


class TestDeliveryFallbacks:
    def test_markdown_error_on_one_chunk_falls_back_to_plain_for_that_chunk(
        self, http, caplog
    ):
        caplog.set_level(logging.DEBUG)
        http.script = [
            api_error(400, "Bad Request: can't parse entities: bad _ here"),
            FakeResponse(200),  # plain-text retry of chunk 1
            FakeResponse(200),  # chunk 2 sent normally
        ]
        ch = make_channel()
        text = "snake_case " * 600  # two chunks

        assert ch.send(CHAT, text) is True

        assert len(http.calls) == 3
        assert "parse_mode" in http.payloads[0]
        assert "parse_mode" not in http.payloads[1]
        assert http.payloads[1]["text"] == http.payloads[0]["text"]
        assert "parse_mode" in http.payloads[2]  # next chunk tried Markdown again
        assert "parse_fallback" in stage_names(caplog)

    def test_deleted_original_message_still_gets_an_answer(self, http, caplog):
        caplog.set_level(logging.DEBUG)
        http.script = [
            api_error(400, "Bad Request: message to be replied not found"),
            FakeResponse(200),
        ]
        ch = make_channel()

        assert ch.send(CHAT, "תשובה", conversation_id="55") is True

        assert http.payloads[0]["reply_to_message_id"] == "55"
        assert "reply_to_message_id" not in http.payloads[1]
        assert http.payloads[1]["chat_id"] == CHAT
        assert "reply_ref_fallback" in stage_names(caplog)

    def test_429_honours_retry_after_from_json_body(self, http, sleeps):
        http.script = [api_error(429, "Too Many Requests", retry_after=3)]
        ch = make_channel()

        assert ch.send(CHAT, "hi") is True

        assert sleeps == [3.0]
        assert len(http.calls) == 2

    def test_429_header_takes_precedence_over_body(self, http, sleeps):
        http.script = [
            api_error(429, "slow down", retry_after=9, headers={"Retry-After": "2"})
        ]
        ch = make_channel()

        assert ch.send(CHAT, "hi") is True
        assert sleeps == [2.0]

    def test_429_is_retried_a_bounded_number_of_times(self, http, sleeps):
        http.script = [api_error(429, "slow down", retry_after=1)] * 10
        ch = make_channel()

        assert ch.send(CHAT, "hi") is False

        assert len(http.calls) == 3  # first try + 2 retries, then give up
        assert sleeps == [1.0, 1.0]
        assert ch.get_last_send_status()["http_status"] == 429

    def test_429_with_long_flood_wait_is_reported_not_slept_inline(
        self, http, sleeps, caplog
    ):
        caplog.set_level(logging.DEBUG)
        http.script = [api_error(429, "flood", retry_after=120)]
        ch = make_channel()

        assert ch.send(CHAT, "hi") is False

        assert sleeps == []  # never blocks a handler thread for 2 minutes
        assert len(http.calls) == 1  # and never retries early (would extend ban)
        assert ch.get_last_send_status()["retry_after"] == 120.0
        failed = [s for s in stages(caplog) if s["stage"] == "delivery_failed"]
        assert failed[0]["http_status"] == "429"
        assert failed[0]["_level"] == "WARNING"

    def test_5xx_is_ambiguous_and_never_retried(self, http, sleeps):
        http.script = [
            api_error(503, "unavailable"),
            api_error(502, "bad gateway"),
        ]
        ch = make_channel()

        assert ch.send(CHAT, "hi") is False

        assert len(http.calls) == 1
        assert sleeps == []
        status = ch.get_last_send_status()
        assert status["success"] is False
        assert status["http_status"] == 503

    def test_persistent_5xx_is_ambiguous_and_not_retried(
        self, http, sleeps, caplog
    ):
        caplog.set_level(logging.DEBUG)
        http.script = [api_error(500, "Internal Server Error")] * 10
        ch = make_channel()

        assert ch.send(CHAT, "hi") is False

        assert len(http.calls) == 1
        assert sleeps == []
        status = ch.get_last_send_status()
        assert status["success"] is False and status["http_status"] == 500
        failed = [s for s in stages(caplog) if s["stage"] == "delivery_failed"]
        assert failed and failed[0]["_level"] == "WARNING"
        assert failed[0]["error_class"] == "TelegramAPIError"

    def test_transport_error_is_retried_then_succeeds(self, http, sleeps):
        http.script = [httpx.ConnectError("temporary failure in name resolution")]
        ch = make_channel()

        assert ch.send(CHAT, "hi") is True
        assert len(http.calls) == 2 and sleeps == [0.5]

    def test_persistent_transport_error_is_bounded_and_reported(
        self, http, sleeps, caplog
    ):
        """Connect-phase errors (request never left) are retried, then reported.

        A read/write timeout is deliberately NOT in this group: the request may
        already have been processed, so it is never re-posted (see
        tests/channels/test_telegram_delivery_semantics.py).
        """
        caplog.set_level(logging.DEBUG)
        http.script = [httpx.ConnectTimeout("timed out")] * 10
        ch = make_channel()

        assert ch.send(CHAT, "hi") is False

        assert len(http.calls) == 3
        assert ch.get_last_send_status()["error_class"] == "ConnectTimeout"
        failed = [s for s in stages(caplog) if s["stage"] == "delivery_failed"]
        assert failed[0]["error_class"] == "ConnectTimeout"
        assert failed[0]["_level"] == "WARNING"  # visible at default log level

    def test_non_transient_exception_is_not_retried(self, http, sleeps):
        http.script = [ValueError("bug, not a network problem")]
        ch = make_channel()

        assert ch.send(CHAT, "hi") is False
        assert len(http.calls) == 1 and sleeps == []

    @pytest.mark.parametrize("status", [400, 401, 403, 404])
    def test_permanent_4xx_is_not_retried(self, http, sleeps, status):
        http.script = [api_error(status, "Forbidden: bot was blocked by the user")]
        ch = make_channel()

        assert ch.send(CHAT, "hi") is False
        assert len(http.calls) == 1 and sleeps == []

    def test_partial_delivery_is_reported_without_resending_chunk(self, http, sleeps):
        http.script = [FakeResponse(200)] + [api_error(500, "boom")]
        ch = make_channel()
        text = ("מילה " * 1000).strip()  # two chunks

        assert ch.send(CHAT, text) is False

        status = ch.get_last_send_status()
        assert status["partial"] is True
        assert status["delivered_chunks"] == 1 and status["total_chunks"] == 2
        assert len(http.calls) == 2
        assert sleeps == []


# ---------------------------------------------------------------------------
# 4. Non-text messages
# ---------------------------------------------------------------------------


class TestNonTextMessages:
    @pytest.mark.parametrize(
        "content",
        [
            {"voice": SimpleNamespace(file_id="v")},
            {"photo": [SimpleNamespace(file_id="p")]},
            {"sticker": SimpleNamespace(file_id="s")},
            {"document": SimpleNamespace(file_id="d")},
            {"video_note": SimpleNamespace(file_id="n")},
            {"location": SimpleNamespace(latitude=1.0, longitude=2.0)},
        ],
        ids=lambda c: next(iter(c)),
    )
    def test_authorized_non_text_gets_one_polite_text_only_reply(
        self, http, caplog, content
    ):
        caplog.set_level(logging.DEBUG)
        bus = EventBus(record_history=True)
        ch = make_channel(bus=bus)
        handler = MagicMock()
        ch.on_message(handler)

        process(ch, make_update(text=None, message_id=77, **content))

        handler.assert_not_called()  # never reaches the agent/session layer
        assert len(http.calls) == 1
        payload = http.payloads[0]
        assert payload["chat_id"] == CHAT
        assert payload["reply_to_message_id"] == "77"
        assert "טקסט" in payload["text"] and "text messages" in payload["text"]
        assert "non_text" in stage_names(caplog)
        assert stage_names(caplog)[-1] == "handled"
        assert stages(caplog)[-1]["replied"] == "yes"

    def test_service_messages_get_no_reply(self, http, caplog):
        caplog.set_level(logging.DEBUG)
        ch = make_channel()

        process(ch, make_update(text=None, new_chat_members=[SimpleNamespace()]))

        assert http.calls == []
        assert "ignored" in stage_names(caplog)

    def test_unauthorized_non_text_gets_no_reply(self, http):
        ch = make_channel()

        process(
            ch,
            make_update(
                text=None,
                voice=SimpleNamespace(),
                chat_id=OTHER_CHAT,
                sender_id=OTHER_CHAT,
            ),
        )

        assert http.calls == []

    def test_duplicate_non_text_update_is_answered_once(self, http):
        ch = make_channel()
        update = make_update(text=None, voice=SimpleNamespace())

        process(ch, update)
        process(ch, update)

        assert len(http.calls) == 1

    def test_failed_non_text_reply_is_reported(self, http, sleeps, caplog):
        caplog.set_level(logging.DEBUG)
        http.script = [api_error(500, "boom")]
        ch = make_channel()

        process(ch, make_update(text=None, voice=SimpleNamespace()))

        assert stages(caplog)[-1]["stage"] == "handled"
        assert stages(caplog)[-1]["replied"] == "no"
        assert "delivery_failed" in stage_names(caplog)

    def test_poller_registers_a_handler_that_receives_non_text(self, monkeypatch):
        """filters.ALL (not TEXT-only) so voice/photo updates are not dropped
        by PTB before the adapter can answer them."""
        ch = make_channel()
        registered: List[Any] = []
        app = SimpleNamespace(add_handler=registered.append)
        builder = MagicMock()
        builder.token.return_value = builder
        builder.build.return_value = app
        telegram_ext = SimpleNamespace(
            ApplicationBuilder=lambda: builder,
            MessageHandler=lambda flt, callback: SimpleNamespace(
                filters=flt, callback=callback
            ),
            filters=SimpleNamespace(TEXT="TEXT-ONLY", ALL="EVERYTHING"),
        )
        monkeypatch.setitem(sys.modules, "telegram.ext", telegram_ext)

        async def no_lifecycle(_app, _stop):
            return None

        monkeypatch.setattr(ch, "_run_polling_lifecycle", no_lifecycle)
        ch._poll_loop()

        assert [h.filters for h in registered] == ["EVERYTHING"]


# ---------------------------------------------------------------------------
# 5. Structured diagnostics + secret hygiene
# ---------------------------------------------------------------------------


class TestStructuredDiagnostics:
    def test_full_pipeline_emits_correlated_stage_lines(self, http, caplog):
        caplog.set_level(logging.DEBUG)
        ch = make_channel()
        ch.on_message(
            lambda cm: ch.send(
                cm.conversation_id, "תשובה פרטית", conversation_id=cm.message_id
            )
        )

        process(ch, make_update(update_id=7001, text="סיסמה-סודית-ZZZ"))

        lines = stages(caplog)
        assert [s["stage"] for s in lines] == [
            "received",
            "authorized",
            "dispatched",
            "reply_generated",
            "delivered",
            "handled",
        ]
        assert {s["cid"] for s in lines} == {"tg-7001"}  # one id end to end
        assert {s["update_id"] for s in lines} == {"7001"}
        assert {s["chat"] for s in lines} == {"*2424"}  # last four only
        assert all(int(s["latency_ms"]) >= 0 for s in lines)
        assert lines[0]["chars"] == str(len("סיסמה-סודית-ZZZ"))  # length, not body
        assert lines[-1]["replied"] == "yes"

    def test_log_lines_are_single_line_key_value(self, http, caplog):
        caplog.set_level(logging.DEBUG)
        ch = make_channel()
        ch.on_message(lambda cm: None)

        process(ch, make_update())

        for record in caplog.records:
            message = record.getMessage()
            if message.startswith("telegram_event "):
                assert "\n" not in message
                for part in message[len("telegram_event ") :].split(" "):
                    assert "=" in part

    def test_bodies_and_full_chat_ids_are_never_logged(self, http, caplog):
        caplog.set_level(logging.DEBUG)
        secret_body = "הסיסמה-שלי-היא-Zq9Xv7"
        secret_reply = "התשובה-הסודית-Kp3Lm2"
        ch = make_channel()
        ch.on_message(
            lambda cm: ch.send(
                cm.conversation_id, secret_reply, conversation_id=cm.message_id
            )
        )

        process(ch, make_update(text=secret_body))

        logged = everything_logged(caplog)
        assert secret_body not in logged and secret_reply not in logged
        assert CHAT not in logged and OTHER_CHAT not in logged

    def test_unauthorized_path_logs_received_and_rejected_only(self, http, caplog):
        caplog.set_level(logging.DEBUG)
        ch = make_channel()

        process(ch, make_update(chat_id=OTHER_CHAT, sender_id=OTHER_CHAT))

        lines = stages(caplog)
        assert [s["stage"] for s in lines] == ["received", "rejected"]
        assert lines[1]["reason"] == "not_allowlisted"
        assert OTHER_CHAT not in everything_logged(caplog)

    def test_duplicate_update_is_logged_as_duplicate(self, http, caplog):
        caplog.set_level(logging.DEBUG)
        ch = make_channel()
        ch.on_message(lambda cm: None)

        process(ch, make_update(update_id=9))
        caplog.clear()
        process(ch, make_update(update_id=9))

        assert stage_names(caplog) == ["received", "authorized", "duplicate"]

    def test_handler_exception_is_reported_with_class_only(self, http, caplog):
        caplog.set_level(logging.DEBUG)
        ch = make_channel()

        def boom(cm):
            raise RuntimeError("agent exploded")

        ch.on_message(boom)

        process(ch, make_update())

        errors = [s for s in stages(caplog) if s["stage"] == "handler_error"]
        assert errors and errors[0]["error_class"] == "RuntimeError"
        assert errors[0]["_level"] == "ERROR"
        assert stage_names(caplog)[-1] == "handled"
        assert stages(caplog)[-1]["replied"] == "no"


class TestNoTokenInLogs:
    """The bot token appears in every Bot API URL and in some library error
    messages.  It must never reach a log record, on success or failure."""

    def _drive(self, ch: TelegramChannel, *, reply: bool = True) -> None:
        if reply:
            ch.on_message(
                lambda cm: ch.send(
                    cm.conversation_id, "תשובה", conversation_id=cm.message_id
                )
            )
        process(ch, make_update())

    def _assert_clean(self, caplog) -> None:
        logged = everything_logged(caplog)
        assert TOKEN not in logged
        assert TOKEN.split(":", 1)[1] not in logged  # secret half alone
        assert f"bot{TOKEN}" not in logged

    def test_success_path(self, http, caplog):
        caplog.set_level(logging.DEBUG)
        self._drive(make_channel())
        assert "delivered" in stage_names(caplog)
        self._assert_clean(caplog)

    def test_api_error_that_echoes_the_url(self, http, sleeps, caplog):
        caplog.set_level(logging.DEBUG)
        echo = api_error(500, f"upstream failure at {TOKEN_URL}")
        http.script = [echo] * 3
        self._drive(make_channel())
        assert "delivery_failed" in stage_names(caplog)
        self._assert_clean(caplog)

    def test_transport_error_whose_message_contains_the_url(
        self, http, sleeps, caplog
    ):
        caplog.set_level(logging.DEBUG)
        cause = OSError(f"connect to {TOKEN_URL} failed")
        error = httpx.ConnectError(f"All connection attempts failed: {TOKEN_URL}")
        error.__cause__ = cause
        http.script = [error] * 3
        self._drive(make_channel())
        assert "delivery_failed" in stage_names(caplog)
        self._assert_clean(caplog)

    def test_429_that_echoes_the_url(self, http, sleeps, caplog):
        caplog.set_level(logging.DEBUG)
        http.script = [api_error(429, f"flood {TOKEN_URL}", retry_after=300)]
        self._drive(make_channel())
        self._assert_clean(caplog)

    def test_handler_traceback_containing_the_url(self, http, caplog):
        caplog.set_level(logging.DEBUG)
        ch = make_channel()

        def boom(cm):
            try:
                raise OSError(f"inner {TOKEN_URL}")
            except OSError as inner:
                raise RuntimeError(f"outer {TOKEN_URL}") from inner

        ch.on_message(boom)
        process(ch, make_update())

        assert any(r.levelno >= logging.ERROR and r.exc_text for r in caplog.records)
        self._assert_clean(caplog)

    def test_unauthorized_path(self, http, caplog):
        caplog.set_level(logging.DEBUG)
        ch = make_channel()
        process(ch, make_update(chat_id=OTHER_CHAT, sender_id=OTHER_CHAT))
        self._assert_clean(caplog)

    def test_poller_failure_quoting_the_token(self, monkeypatch, caplog):
        """python-telegram-bot's InvalidToken message embeds the token."""
        caplog.set_level(logging.DEBUG)
        ch = make_channel()
        app = SimpleNamespace(add_handler=lambda handler: None)
        builder = MagicMock()
        builder.token.return_value = builder
        builder.build.return_value = app
        telegram_ext = SimpleNamespace(
            ApplicationBuilder=lambda: builder,
            MessageHandler=lambda flt, callback: None,
            filters=SimpleNamespace(TEXT=object(), ALL=object()),
        )
        monkeypatch.setitem(sys.modules, "telegram.ext", telegram_ext)

        async def rejected(_app, _stop):
            raise RuntimeError(f"The token `{TOKEN}` was rejected by the server.")

        monkeypatch.setattr(ch, "_run_polling_lifecycle", rejected)
        ch._poll_loop()

        assert ch.status() == ChannelStatus.ERROR
        failed = [s for s in stages(caplog) if s["stage"] == "poll_loop_failed"]
        assert failed and failed[0]["error_class"] == "RuntimeError"
        assert failed[0]["_level"] == "ERROR"  # a dead poller is not silent
        self._assert_clean(caplog)

    def test_typing_indicator_failure(self, monkeypatch, caplog):
        caplog.set_level(logging.DEBUG)

        def failing_post(url, **_kw):
            raise httpx.ConnectError(f"cannot reach {url}")

        monkeypatch.setattr(httpx, "post", failing_post)

        class OneShotEvent(threading.Event):
            """First wait() times out (slow reply), second reports done."""

            waits = 0

            def wait(self, timeout=None):
                self.waits += 1
                return self.waits > 1

        # The autouse fixture stubs the method; run the real body.
        _ORIGINAL_SIGNAL_PROCESSING(make_channel(), CHAT, "1", OneShotEvent())

        self._assert_clean(caplog)

    def test_httpx_info_line_for_a_telegram_url_is_redacted(self, caplog):
        caplog.set_level(logging.DEBUG)
        logging.getLogger("httpx").info(
            'HTTP Request: %s %s "%s"',
            "POST",
            f"https://api.telegram.org/bot{TOKEN}/getUpdates",
            "HTTP/1.1 200 OK",
        )
        assert "api.telegram.org" in caplog.text  # still useful
        self._assert_clean(caplog)

    def test_httpx_records_for_other_hosts_are_left_untouched(self, caplog):
        caplog.set_level(logging.DEBUG)
        url = httpx.URL("https://example.org/data?appid=k")
        logging.getLogger("httpx").info('HTTP Request: %s %s', "GET", url)
        record = caplog.records[-1]
        assert isinstance(record.args, tuple) and record.args[1] is url


class TestRedactionHelper:
    @pytest.mark.parametrize(
        "text",
        [
            f"POST {TOKEN_URL} failed",
            f"https://api.telegram.org/bot{TOKEN}/getUpdates",
            f"https://api.telegram.org/file/bot{TOKEN}/photos/file_1.jpg",
            f"The token `{TOKEN}` was rejected by the server.",
            f"raw {TOKEN} in text",
        ],
    )
    def test_token_is_removed(self, text):
        assert TOKEN not in redact_telegram_secrets(text)
        assert TOKEN.split(":", 1)[1] not in redact_telegram_secrets(text)

    def test_unregistered_token_shaped_values_are_removed_by_pattern(self):
        shaped = "123456789:AAH_unregistered-looking-token-value-0001"
        assert shaped not in redact_telegram_secrets(f"x https://h/bot{shaped}/y")
        assert shaped not in redact_telegram_secrets(f"bare {shaped}")

    def test_ordinary_text_is_preserved(self):
        assert redact_telegram_secrets("hello bottom line 12:30") == (
            "hello bottom line 12:30"
        )

    def test_filter_is_installed_once_on_the_expected_loggers(self):
        names = "openjarvis.telegram.token_redaction"
        tg_mod._install_log_redaction()
        tg_mod._install_log_redaction()
        for logger_name in (tg_mod.__name__, "httpx"):
            installed = [
                f
                for f in logging.getLogger(logger_name).filters
                if getattr(f, "name", None) == names
            ]
            assert len(installed) == 1


_ORIGINAL_SIGNAL_PROCESSING = TelegramChannel._signal_processing
