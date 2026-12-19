"""HTTP 409 Conflict (a second poller on the same bot token), at mock level only.

NEVER starts a real poller: python-telegram-bot's ``Updater`` is driven by a
fake bot whose ``get_updates`` is scripted (``Conflict`` / ``NetworkError`` /
updates), ``asyncio.sleep`` inside PTB's network loop is recorded instead of
slept, and ``httpx`` is replaced by the scripted fake.

Contract under test:

* a ``Conflict`` is detected and surfaced (``diagnostics()`` counters,
  a WARNING ``poll_conflict`` line, one ERROR line per persistent streak);
* the token never reaches a log record, even if the error text carries it;
* recovery is bounded: PTB retries with exponential backoff capped at
  ``_POLL_BACKOFF_CAP_SECONDS`` (30 s) -- at most two ``getUpdates`` per minute
  while the conflict lasts, never a tight loop; the adapter adds no restart
  loop of its own;
* the same update arriving twice around the conflict yields ONE reply, ONE
  generation and ONE ledger row.

Not verifiable offline: the real 409 Telegram returns while two pollers run.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from types import SimpleNamespace
from typing import Any, List

import httpx
import pytest

pytest.importorskip("fastapi", reason="openjarvis[server] not installed")
pytest.importorskip("telegram")

from telegram.error import Conflict, NetworkError

from openjarvis.channels import telegram as tg_mod
from openjarvis.channels._stubs import ChannelStatus
from openjarvis.channels.telegram import TelegramChannel
from tests.channels.telegram_delivery_helpers import (
    CHAT,
    REPLY,
    TOKEN,
    TOKEN_SECRET_HALF,
    TOKEN_URL,
    FakeHttp,
    build_stack,
    cid,
    count,
    everything_logged,
    install_network_guards,
    update,
)

CONFLICT_TEXT = "Conflict: terminated by other getUpdates request; make sure that "
CONFLICT_TEXT += "only one bot instance is running"


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    install_network_guards(monkeypatch)


@pytest.fixture
def http(monkeypatch) -> FakeHttp:
    fake = FakeHttp()
    monkeypatch.setattr(httpx, "post", fake.post)
    return fake


@pytest.fixture
def channel() -> TelegramChannel:
    return TelegramChannel(
        bot_token=TOKEN, allowed_chat_ids=CHAT, allowed_user_ids=CHAT
    )


def stages(caplog, stage: str) -> List[Any]:
    """Log records whose ``telegram_event`` stage is exactly ``stage``."""
    token = f"stage={stage} "
    return [r for r in caplog.records if token in r.getMessage() + " "]


# ---------------------------------------------------------------------------
# The error callback: detect + surface
# ---------------------------------------------------------------------------


class TestConflictIsSurfaced:
    def test_initial_diagnostics_are_clean(self, channel):
        diag = channel.diagnostics()
        assert diag["conflict_count"] == 0 and diag["poll_errors"] == 0
        assert diag["consecutive_conflicts"] == 0
        assert diag["last_poll_error_class"] == ""
        assert diag["last_conflict_at"] is None
        assert diag["poll_backoff_cap_seconds"] == 30.0

    def test_conflicts_are_counted_and_the_class_is_exposed(self, channel, caplog):
        caplog.set_level(logging.DEBUG)

        for _ in range(3):
            channel._on_polling_error(Conflict(CONFLICT_TEXT))

        diag = channel.diagnostics()
        assert diag["conflict_count"] == 3 and diag["poll_errors"] == 3
        assert diag["consecutive_conflicts"] == 3
        assert diag["last_poll_error_class"] == "Conflict"
        assert diag["last_conflict_at"] is not None
        lines = stages(caplog, "poll_conflict")
        assert len(lines) == 3 and all(r.levelno == logging.WARNING for r in lines)
        assert "conflicts=3" in lines[-1].getMessage()
        assert "error_class=Conflict" in lines[-1].getMessage()
        assert "backoff_cap_s=30" in lines[-1].getMessage()

    def test_a_persistent_streak_is_escalated_once(self, channel, caplog):
        caplog.set_level(logging.DEBUG)

        for _ in range(tg_mod._CONFLICT_ESCALATION_STREAK + 4):
            channel._on_polling_error(Conflict(CONFLICT_TEXT))

        errors = stages(caplog, "poll_conflict_persistent")
        assert len(errors) == 1  # one ERROR per streak, not one per retry
        assert errors[0].levelno == logging.ERROR
        assert f"streak={tg_mod._CONFLICT_ESCALATION_STREAK}" in errors[0].getMessage()

    def test_other_polling_errors_are_counted_but_are_not_conflicts(
        self, channel, caplog
    ):
        caplog.set_level(logging.DEBUG)

        channel._on_polling_error(NetworkError("connection reset by peer"))

        diag = channel.diagnostics()
        assert diag["poll_errors"] == 1 and diag["conflict_count"] == 0
        assert diag["last_poll_error_class"] == "NetworkError"
        assert stages(caplog, "poll_conflict") == []
        (line,) = stages(caplog, "poll_error")
        assert line.levelno == logging.WARNING
        assert "error_class=NetworkError" in line.getMessage()

    def test_the_streak_resets_when_updates_flow_again(self, channel, http):
        for _ in range(4):
            channel._on_polling_error(Conflict(CONFLICT_TEXT))
        assert channel.diagnostics()["consecutive_conflicts"] == 4

        asyncio.run(channel._process_update(update(1)))  # polling works again

        diag = channel.diagnostics()
        assert diag["consecutive_conflicts"] == 0
        assert diag["conflict_count"] == 4  # the history is kept

    def test_a_conflict_streak_can_be_escalated_again_after_recovery(
        self, channel, http, caplog
    ):
        caplog.set_level(logging.DEBUG)
        n = tg_mod._CONFLICT_ESCALATION_STREAK
        for _ in range(n):
            channel._on_polling_error(Conflict(CONFLICT_TEXT))
        asyncio.run(channel._process_update(update(1)))
        for _ in range(n):
            channel._on_polling_error(Conflict(CONFLICT_TEXT))
        assert len(stages(caplog, "poll_conflict_persistent")) == 2

    def test_the_callback_never_raises_into_the_poll_loop(self, channel, caplog):
        """PTB aborts the whole polling loop if its error callback raises."""
        caplog.set_level(logging.DEBUG)

        class Hostile(Exception):
            def __str__(self) -> str:
                raise RuntimeError("cannot render")

        channel._on_polling_error(Hostile())
        channel._on_polling_error(None)  # type: ignore[arg-type]

        assert channel.diagnostics()["poll_errors"] >= 1

    def test_no_restart_logic_is_triggered_by_a_conflict(self, channel):
        before_threads = threading.active_count()
        status = channel.status()

        for _ in range(50):
            channel._on_polling_error(Conflict(CONFLICT_TEXT))

        assert threading.active_count() == before_threads  # nothing spawned
        assert channel.status() == status == ChannelStatus.DISCONNECTED
        assert channel._listener_thread is None  # nobody re-connect()ed

    def test_diagnostics_are_secret_free(self, channel):
        channel._on_polling_error(Conflict(f"{CONFLICT_TEXT} {TOKEN_URL}"))
        rendered = repr(channel.diagnostics())
        assert TOKEN not in rendered and TOKEN_SECRET_HALF not in rendered


class TestTokenNeverLogged:
    @pytest.mark.parametrize(
        "error",
        [
            Conflict(f"{CONFLICT_TEXT} at {TOKEN_URL}"),
            Conflict(f"bare token {TOKEN} in message"),
            NetworkError(f"httpx.ConnectError: cannot reach {TOKEN_URL}"),
            NetworkError(f"The token `{TOKEN}` was rejected by the server."),
        ],
        ids=["conflict-url", "conflict-bare", "network-url", "network-bare"],
    )
    def test_error_text_carrying_the_token_is_redacted(self, channel, caplog, error):
        caplog.set_level(logging.DEBUG)

        channel._on_polling_error(error)
        channel._on_polling_error(error)

        logged = everything_logged(caplog)
        assert TOKEN not in logged
        assert TOKEN_SECRET_HALF not in logged
        assert f"bot{TOKEN}" not in logged
        assert TOKEN not in repr(channel.diagnostics())

    def test_unregistered_token_shaped_text_is_redacted_too(self, caplog):
        caplog.set_level(logging.DEBUG)
        other = TelegramChannel(
            bot_token="111111111:AAOtherBotToken_9876543210zyxwvutsr",
            allowed_chat_ids=CHAT,
        )
        leaked = "123456789:AAH_unregistered-looking-token-value-0001"

        other._on_polling_error(NetworkError(f"https://api.telegram.org/bot{leaked}/x"))

        assert leaked not in everything_logged(caplog)


# ---------------------------------------------------------------------------
# End to end through PTB's REAL Updater (fake bot): bounded backoff, one reply
# ---------------------------------------------------------------------------


class FakeBot:
    """Just enough of ``telegram.Bot`` for ``Updater`` to poll against."""

    def __init__(self, script: List[Any], idle_sleep) -> None:
        self.script = list(script)
        self.offsets: List[Any] = []
        self.delete_webhook_calls: List[Any] = []
        self._idle_sleep = idle_sleep

    async def initialize(self) -> None:
        pass

    async def shutdown(self) -> None:
        pass

    async def delete_webhook(self, drop_pending_updates=None) -> None:
        self.delete_webhook_calls.append(drop_pending_updates)

    async def get_updates(self, offset=None, **_kw):
        self.offsets.append(offset)
        if self.script:
            step = self.script.pop(0)
            if isinstance(step, BaseException):
                raise step
            return step
        await self._idle_sleep(0.001)  # long-poll stand-in: yield, never spin
        return ()


class AsyncioProxy:
    """``asyncio`` as seen by PTB's network loop, with a recording ``sleep``."""

    def __init__(self, real, sleep) -> None:
        self._real = real
        self.sleep = sleep

    def __getattr__(self, name: str):
        return getattr(self._real, name)


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
class TestThroughTheRealUpdater:
    def drive(self, stack, monkeypatch, script, *, handled: int):
        """Run the adapter's own polling lifecycle against a scripted bot.

        Returns (bot, recorded_backoffs).  ``handled`` updates are taken off
        PTB's queue and fed to ``TelegramChannel._process_update`` exactly like
        the registered PTB handler would.
        """
        ext = pytest.importorskip("telegram.ext")
        networkloop = pytest.importorskip("telegram.ext._utils.networkloop")
        real_sleep = asyncio.sleep
        backoffs: List[float] = []

        async def recorded_sleep(seconds: float) -> None:
            backoffs.append(seconds)
            await real_sleep(0)

        # Scoped to PTB's network loop module only (not the global asyncio).
        monkeypatch.setattr(
            networkloop, "asyncio", AsyncioProxy(asyncio, recorded_sleep)
        )
        bot = FakeBot(script, real_sleep)

        async def scenario():
            queue: asyncio.Queue = asyncio.Queue()
            updater = ext.Updater(bot, queue)
            stop = asyncio.Event()
            processed: List[int] = []

            async def initialize():
                await updater.initialize()

            async def start():
                return None

            async def shutdown():
                await updater.shutdown()

            app = SimpleNamespace(
                updater=updater,
                bot=bot,
                running=False,
                initialize=initialize,
                start=start,
                shutdown=shutdown,
            )

            async def consume():
                while True:
                    upd = await queue.get()
                    await stack.channel._process_update(upd)
                    processed.append(upd.update_id)
                    if len(processed) >= handled:
                        stop.set()

            consumer = asyncio.create_task(consume())
            try:
                await asyncio.wait_for(
                    stack.channel._run_polling_lifecycle(app, stop), timeout=30
                )
            finally:
                consumer.cancel()
                await asyncio.gather(consumer, return_exceptions=True)
            return processed

        processed = asyncio.run(scenario())
        return bot, backoffs, processed

    def test_conflicts_are_surfaced_bounded_and_the_duplicate_gets_one_reply(
        self, tmp_path, http, monkeypatch, caplog
    ):
        caplog.set_level(logging.DEBUG)  # root: PTB's own loggers included
        stack = build_stack(tmp_path / "sessions.db")
        upd = update(7001)
        first_streak, second_streak = 3, 12
        script = (
            [Conflict(f"{CONFLICT_TEXT} {TOKEN_URL}")] * first_streak
            + [[upd]]  # delivered once ...
            + [Conflict(CONFLICT_TEXT)] * second_streak
            + [[upd]]  # ... and again after the conflict (same update id)
        )

        bot, backoffs, processed = self.drive(stack, monkeypatch, script, handled=2)

        # -- detected and surfaced ------------------------------------------------
        diag = stack.channel.diagnostics()
        assert diag["conflict_count"] == first_streak + second_streak
        assert diag["last_poll_error_class"] == "Conflict"
        assert diag["last_conflict_at"] is not None
        assert diag["consecutive_conflicts"] == 0  # updates flowed again
        assert len(stages(caplog, "poll_conflict")) == first_streak + second_streak
        assert len(stages(caplog, "poll_conflict_persistent")) == 1  # the 12-streak
        # -- never the token ------------------------------------------------------
        logged = everything_logged(caplog)
        assert TOKEN not in logged and TOKEN_SECRET_HALF not in logged
        # -- bounded recovery: capped exponential backoff, never a tight loop ----
        assert len(backoffs) == first_streak + second_streak  # one wait per error
        assert backoffs[:3] == [1, 1.5, 2.25]  # first streak starts at 1 s
        long_streak = backoffs[first_streak:]
        assert long_streak[0] == 1  # reset after the successful poll
        assert long_streak == sorted(long_streak)  # monotonic growth ...
        assert max(backoffs) == tg_mod._POLL_BACKOFF_CAP_SECONDS == 30  # ... capped
        assert long_streak[-3:] == [30, 30, 30]  # sustained conflict stays at the cap
        assert all(1 <= wait <= 30 for wait in backoffs)
        # polling never dropped what Telegram had pending, and never gave up
        assert bot.delete_webhook_calls == [False]
        # -- one update, delivered twice: ONE reply, ONE generation, ONE row ------
        assert processed == [7001, 7001]
        assert stack.system.ask.call_count == 1
        assert len(http.calls) == 1 and http.texts == [REPLY]
        assert count(stack.store, "channel_delivery_ledger") == 1
        row = stack.store.get_delivery(cid(7001))
        assert row["state"] == "delivered", (
            f"{row['reason']}/{row['error_class']}/attempts={row['attempts']}"
        )
        row = stack.store.get_delivery(cid(7001))
        assert row["message_ids"] == [9001]
        stack.bridge.close()

    def test_duplicate_before_the_conflict_is_equally_harmless(
        self, tmp_path, http, monkeypatch
    ):
        stack = build_stack(tmp_path / "sessions.db")
        upd = update(7002)
        script = [[upd, upd]] + [Conflict(CONFLICT_TEXT)] * 2 + [[upd]]

        _bot, _backoffs, processed = self.drive(stack, monkeypatch, script, handled=3)

        assert processed == [7002, 7002, 7002]
        assert stack.system.ask.call_count == 1 and len(http.calls) == 1
        assert count(stack.store, "channel_delivery_ledger") == 1
        stack.bridge.close()

    def test_network_errors_are_surfaced_without_flagging_a_conflict(
        self, tmp_path, http, monkeypatch, caplog
    ):
        caplog.set_level(logging.DEBUG)
        stack = build_stack(tmp_path / "sessions.db")
        script = [NetworkError(f"boom {TOKEN_URL}")] * 2 + [[update(7003)]]

        _bot, backoffs, _processed = self.drive(stack, monkeypatch, script, handled=1)

        diag = stack.channel.diagnostics()
        assert diag["poll_errors"] == 2 and diag["conflict_count"] == 0
        assert diag["last_poll_error_class"] == "NetworkError"
        assert backoffs[:2] == [1, 1.5]
        assert TOKEN not in everything_logged(caplog)
        stack.bridge.close()

    def test_the_conflict_cap_is_what_python_telegram_bot_enforces(self):
        """Pin the library behaviour the adapter documents (``min(30, 1.5*x)``)."""
        import inspect

        networkloop = pytest.importorskip("telegram.ext._utils.networkloop")
        source = inspect.getsource(networkloop.network_retry_loop)
        assert "min(30, 1.5 * cur_interval)" in source
        assert tg_mod._POLL_BACKOFF_CAP_SECONDS == 30.0
        # PTB calls our callback with the TelegramError and keeps polling.
        assert "on_err_cb(telegram_exc)" in source
