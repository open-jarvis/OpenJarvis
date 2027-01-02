"""DeepSeek streaming must not hold the event loop between tokens."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from openjarvis.core.types import Message, Role
from openjarvis.engine.cloud import CloudEngine


@pytest.mark.asyncio
async def test_queued_consumer_gets_tokens_while_the_sdk_read_is_blocked(monkeypatch):
    heard_first = threading.Event()
    released_in_time = []

    def chunk(token):
        delta = SimpleNamespace(content=token)
        return SimpleNamespace(choices=[SimpleNamespace(delta=delta)])

    def response():
        yield chunk("first")
        released_in_time.append(heard_first.wait(timeout=2))
        yield chunk("second")

    completions = SimpleNamespace(create=lambda **_: response())
    engine = CloudEngine()
    monkeypatch.setattr(
        engine,
        "_deepseek_client",
        SimpleNamespace(chat=SimpleNamespace(completions=completions)),
    )
    queue: asyncio.Queue = asyncio.Queue()

    async def produce():
        messages = [Message(role=Role.USER, content="hi")]
        async for token in engine.stream(messages, model="deepseek-v4-flash"):
            queue.put_nowait(token)

    producer = asyncio.create_task(produce())
    assert await queue.get() == "first"
    heard_first.set()
    await producer

    assert released_in_time == [True]
    assert await queue.get() == "second"
