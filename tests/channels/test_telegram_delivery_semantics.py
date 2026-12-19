"""Telegram delivery semantics, proven at mock level through the delivery ledger.

adapter (``send_detailed``) -> bridge (``send_to``) -> sqlite ledger, with only
``httpx.post`` scripted.  Nothing touches the network or a real bot.

Documented semantics (also in ``SendOutcome`` / ``session_store`` docstrings):

* ``delivered``        -- the Bot API acknowledged EVERY chunk (message ids).
* ``delivery_failed``  -- definitely NOT accepted: 4xx other than flood control,
  429 after the bounded retries, connect errors before any byte was sent, no
  token / recipient.  Retried only inside the adapter's bounded budget.
* ``delivery_unknown`` -- ambiguous: read/write timeout or any error after the
  request may have been processed, 5xx after the bounded retries, a partial
  multi-chunk delivery.  NEVER resent automatically.

This is deliberately NOT exactly-once: at-least-once for definitely-not-accepted
failures within the bounded retries, no automatic resend for unknown outcomes.

Not verifiable offline: real Telegram latency/flood control, real TCP resets.
"""

from __future__ import annotations

import dataclasses
import json as jsonlib
import logging
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest

pytest.importorskip("fastapi", reason="openjarvis[server] not installed")

from openjarvis.channels import telegram as tg_mod
from openjarvis.channels._stubs import BaseChannel, ChannelMessage, ChannelStatus
from openjarvis.channels.telegram import (
    SendOutcome,
    TelegramChannel,
    split_telegram_text,
)
from openjarvis.core.events import EventBus
from openjarvis.server import session_store as ss
from openjarvis.server.channel_bridge import ChannelBridge
from tests.channels.telegram_delivery_helpers import (
    CHAT,
    FIRST_MESSAGE_ID,
    REPLY,
    REQUESTER,
    SESSION_KEY,
    STRANGER,
    TOKEN,
    TOKEN_SECRET_HALF,
    TOKEN_URL,
    FakeHttp,
    FakeResponse,
    SimulatedCrash,
    accepted,
    api_error,
    build_stack,
    cid,
    count,
    db_file_text,
    deliver,
    dump_ledger,
    everything_logged,
    install_network_guards,
    state_of,
    update,
)

LONG_TEXT = ("מילה " * 1000).strip()  # ~5k chars => exactly two chunks
UPDATE_ID = 7001


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    install_network_guards(monkeypatch)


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


@pytest.fixture
def stack(tmp_path):
    s = build_stack(tmp_path / "sessions.db")
    yield s
    try:
        s.bridge.close()
    except Exception:
        pass


def ledgered_send(stack, content: str = "hi", update_id: int = UPDATE_ID) -> bool:
    """Put one row in ``reply_generated`` (as the bridge does) and send."""
    stack.store.begin_delivery(
        "telegram",
        cid(update_id),
        update_id=str(update_id),
        chat_id=CHAT,
        requester_id=REQUESTER,
        owner_id=REQUESTER,
        session_key=SESSION_KEY,
        reply_to_message_id="55",
    )
    for step in ("processing", "reply_generated"):
        assert stack.store.advance_delivery("telegram", cid(update_id), step)
    return stack.bridge.send_to(
        "telegram",
        CHAT,
        content,
        conversation_id="55",
        requester_id=REQUESTER,
        chat_id=CHAT,
        correlation_id=cid(update_id),
        owner_id=REQUESTER,
    )


# ---------------------------------------------------------------------------
# Scenario table: (script, state, http calls, sleeps, ledger expectations)
# ---------------------------------------------------------------------------

RATE_LIMIT = api_error(429, "Too Many Requests", retry_after=3)
SCENARIOS = [
    pytest.param(
        [RATE_LIMIT],
        dict(
            state="delivered",
            calls=2,
            sleeps=[3.0],
            accepted=1,
            total=1,
            ids=[FIRST_MESSAGE_ID],
            error="",
            attempts=2,
        ),
        id="429-retry_after-then-success",
    ),
    pytest.param(
        [api_error(429, "slow down", retry_after=1)] * 10,
        dict(
            state="delivery_failed",
            calls=3,
            sleeps=[1.0, 1.0],
            accepted=0,
            total=1,
            ids=[],
            error="TelegramAPIError",
            status=429,
            retry_after=1.0,
            attempts=3,
        ),
        id="429-exhausted",
    ),
    pytest.param(
        [api_error(429, "flood", retry_after=120)],
        dict(
            state="delivery_failed",
            calls=1,
            sleeps=[],
            accepted=0,
            total=1,
            ids=[],
            error="TelegramAPIError",
            status=429,
            retry_after=120.0,
            attempts=1,
        ),
        id="429-long-flood-not-slept",
    ),
    pytest.param(
        [api_error(503, "unavailable"), api_error(502, "bad gateway")],
        dict(
            state="delivery_unknown",
            calls=1,
            sleeps=[],
            accepted=0,
            total=1,
            ids=[],
            error="TelegramAPIError",
            status=503,
            attempts=1,
        ),
        id="5xx-is-never-retried",
    ),
    pytest.param(
        [api_error(500, "Internal Server Error")] * 10,
        dict(
            state="delivery_unknown",
            calls=1,
            sleeps=[],
            accepted=0,
            total=1,
            ids=[],
            error="TelegramAPIError",
            status=500,
            attempts=1,
        ),
        id="5xx-exhausted-is-unknown",
    ),
    pytest.param(
        [httpx.ReadTimeout("timed out")],
        dict(
            state="delivery_unknown",
            calls=1,
            sleeps=[],
            accepted=0,
            total=1,
            ids=[],
            error="ReadTimeout",
            attempts=1,
        ),
        id="read-timeout-unknown-not-resent",
    ),
    pytest.param(
        [httpx.WriteTimeout("timed out")],
        dict(state="delivery_unknown", calls=1, sleeps=[], error="WriteTimeout"),
        id="write-timeout-unknown-not-resent",
    ),
    pytest.param(
        [httpx.ReadError("connection reset")],
        dict(state="delivery_unknown", calls=1, sleeps=[], error="ReadError"),
        id="read-error-unknown-not-resent",
    ),
    pytest.param(
        [httpx.RemoteProtocolError("server disconnected")],
        dict(state="delivery_unknown", calls=1, sleeps=[], error="RemoteProtocolError"),
        id="remote-protocol-error-unknown-not-resent",
    ),
    pytest.param(
        [httpx.LocalProtocolError("illegal protocol state")],
        dict(state="delivery_unknown", calls=1, sleeps=[], error="LocalProtocolError"),
        id="local-protocol-error-cannot-prove-not-sent",
    ),
    pytest.param(
        [ValueError("not a network problem")],
        dict(state="delivery_unknown", calls=1, sleeps=[], error="ValueError"),
        id="unexpected-exception-cannot-prove-not-sent",
    ),
    pytest.param(
        [httpx.ConnectError("refused")] * 10,
        dict(
            state="delivery_failed",
            calls=3,
            sleeps=[0.5, 1.0],
            accepted=0,
            total=1,
            ids=[],
            error="ConnectError",
            attempts=3,
        ),
        id="connect-error-failed",
    ),
    pytest.param(
        [httpx.ConnectTimeout("connect timed out")] * 10,
        dict(
            state="delivery_failed", calls=3, sleeps=[0.5, 1.0], error="ConnectTimeout"
        ),
        id="connect-timeout-failed",
    ),
    pytest.param(
        [httpx.ConnectError("temporary failure in name resolution")],
        dict(
            state="delivered",
            calls=2,
            sleeps=[0.5],
            accepted=1,
            total=1,
            ids=[FIRST_MESSAGE_ID],
            attempts=2,
        ),
        id="connect-error-then-success",
    ),
    pytest.param(
        [api_error(503, "x"), httpx.ConnectError("a"), httpx.ConnectError("b")],
        dict(
            state="delivery_unknown",
            calls=1,
            sleeps=[],
            error="TelegramAPIError",
            status=503,
            attempts=1,
        ),
        id="5xx-is-not-followed-by-connect-errors",
    ),
    pytest.param(
        [api_error(502, "Bad Gateway"), api_error(400, "Bad Request: chat not found")],
        dict(
            state="delivery_unknown",
            calls=1,
            sleeps=[],
            status=502,
            error="TelegramAPIError",
            attempts=1,
        ),
        id="5xx-is-not-followed-by-4xx",
    ),
    pytest.param(
        [
            api_error(500, "Internal Server Error"),
            api_error(429, "Too Many Requests", retry_after=30),
        ],
        dict(
            state="delivery_unknown",
            calls=1,
            sleeps=[],
            status=500,
            error="TelegramAPIError",
            attempts=1,
        ),
        id="5xx-is-never-followed-by-429",
    ),
    pytest.param(
        [FakeResponse(200, "<html>captive portal</html>")],
        dict(
            state="delivery_unknown",
            calls=1,
            sleeps=[],
            status=200,
            error="UnacknowledgedResponse",
        ),
        id="http-200-without-ok-true-is-not-an-acknowledgement",
    ),
    pytest.param(
        [FakeResponse(200, " ")],
        dict(
            state="delivery_unknown",
            calls=1,
            sleeps=[],
            status=200,
            error="UnacknowledgedResponse",
        ),
        id="http-200-with-blank-body-is-not-an-acknowledgement",
    ),
    pytest.param(
        [api_error(400, "Bad Request: chat not found")],
        dict(state="delivery_failed", calls=1, sleeps=[], status=400),
        id="400-failed",
    ),
    pytest.param(
        [api_error(401, "Unauthorized")],
        dict(state="delivery_failed", calls=1, sleeps=[], status=401),
        id="401-failed",
    ),
    pytest.param(
        [api_error(403, "Forbidden: bot was blocked by the user")],
        dict(state="delivery_failed", calls=1, sleeps=[], status=403),
        id="403-failed",
    ),
    pytest.param(
        [api_error(404, "Not Found")],
        dict(state="delivery_failed", calls=1, sleeps=[], status=404),
        id="404-failed",
    ),
    pytest.param(
        [FakeResponse(200, jsonlib.dumps({"ok": False, "description": "odd"}))],
        dict(state="delivery_failed", calls=1, sleeps=[], status=200),
        id="http-200-with-ok-false-is-not-delivery",
    ),
    pytest.param(
        [api_error(400, "Bad Request: can't parse entities: bad _ here")],
        dict(
            state="delivered",
            calls=2,
            sleeps=[],
            accepted=1,
            total=1,
            ids=[FIRST_MESSAGE_ID],
            attempts=2,
        ),
        id="markdown-parse-error-falls-back-to-plain-text",
    ),
    pytest.param(
        [api_error(400, "Bad Request: message to be replied not found")],
        dict(
            state="delivered",
            calls=2,
            sleeps=[],
            accepted=1,
            total=1,
            ids=[FIRST_MESSAGE_ID],
            attempts=2,
        ),
        id="deleted-original-message-still-answered",
    ),
]


class TestSingleMessageOutcomes:
    @pytest.mark.parametrize(("script", "expect"), SCENARIOS)
    def test_ledger_state_and_accounting(self, stack, http, sleeps, script, expect):
        http.script = list(script)

        sent = ledgered_send(stack)

        row = stack.store.get_delivery(cid(UPDATE_ID), "telegram")
        assert row["state"] == expect["state"]
        assert sent is (expect["state"] == "delivered")  # bool contract
        assert len(http.calls) == expect["calls"]
        assert sleeps == expect["sleeps"]
        assert row["attempts"] == len(http.calls)  # every HTTP request counted
        if "accepted" in expect:
            assert (row["accepted_chunks"], row["total_chunks"]) == (
                expect["accepted"],
                expect["total"],
            )
            assert row["message_ids"] == expect["ids"]
        if "error" in expect:
            assert row["error_class"] == expect["error"]
        if "status" in expect:
            assert row["http_status"] == expect["status"]
        if "retry_after" in expect:
            assert row["retry_after"] == expect["retry_after"]
        # ``delivered`` is claimed ONLY with API evidence; everything else
        # carries no message id for a chunk Telegram did not accept.
        if row["state"] == "delivered":
            assert row["message_ids"] and row["accepted_chunks"] == row["total_chunks"]
            assert row["error_class"] == ""
        assert (
            stack.store.get_delivery(cid(UPDATE_ID))["state"]
            in ss.DELIVERY_TERMINAL_STATES
        )

    def test_markdown_fallback_resends_the_same_text_without_parse_mode(
        self, stack, http, sleeps
    ):
        http.script = [api_error(400, "Bad Request: can't parse entities: x")]

        assert ledgered_send(stack, "snake_case *oops") is True

        assert "parse_mode" in http.payloads[0]
        assert "parse_mode" not in http.payloads[1]
        assert http.payloads[1]["text"] == http.payloads[0]["text"]
        assert stack.store.get_delivery(cid(UPDATE_ID))["message_ids"] == [
            FIRST_MESSAGE_ID
        ]

    def test_read_timeout_is_never_automatically_resent(self, stack, http, sleeps):
        http.script = [httpx.ReadTimeout("timed out")]

        assert ledgered_send(stack) is False

        assert len(http.calls) == 1  # one POST, no retry, no backoff
        assert sleeps == []
        assert count(stack.store, "channel_notification_deliveries") == 0  # no queue
        # Even a later recovery pass must not resend an unknown outcome.
        stack.bridge.recover_interrupted(
            stale_after_seconds=0, include_current_boot=True
        )
        assert len(http.calls) == 1
        assert state_of(stack, UPDATE_ID) == "delivery_unknown"

    def test_accepted_without_message_id_is_still_delivered_but_has_no_ids(
        self, stack, http
    ):
        """Legacy/minimal fakes answer 200 without ``result``: HTTP 2xx is the
        evidence, the ids are simply not recorded."""
        http.script = [FakeResponse(200, jsonlib.dumps({"ok": True}))]
        assert ledgered_send(stack) is True
        row = stack.store.get_delivery(cid(UPDATE_ID))
        assert row["state"] == "delivered" and row["message_ids"] == []
        assert row["accepted_chunks"] == row["total_chunks"] == 1


class TestMultiChunk:
    def test_text_really_is_two_chunks(self):
        assert len(split_telegram_text(LONG_TEXT)) == 2

    def test_all_chunks_accepted_records_every_message_id(self, stack, http):
        assert ledgered_send(stack, LONG_TEXT) is True
        row = stack.store.get_delivery(cid(UPDATE_ID))
        assert row["state"] == "delivered"
        assert (row["accepted_chunks"], row["total_chunks"]) == (2, 2)
        assert row["message_ids"] == [FIRST_MESSAGE_ID, FIRST_MESSAGE_ID + 1]
        assert "".join(http.texts) == LONG_TEXT

    @pytest.mark.parametrize(
        ("script", "error", "calls"),
        [
            ([accepted(5001), api_error(500, "boom")], "TelegramAPIError", 2),
            ([accepted(5001), api_error(400, "Bad Request")], "TelegramAPIError", 2),
            ([accepted(5001), httpx.ReadTimeout("t")], "ReadTimeout", 2),
            ([accepted(5001)] + [httpx.ConnectError("x")] * 3, "ConnectError", 4),
        ],
        ids=["5xx", "400", "read-timeout", "connect-error"],
    )
    def test_partial_delivery_is_unknown_with_the_accepted_chunk_count(
        self, stack, http, sleeps, script, error, calls
    ):
        http.script = list(script)

        assert ledgered_send(stack, LONG_TEXT) is False

        row = stack.store.get_delivery(cid(UPDATE_ID))
        assert row["state"] == "delivery_unknown"  # even if chunk 2 definitely failed
        assert row["reason"] == "partial_delivery"
        assert (row["accepted_chunks"], row["total_chunks"]) == (1, 2)
        assert row["message_ids"] == [5001]  # only what Telegram acknowledged
        assert row["error_class"] == error
        assert len(http.calls) == calls
        # The accepted first chunk is not re-posted: nothing sent twice.
        assert http.texts.count(http.texts[0]) == 1

    def test_first_chunk_failure_is_a_plain_failure_not_partial(self, stack, http):
        http.script = [api_error(400, "Bad Request")]
        assert ledgered_send(stack, LONG_TEXT) is False
        row = stack.store.get_delivery(cid(UPDATE_ID))
        assert row["state"] == "delivery_failed"
        assert (row["accepted_chunks"], row["total_chunks"]) == (0, 2)
        assert row["message_ids"] == []


# ---------------------------------------------------------------------------
# The ledger is written around the API call, in order
# ---------------------------------------------------------------------------


class TestLedgerOrdering:
    def test_send_attempted_is_persisted_before_the_api_call(self, stack, http):
        seen: List[Any] = []

        def observe(payload: Dict[str, Any]):
            seen.append(state_of(stack, UPDATE_ID))
            return accepted(4242)

        http.script = [observe]

        assert ledgered_send(stack) is True

        assert seen == ["send_attempted"]  # recorded immediately before the POST
        assert state_of(stack, UPDATE_ID) == "delivered"

    def test_attempt_hook_fires_once_with_the_chunk_count(self, stack, http):
        calls: List[int] = []
        ch = stack.channel
        outcome = ch.send_detailed(CHAT, LONG_TEXT, on_attempt=calls.append)
        assert calls == [2] and outcome.state == "delivered"

    @pytest.mark.parametrize("kind", ["no-token", "not-allowed", "empty", "no-chat"])
    def test_attempt_hook_never_fires_when_nothing_can_be_sent(
        self, tmp_path, http, monkeypatch, kind
    ):
        monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
        channel = TelegramChannel(
            bot_token="" if kind == "no-token" else TOKEN,
            allowed_chat_ids=CHAT,
            allowed_user_ids=CHAT,
        )
        calls: List[int] = []
        target = (
            STRANGER if kind == "not-allowed" else ("" if kind == "no-chat" else CHAT)
        )
        text = "   " if kind == "empty" else "hi"

        outcome = channel.send_detailed(target, text, on_attempt=calls.append)

        assert calls == [] and http.calls == []
        assert outcome.state == "delivery_failed" and outcome.accepted is False
        assert outcome.attempts == 0
        assert (
            outcome.error_class
            == {
                "no-token": "NoToken",
                "not-allowed": "RecipientNotAllowed",
                "empty": "EmptyContent",
                "no-chat": "NoChatId",
            }[kind]
        )

    def test_a_failing_attempt_hook_never_blocks_the_send(self, http, caplog):
        caplog.set_level(logging.DEBUG)
        channel = TelegramChannel(
            bot_token=TOKEN, allowed_chat_ids=CHAT, allowed_user_ids=CHAT
        )

        def broken(_total: int) -> None:
            raise RuntimeError(f"hook exploded {TOKEN_URL}")

        outcome = channel.send_detailed(CHAT, "hi", on_attempt=broken)

        assert outcome.state == "delivered" and len(http.calls) == 1
        assert TOKEN not in everything_logged(caplog)
        assert any("attempt_hook_failed" in r.getMessage() for r in caplog.records)

    def test_adapter_refusal_is_recorded_as_not_delivered(self, tmp_path, http):
        s = build_stack(tmp_path / "other.db")
        # The bridge would allow the chat but the adapter's own allowlist does not.
        s.channel._allowed_chat_ids = "111"
        s.channel._allowed_user_ids = "111"
        assert ledgered_send(s) is False
        row = s.store.get_delivery(cid(UPDATE_ID))
        assert row["state"] == "delivery_failed"
        assert row["error_class"] == "RecipientNotAllowed" and row["attempts"] == 0
        assert http.calls == []
        s.bridge.close()

    def test_bridge_refusal_is_recorded_as_not_delivered(self, stack, http):
        # Authorisation changed between accepting the update and answering it.
        stack.bridge._allowed_chat_ids = {"telegram": "111"}
        stack.bridge._allowed_user_ids = {"telegram": "111"}
        stack.bridge._authorized_telegram_recipients.clear()

        assert ledgered_send(stack) is False

        row = stack.store.get_delivery(cid(UPDATE_ID))
        assert row["state"] == "delivery_failed"
        assert row["error_class"] == "SendRefused" and row["attempts"] == 0
        assert http.calls == []

    def test_accepted_message_stays_delivered_if_event_publishing_fails(
        self, stack, http, monkeypatch
    ):
        def boom(*_a: Any, **_k: Any):
            raise RuntimeError("event bus exploded")

        monkeypatch.setattr(stack.channel, "_publish_sent", boom)

        assert ledgered_send(stack) is True  # Telegram took it: never a false failure
        assert state_of(stack, UPDATE_ID) == "delivered"

    def test_only_the_replys_own_send_can_move_the_row(self, stack, http):
        """A caller that merely reuses a correlation id (webhook payload) is not
        the reply: wrong chat or requester leaves the row untouched."""
        stack.store.begin_delivery(
            "telegram",
            cid(UPDATE_ID),
            update_id=str(UPDATE_ID),
            chat_id=CHAT,
            requester_id=REQUESTER,
            owner_id=REQUESTER,
            session_key=SESSION_KEY,
        )
        stack.store.advance_delivery("telegram", cid(UPDATE_ID), "processing")
        stack.store.advance_delivery("telegram", cid(UPDATE_ID), "reply_generated")

        stack.bridge._allowed_chat_ids = {"telegram": f"{CHAT},777"}
        stack.channel._allowed_chat_ids = f"{CHAT},777"
        other = stack.bridge.send_to(
            "telegram",
            "777",
            "unrelated",
            requester_id=REQUESTER,
            chat_id="777",
            correlation_id=cid(UPDATE_ID),
            owner_id=REQUESTER,
        )
        assert other is True
        assert state_of(stack, UPDATE_ID) == "reply_generated"  # not the reply's send

        stack.bridge.send_to(
            "telegram",
            CHAT,
            "wrong requester",
            requester_id="telegram:user:5",
            chat_id=CHAT,
            correlation_id=cid(UPDATE_ID),
            owner_id="telegram:user:5",
        )
        assert state_of(stack, UPDATE_ID) == "reply_generated"

    def test_adapter_without_a_typed_outcome_is_never_promoted_to_delivered(
        self, tmp_path
    ):
        class BoolOnlyChannel(BaseChannel):
            channel_id = "telegram"

            def __init__(self, result: bool) -> None:
                self.result = result

            def connect(self) -> None: ...

            def disconnect(self) -> None: ...

            def send(self, channel, content, *, conversation_id="", metadata=None):
                return self.result

            def status(self):
                return ChannelStatus.CONNECTED

            def list_channels(self):
                return ["telegram"]

            def on_message(self, handler) -> None: ...

        for result, expected in (
            (True, "delivery_unknown"),
            (False, "delivery_failed"),
        ):
            s = build_stack(tmp_path / f"bool-{result}.db")
            bridge = ChannelBridge(
                channels={"telegram": BoolOnlyChannel(result)},
                session_store=s.store,
                bus=EventBus(),
                system=s.system,
                allowed_chat_ids={"telegram": CHAT},
                allowed_user_ids={"telegram": CHAT},
            )
            s.bridge = bridge
            assert ledgered_send(s) is result  # the bool contract is untouched
            row = s.store.get_delivery(cid(UPDATE_ID))
            assert row["state"] == expected  # a bare True is not API evidence
            assert row["reason"] == "adapter_without_outcome"
            assert row["message_ids"] == []
            bridge.close()


# ---------------------------------------------------------------------------
# Public API: send() keeps its bool contract; send_detailed() adds accounting
# ---------------------------------------------------------------------------


class TestPublicApi:
    def make(self) -> TelegramChannel:
        return TelegramChannel(
            bot_token=TOKEN, allowed_chat_ids=CHAT, allowed_user_ids=CHAT
        )

    def test_send_returns_a_plain_bool_matching_the_outcome(self, http, sleeps):
        ch = self.make()
        assert ch.send(CHAT, "hi") is True
        http.script = [api_error(400, "bad")]
        assert ch.send(CHAT, "hi") is False

    def test_outcome_fields_for_a_delivered_message(self, http):
        outcome = self.make().send_detailed(CHAT, "hi", conversation_id="55")
        # Compared by value, not class identity: the tool resolver can reload
        # the channel modules in place during a full test run.
        assert type(outcome).__name__ == "SendOutcome"
        assert dataclasses.asdict(outcome) == {
            "state": "delivered",
            "accepted": True,
            "message_ids": (FIRST_MESSAGE_ID,),
            "accepted_chunks": 1,
            "total_chunks": 1,
            "attempts": 1,
            "error_class": "",
            "http_status": 0,
            "retry_after": None,
            "partial": False,
            "correlation_id": outcome.correlation_id,
        }
        assert outcome.correlation_id.startswith("tg-out-")

    def test_outcome_carries_the_callers_correlation_id(self, http):
        outcome = self.make().send_detailed(
            CHAT, "hi", metadata={"correlation_id": "tg-1234"}
        )
        assert outcome.correlation_id == "tg-1234"

    def test_outcome_is_immutable(self, http):
        outcome = self.make().send_detailed(CHAT, "hi")
        with pytest.raises(Exception):
            outcome.state = "delivery_failed"  # type: ignore[misc]

    def test_last_send_status_still_works(self, http, sleeps):
        ch = self.make()
        http.script = [accepted(1), api_error(500, "b")]
        ch.send(CHAT, LONG_TEXT)
        status = ch.get_last_send_status()
        assert status["partial"] is True and status["delivered_chunks"] == 1

    def test_concurrent_outcomes_are_attributed_per_call_not_per_adapter(self, http):
        """The ledger input is the returned outcome, never the shared slot."""
        ch = self.make()
        first = ch.send_detailed(CHAT, "first")
        http.script = [api_error(400, "bad")]
        second = ch.send_detailed(CHAT, "second")
        assert first.state == "delivered" and second.state == "delivery_failed"
        assert ch.get_last_send_status()["success"] is False  # slot = last writer
        assert first.message_ids == (FIRST_MESSAGE_ID,)  # unaffected by the slot

    def test_semantics_are_documented_in_code(self):
        outcome_doc = SendOutcome.__doc__ or ""
        for needle in (
            "delivered",
            "delivery_failed",
            "delivery_unknown",
            "exactly-once",
        ):
            assert needle in outcome_doc
        assert "resend" in outcome_doc.lower()
        send_doc = TelegramChannel.send_detailed.__doc__ or ""
        for needle in ("429", "5xx", "Connect-phase", "NOT retried", "partial"):
            assert needle in send_doc
        source = Path(ss.__file__).read_text(encoding="utf-8")
        assert "NEVER resent automatically" in source
        assert "at-least-once for definitely-not-accepted" in source


# ---------------------------------------------------------------------------
# Inbound edge cases: who gets a ledger row, and only one per update
# ---------------------------------------------------------------------------


class TestInboundLedger:
    def test_authorised_update_walks_the_full_state_chain(self, stack, http):
        seen: List[str | None] = []
        http.script = [
            lambda payload: (seen.append(state_of(stack, UPDATE_ID)), accepted(77))[1]
        ]

        deliver(stack, update(UPDATE_ID))

        row = stack.store.get_delivery(cid(UPDATE_ID), "telegram")
        assert seen == ["send_attempted"]
        assert row["state"] == "delivered" and row["message_ids"] == [77]
        assert row["update_id"] == str(UPDATE_ID)
        assert row["chat_ref"] == f"*{CHAT[-4:]}"
        assert stack.system.ask.call_count == 1 and len(http.calls) == 1
        assert http.texts == [REPLY]

    def test_unauthorized_update_leaves_no_ledger_row(self, stack, http):
        deliver(stack, update(UPDATE_ID, chat_id=STRANGER, sender_id=STRANGER))
        deliver(
            stack,
            update(
                UPDATE_ID + 1,
                text=None,
                chat_id=STRANGER,
                sender_id=STRANGER,
                voice=object(),
            ),
        )
        # An authorised chat but a stranger as sender is equally silent.
        deliver(stack, update(UPDATE_ID + 2, sender_id=STRANGER))

        assert count(stack.store, "channel_delivery_ledger") == 0
        assert count(stack.store, "channel_update_receipts") == 0
        assert http.calls == [] and stack.system.ask.call_count == 0

    def test_bridge_alone_also_leaves_no_row_for_a_stranger(self, stack, http):
        """Defence in depth: even if the adapter filter were bypassed."""
        stack.bridge._on_channel_message(
            ChannelMessage(
                channel="telegram",
                sender=STRANGER,
                content="hello",
                message_id="1",
                conversation_id=STRANGER,
                metadata={
                    "chat_type": "private",
                    "update_id": "555",
                    "correlation_id": "tg-555",
                },
            )
        )
        assert count(stack.store, "channel_delivery_ledger") == 0
        assert http.calls == []

    def test_duplicate_update_gives_one_reply_one_generation_one_row(self, stack, http):
        message = ChannelMessage(
            channel="telegram",
            sender=CHAT,
            content="מה מצב הבית?",
            message_id="55",
            conversation_id=CHAT,
            metadata={
                "chat_type": "private",
                "update_id": str(UPDATE_ID),
                "correlation_id": cid(UPDATE_ID),
            },
        )

        stack.bridge._on_channel_message(message)
        stack.bridge._on_channel_message(message)  # Telegram re-delivers it
        deliver(stack, update(UPDATE_ID))  # ... and again through the adapter

        assert stack.system.ask.call_count == 1  # no second generation
        assert len(http.calls) == 1  # no second reply
        assert count(stack.store, "channel_delivery_ledger") == 1
        assert state_of(stack, UPDATE_ID) == "delivered"

    def test_handler_failure_is_recorded_with_the_class_name_only(
        self, stack, http, monkeypatch, caplog
    ):
        caplog.set_level(logging.DEBUG)

        def boom(*_a: Any, **_k: Any):
            raise RuntimeError(f"handler failed at {TOKEN_URL}")

        monkeypatch.setattr(stack.bridge, "handle_incoming", boom)

        deliver(stack, update(UPDATE_ID))

        row = stack.store.get_delivery(cid(UPDATE_ID))
        assert row["state"] == "delivery_failed"
        assert row["error_class"] == "RuntimeError" and row["reason"] == "handler_error"
        assert http.calls == []
        assert TOKEN not in everything_logged(caplog)
        assert TOKEN not in dump_ledger(stack.store)

    def test_update_that_produces_no_reply_is_ignored_not_interrupted(
        self, stack, http, monkeypatch
    ):
        monkeypatch.setattr(stack.bridge, "handle_incoming", lambda *a, **k: "")

        deliver(stack, update(UPDATE_ID))

        assert state_of(stack, UPDATE_ID) == "ignored"
        assert http.calls == []
        # A restart must not later tell the user "I restarted before answering".
        assert (
            stack.bridge.recover_interrupted(
                stale_after_seconds=0, include_current_boot=True
            )["interrupted"]
            == 0
        )

    def test_ledger_outage_never_loses_the_reply(self, stack, http, monkeypatch):
        def broken(*_a: Any, **_k: Any):
            raise RuntimeError("ledger disk error")

        monkeypatch.setattr(stack.store, "begin_delivery", broken)
        monkeypatch.setattr(stack.store, "advance_delivery", broken)

        deliver(stack, update(UPDATE_ID))

        assert len(http.calls) == 1 and http.texts == [REPLY]  # user still answered

    def test_crash_exception_is_not_swallowed_by_ledger_code(self, stack, http):
        stack.system.ask.side_effect = SimulatedCrash()
        with pytest.raises(SimulatedCrash):
            deliver(stack, update(UPDATE_ID))
        assert state_of(stack, UPDATE_ID) == "processing"  # exactly what a kill leaves


# ---------------------------------------------------------------------------
# Secrets: the token never reaches a log record, a ledger row or the db file
# ---------------------------------------------------------------------------

HYGIENE = [
    pytest.param([api_error(500, f"upstream failure at {TOKEN_URL}")] * 10, id="5xx"),
    pytest.param([api_error(429, f"flood {TOKEN_URL}", retry_after=300)], id="429"),
    pytest.param([api_error(400, f"bad request {TOKEN_URL}")], id="400"),
    pytest.param([api_error(403, f"Forbidden {TOKEN}")], id="403-bare-token"),
    pytest.param([httpx.ReadTimeout(f"timed out {TOKEN_URL}")], id="read-timeout"),
    pytest.param(
        [httpx.ConnectError(f"cannot connect {TOKEN_URL}")] * 10, id="connect"
    ),
    pytest.param([ValueError(f"boom {TOKEN}")], id="value-error"),
    pytest.param([OSError(f"socket {TOKEN_URL} closed")], id="os-error"),
    pytest.param(
        [accepted(1)] + [api_error(500, f"half {TOKEN_URL}")] * 3, id="partial-5xx"
    ),
]


class TestNoTokenAnywhere:
    @pytest.mark.parametrize("script", HYGIENE)
    def test_failure_paths_leak_nothing(self, stack, http, sleeps, caplog, script):
        caplog.set_level(logging.DEBUG)
        http.script = list(script)
        # Two chunks so the "partial" script exercises that path as well.
        text = (
            LONG_TEXT
            if any(getattr(s, "status_code", 0) == 200 for s in script)
            else "hi"
        )

        ledgered_send(stack, text)
        deliver(stack, update(UPDATE_ID + 1))  # and the full inbound path

        logged = everything_logged(caplog)
        rows = repr(stack.store.list_deliveries(limit=50))
        for haystack in (logged, dump_ledger(stack.store), rows):
            assert TOKEN not in haystack
            assert TOKEN_SECRET_HALF not in haystack
            assert f"bot{TOKEN}" not in haystack
        stack.bridge.close()
        raw = db_file_text(stack.db)
        assert TOKEN not in raw and TOKEN_SECRET_HALF not in raw

    def test_no_message_bodies_in_the_ledger(self, stack, http):
        secret_question = "הסיסמה-שלי-היא-Zq9Xv7"
        stack.system.ask.return_value = {"content": "התשובה-הסודית-Kp3Lm2"}

        deliver(stack, update(UPDATE_ID, secret_question))

        assert state_of(stack, UPDATE_ID) == "delivered"
        dump = dump_ledger(stack.store)
        for body in (secret_question, "התשובה-הסודית-Kp3Lm2"):
            assert body not in dump
        public = repr(stack.store.list_deliveries())
        for private in (CHAT, REQUESTER, SESSION_KEY):
            assert private not in public
