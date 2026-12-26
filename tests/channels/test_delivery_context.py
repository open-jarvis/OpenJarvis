"""Tests for per-turn outbound channel delivery context."""

from __future__ import annotations

import asyncio

import pytest

from openjarvis.channels.delivery_context import (
    ChannelDeliveryContext,
    bind_delivery_context,
    current_delivery_context,
)


def test_binding_resets_after_exit() -> None:
    context = ChannelDeliveryContext("telegram", "chat-1", "message-2")

    with bind_delivery_context(context):
        assert current_delivery_context() == context

    assert current_delivery_context() is None


def test_binding_resets_after_error() -> None:
    with pytest.raises(RuntimeError):
        with bind_delivery_context(
            ChannelDeliveryContext("telegram", "chat-1", "message-2")
        ):
            raise RuntimeError("boom")

    assert current_delivery_context() is None


def test_context_isolated_between_async_tasks() -> None:
    async def read(destination: str) -> str:
        with bind_delivery_context(
            ChannelDeliveryContext("telegram", destination, "message")
        ):
            await asyncio.sleep(0)
            context = current_delivery_context()
            assert context is not None
            return context.destination

    async def run() -> list[str]:
        return await asyncio.gather(read("chat-a"), read("chat-b"))

    assert asyncio.run(run()) == ["chat-a", "chat-b"]
