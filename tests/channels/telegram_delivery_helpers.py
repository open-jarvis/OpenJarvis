"""Shared mock-transport helpers for the Telegram delivery-ledger tests.

Nothing here touches the network or a real bot.  ``httpx.post`` is replaced by a
scripted fake (a guard fixture fails any test that forgets to), updates are fed
to ``TelegramChannel._process_update`` as fake PTB ``Update`` objects, and the
whole stack (adapter -> bridge -> sqlite ``SessionStore``) lives under
``tmp_path``.  The fakes mirror those in ``test_telegram_reliability.py`` but
answer an accepted ``sendMessage`` the way Telegram does (``result.message_id``)
so tests can assert the ids the ledger records.
"""

from __future__ import annotations

import asyncio
import json as jsonlib
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import httpx
import pytest

from openjarvis.channels.telegram import TelegramChannel
from openjarvis.core.events import EventBus
from openjarvis.server.channel_bridge import ChannelBridge
from openjarvis.server.session_store import SessionStore

TOKEN = "987654321:AAFakeTokenForTestsOnly_0123456789abcdef"
TOKEN_SECRET_HALF = TOKEN.split(":", 1)[1]
TOKEN_URL = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
CHAT = "424242424"
STRANGER = "999000111"
REQUESTER = f"telegram:user:{CHAT}"
SESSION_KEY = f"telegram:user:{CHAT}:chat:{CHAT}"
REPLY = "תשובה מג׳רוויס"
FIRST_MESSAGE_ID = 9001


class SimulatedCrash(BaseException):
    """Stands in for SIGKILL.

    Deliberately *not* an ``Exception``: no ``except Exception`` handler in the
    adapter or the bridge swallows it, so whatever state was persisted when it
    was raised is exactly what a real crash would have left behind.
    """


class FakeResponse:
    def __init__(self, status_code: int = 200, text: str = "", headers=None) -> None:
        self.status_code = status_code
        self.text = text or (jsonlib.dumps({"ok": True}) if status_code == 200 else "")
        self.headers = headers or {}

    def json(self) -> Any:
        return jsonlib.loads(self.text)


def accepted(message_id: int) -> FakeResponse:
    """What Telegram answers for an accepted ``sendMessage``."""
    body = {
        "ok": True,
        "result": {"message_id": message_id, "chat": {"id": int(CHAT)}},
    }
    return FakeResponse(200, jsonlib.dumps(body))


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
    """Scripted ``httpx.post``: each call consumes one step.

    A step is a response, an exception (raised) or a callable (called with the
    JSON payload).  With no script left every call is an accepted message with
    the next sequential message id (9001, 9002, ...).
    """

    def __init__(self) -> None:
        self.script: List[Any] = []
        self.calls: List[Dict[str, Any]] = []
        self._next_id = FIRST_MESSAGE_ID

    def post(self, url: str, json: Any = None, timeout: Any = None, **_kw: Any):
        payload = dict(json or {})
        self.calls.append({"url": url, "json": payload, "timeout": timeout})
        if self.script:
            step = self.script.pop(0)
        else:
            step = accepted(self._next_id)
            self._next_id += 1
        if callable(step) and not isinstance(step, BaseException):
            step = step(payload)
        if isinstance(step, BaseException):
            raise step
        return step

    @property
    def payloads(self) -> List[Dict[str, Any]]:
        return [call["json"] for call in self.calls]

    @property
    def texts(self) -> List[str]:
        return [call["json"].get("text", "") for call in self.calls]


def install_network_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail loudly if any test reaches for a real HTTP client or a real poller."""

    def blocked(*_a: Any, **_k: Any):
        raise AssertionError("network access is disabled in this test module")

    monkeypatch.setattr(httpx, "post", blocked)
    monkeypatch.setattr(httpx.Client, "send", blocked)
    monkeypatch.setattr(httpx.AsyncClient, "send", blocked)
    # The "still working" typing indicator posts from a helper thread.
    monkeypatch.setattr(TelegramChannel, "_signal_processing", lambda *a, **k: None)
    # Never start a real long-poller (it would talk to api.telegram.org).
    monkeypatch.setattr(TelegramChannel, "connect", lambda self: None)
    # Backoff sleeps are recorded by the tests that care, never slept.
    monkeypatch.setattr("openjarvis.channels.telegram.time.sleep", lambda s: None)


def build_stack(
    db_path: Path,
    reply: str = REPLY,
    *,
    allowed_chat: str = CHAT,
    bus: Optional[EventBus] = None,
    token: str = TOKEN,
) -> SimpleNamespace:
    """Real adapter + bridge + sqlite store; only the LLM and HTTP are faked."""
    system = MagicMock()
    system.ask.return_value = {"content": reply}
    store = SessionStore(db_path=str(db_path))
    channel = TelegramChannel(
        bot_token=token,
        allowed_chat_ids=allowed_chat,
        allowed_user_ids=allowed_chat,
        bus=bus,
    )
    bridge = ChannelBridge(
        channels={"telegram": channel},
        session_store=store,
        bus=EventBus(record_history=True),
        system=system,
        allowed_chat_ids={"telegram": allowed_chat},
        allowed_user_ids={"telegram": allowed_chat},
    )
    return SimpleNamespace(
        system=system, store=store, channel=channel, bridge=bridge, db=db_path
    )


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


def deliver(stack: SimpleNamespace, upd: Any) -> None:
    """Feed one update through the adapter exactly like PTB's handler would."""
    asyncio.run(stack.channel._process_update(upd))


def cid(update_id: int) -> str:
    return f"tg-{update_id}"


def state_of(stack: SimpleNamespace, update_id: int) -> Optional[str]:
    row = stack.store.get_delivery(cid(update_id), "telegram")
    return row["state"] if row else None


def age_rows(store: SessionStore, seconds: float) -> None:
    """Make every ledger row look ``seconds`` older (a crash long ago)."""
    store._db.execute(
        "UPDATE channel_delivery_ledger SET updated_at = updated_at - ?, "
        "created_at = created_at - ?",
        (seconds, seconds),
    )
    store._db.commit()


def count(store: SessionStore, table: str) -> int:
    return store._db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def dump_ledger(store: SessionStore) -> str:
    """Every column of every ledger row (and queue row) as one string."""
    chunks: List[str] = []
    for table in ("channel_delivery_ledger", "channel_notification_deliveries"):
        for row in store._db.execute(f"SELECT * FROM {table}").fetchall():
            chunks.append(repr(tuple(row)))
    return "\n".join(chunks)


def db_file_text(db_path: Path) -> str:
    """The raw sqlite file (after a WAL checkpoint) decoded leniently."""
    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute("PRAGMA wal_checkpoint(FULL)")
    finally:
        connection.close()
    return Path(db_path).read_bytes().decode("latin-1")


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


def stage_lines(caplog, stage: str) -> List[str]:
    """Rendered ``telegram_event`` lines whose stage is exactly ``stage``."""
    token = f"stage={stage} "
    return [
        record.getMessage()
        for record in caplog.records
        if token in record.getMessage() + " "
    ]
