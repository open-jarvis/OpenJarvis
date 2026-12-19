"""Telegram restart recovery / idempotency through the real bridge + sqlite.

Wires the real ``TelegramChannel`` -> ``ChannelBridge`` -> ``SessionStore``
(a sqlite file under ``tmp_path``) with only the LLM (``system.ask``) and
``httpx.post`` faked.  A "restart" closes everything and rebuilds it against
the same database file, exactly like a process restart: in-memory dedupe state
is gone, the durable receipt table is not.

Mock-tested only.  Not verifiable offline: what Telegram actually re-delivers
after a real crash (it only re-sends updates it has not seen acknowledged).

Design note on offsets: python-telegram-bot sends ``offset = last_update_id+1``
(in memory) and Telegram itself remembers what was acknowledged, so the adapter
does not persist a high-water mark.  That is deliberate: Telegram may restart
update ids at a random value after a quiet week, so "ignore ids <= stored max"
would silently drop real messages.  Duplicate suppression is therefore a
bounded *set* of receipts (``channel_update_receipts``, 7 day retention).
"""

from __future__ import annotations

import asyncio
import json as jsonlib
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import MagicMock

import httpx
import pytest

pytest.importorskip("fastapi", reason="openjarvis[server] not installed")

from openjarvis.channels._stubs import ChannelMessage
from openjarvis.channels.telegram import TelegramChannel
from openjarvis.core.events import EventBus
from openjarvis.server.channel_bridge import ChannelBridge
from openjarvis.server.session_store import SessionStore

TOKEN = "987654321:AAFakeTokenForTestsOnly_0123456789abcdef"
CHAT = "424242424"
STRANGER = "999000111"


class FakeResponse:
    def __init__(self, status_code: int = 200, text: str = "") -> None:
        self.status_code = status_code
        self.text = text or jsonlib.dumps({"ok": True})
        self.headers: Dict[str, str] = {}


class FakeHttp:
    def __init__(self) -> None:
        self.script: List[Any] = []
        self.calls: List[Dict[str, Any]] = []

    def post(self, url: str, json: Any = None, timeout: Any = None, **_kw: Any):
        self.calls.append({"url": url, "json": dict(json or {})})
        step = self.script.pop(0) if self.script else FakeResponse(200)
        if isinstance(step, BaseException):
            raise step
        return step

    @property
    def texts(self) -> List[str]:
        return [call["json"]["text"] for call in self.calls]


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    def blocked(*_a: Any, **_k: Any):
        raise AssertionError("network access is disabled in this test module")

    monkeypatch.setattr(httpx, "post", blocked)
    monkeypatch.setattr(httpx.Client, "send", blocked)
    monkeypatch.setattr(httpx.AsyncClient, "send", blocked)
    monkeypatch.setattr(TelegramChannel, "_signal_processing", lambda *a, **k: None)
    monkeypatch.setattr("openjarvis.channels.telegram.time.sleep", lambda s: None)


@pytest.fixture
def http(monkeypatch) -> FakeHttp:
    fake = FakeHttp()
    monkeypatch.setattr(httpx, "post", fake.post)
    return fake


def build_stack(db_path: Path, reply: str = "תשובה מג׳רוויס"):
    system = MagicMock()
    system.ask.return_value = {"content": reply}
    store = SessionStore(db_path=str(db_path))
    channel = TelegramChannel(
        bot_token=TOKEN, allowed_chat_ids=CHAT, allowed_user_ids=CHAT
    )
    bridge = ChannelBridge(
        channels={"telegram": channel},
        session_store=store,
        bus=EventBus(record_history=True),
        system=system,
        allowed_chat_ids={"telegram": CHAT},
        allowed_user_ids={"telegram": CHAT},
    )
    return SimpleNamespace(system=system, store=store, channel=channel, bridge=bridge)


def update(
    update_id: int,
    text: str | None = "מה מצב הבית?",
    *,
    chat_id: str = CHAT,
    sender_id: str = CHAT,
    **content: Any,
) -> SimpleNamespace:
    message = SimpleNamespace(
        text=text,
        message_id=100 + update_id % 1000,
        chat=SimpleNamespace(id=int(chat_id), type="private"),
        from_user=SimpleNamespace(id=int(sender_id)),
        **content,
    )
    return SimpleNamespace(update_id=update_id, message=message)


def deliver(stack, upd) -> None:
    asyncio.run(stack.channel._process_update(upd))


def count(store: SessionStore, table: str) -> int:
    return store._db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_duplicate_update_after_restart_is_not_answered_twice(tmp_path, http):
    db = tmp_path / "sessions.db"

    first = build_stack(db)
    deliver(first, update(7001))
    assert first.system.ask.call_count == 1
    assert len(http.calls) == 1  # the reply went out
    assert http.calls[0]["json"]["chat_id"] == CHAT
    first.bridge.close()  # process exits (closes the sqlite store)

    # Restart: fresh adapter (empty in-memory dedupe), fresh bridge, same file.
    second = build_stack(db)
    assert len(second.channel._processed_update_ids) == 0
    deliver(second, update(7001))  # Telegram re-delivers the unacknowledged update

    assert second.system.ask.call_count == 0  # no second agent run
    assert len(http.calls) == 1  # and no second reply
    receipts = second.store._db.execute(
        "SELECT channel_type, update_id FROM channel_update_receipts"
    ).fetchall()
    assert [tuple(r) for r in receipts] == [("telegram", "7001")]

    # Nothing is skipped either: the next, genuinely new update is answered.
    deliver(second, update(7002, "ומה עם המזגן?"))
    assert second.system.ask.call_count == 1
    assert len(http.calls) == 2
    second.bridge.close()


def test_new_updates_after_restart_are_not_skipped_even_with_lower_ids(tmp_path, http):
    """No high-water mark: Telegram may reuse a lower random id after a week."""
    db = tmp_path / "sessions.db"
    first = build_stack(db)
    deliver(first, update(9_000_000))
    first.bridge.close()

    second = build_stack(db)
    baseline = len(http.calls)
    deliver(second, update(1_234))  # lower than anything seen before
    assert second.system.ask.call_count == 1
    assert len(http.calls) == baseline + 1
    second.bridge.close()


def test_duplicate_in_the_same_process_is_answered_once(tmp_path, http):
    stack = build_stack(tmp_path / "sessions.db")

    deliver(stack, update(7001))
    deliver(stack, update(7001))

    assert stack.system.ask.call_count == 1
    assert len(http.calls) == 1
    stack.bridge.close()


def test_unauthorized_update_writes_no_session_and_no_receipt(tmp_path, http):
    stack = build_stack(tmp_path / "sessions.db")

    deliver(stack, update(7001, chat_id=STRANGER, sender_id=STRANGER))
    deliver(
        stack,
        update(
            7002,
            text=None,
            chat_id=STRANGER,
            sender_id=STRANGER,
            voice=SimpleNamespace(),
        ),
    )

    assert stack.system.ask.call_count == 0
    assert http.calls == []  # no reply to the stranger, text or voice
    assert count(stack.store, "channel_sessions") == 0  # no session write
    assert count(stack.store, "channel_update_receipts") == 0  # nothing claimed
    stack.bridge.close()


def test_authorized_update_creates_the_session_and_receipt(tmp_path, http):
    stack = build_stack(tmp_path / "sessions.db")

    deliver(stack, update(7001))

    assert count(stack.store, "channel_sessions") == 1
    assert count(stack.store, "channel_update_receipts") == 1
    stack.bridge.close()


def test_voice_message_after_restart_is_answered_in_text_only(tmp_path, http):
    stack = build_stack(tmp_path / "sessions.db")

    deliver(stack, update(7003, text=None, voice=SimpleNamespace(file_id="v")))

    assert stack.system.ask.call_count == 0  # no agent, no speech pipeline
    assert len(http.calls) == 1
    assert "text messages" in http.texts[0]
    assert count(stack.store, "channel_sessions") == 0  # not a conversation turn
    stack.bridge.close()


def test_long_answer_is_truncated_for_chat_and_complete_via_more(tmp_path, http):
    long_answer = ("מילה " * 1800).strip()  # ~9k chars > bridge max_length
    stack = build_stack(tmp_path / "sessions.db", reply=long_answer)

    deliver(stack, update(7001, "תכתוב לי הרבה"))

    assert len(http.calls) == 1
    first = http.texts[0]
    assert len(first) <= 4096 and "/more" in first  # fits one message
    pending = stack.store.get_or_create(
        f"telegram:user:{CHAT}:chat:{CHAT}",
        "telegram",
        requester_id=f"telegram:user:{CHAT}",
        owner_id=f"telegram:user:{CHAT}",
    )["pending_response"]
    assert pending == long_answer  # full text retained for /more

    deliver(stack, update(7002, "/more"))

    more_chunks = http.texts[1:]
    assert len(more_chunks) >= 2  # > 4096 chars => split by the adapter
    assert all(len(chunk) <= 4096 for chunk in more_chunks)
    assert "".join(more_chunks) == long_answer  # nothing lost
    assert {c["json"]["chat_id"] for c in http.calls} == {CHAT}
    stack.bridge.close()


def test_failed_reply_is_reported_not_silent(tmp_path, http, caplog):
    caplog.set_level(logging.DEBUG)
    http.script = [FakeResponse(500, '{"ok":false,"description":"boom"}')]
    stack = build_stack(tmp_path / "sessions.db")

    deliver(stack, update(7001))

    assert len(http.calls) == 1  # 5xx is ambiguous, never retried
    failed = [
        r for r in caplog.records if "stage=delivery_failed" in r.getMessage()
    ]
    assert failed and failed[0].levelno == logging.WARNING
    assert "cid=tg-7001" in failed[0].getMessage()
    assert TOKEN not in caplog.text
    stack.bridge.close()


# ---------------------------------------------------------------------------
# Defense in depth: the bridge itself must not leave a trace for a sender the
# adapter did not filter.
# ---------------------------------------------------------------------------


def test_bridge_does_not_claim_receipts_for_unauthorized_senders(tmp_path, http):
    stack = build_stack(tmp_path / "sessions.db")

    stack.bridge._on_channel_message(
        ChannelMessage(
            channel="telegram",
            sender=STRANGER,
            content="hello",
            message_id="1",
            conversation_id=STRANGER,
            metadata={"chat_type": "private", "update_id": "555"},
        )
    )

    assert http.calls == []
    assert stack.system.ask.call_count == 0
    assert count(stack.store, "channel_sessions") == 0
    assert count(stack.store, "channel_update_receipts") == 0
    stack.bridge.close()
