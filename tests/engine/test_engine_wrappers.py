"""Tests for InstrumentedEngine, GuardrailsEngine, and MultiEngine stream_full
delegation."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Dict, List

import pytest

from openjarvis.core.events import EventBus
from openjarvis.core.types import Message, Role
from openjarvis.engine._stubs import InferenceEngine, StreamChunk
from openjarvis.engine.multi import MultiEngine
from openjarvis.security.guardrails import GuardrailsEngine
from openjarvis.telemetry.instrumented_engine import InstrumentedEngine


def test_multi_engine_preserves_known_owner_when_discovery_fails(monkeypatch):
    engine = _FakeStreamFullEngine([])
    monkeypatch.setattr(engine, "list_models", lambda: ["private/model"])
    multi = MultiEngine([("local", engine)])

    def unavailable():
        raise RuntimeError("metadata unavailable")

    monkeypatch.setattr(engine, "list_models", unavailable)
    multi._refresh_map()
    assert multi.engine_key_for("private/model") == "local"
    assert multi._engine_for("private/model") is engine


def test_multi_engine_honors_healthy_model_removal(monkeypatch):
    engine = _FakeStreamFullEngine([])
    monkeypatch.setattr(engine, "list_models", lambda: ["private/model"])
    multi = MultiEngine([("local", engine)])
    monkeypatch.setattr(engine, "list_models", lambda: [])
    multi._refresh_map()
    assert multi.engine_key_for("private/model") is None


def test_multi_engine_list_models_uses_ttl_cache(monkeypatch):
    calls = 0
    now = 100.0

    def fake_monotonic() -> float:
        return now

    monkeypatch.setattr("openjarvis.engine.multi.time.monotonic", fake_monotonic)

    engine = _FakeStreamFullEngine([])

    def list_models() -> list[str]:
        nonlocal calls
        calls += 1
        return ["model-1"] if calls == 1 else ["model-1", "model-2"]

    monkeypatch.setattr(engine, "list_models", list_models)
    multi = MultiEngine([("local", engine)])
    assert calls == 1

    # Within TTL: returns cached list without polling engine again.
    now = 110.0
    assert multi.list_models() == ["model-1"]
    assert calls == 1

    # After TTL expires: refreshes from engine.
    now = 131.0
    assert multi.list_models() == ["model-1", "model-2"]
    assert calls == 2


def test_multi_engine_missing_model_refresh_cooldown(monkeypatch):
    calls = 0
    now = 200.0

    monkeypatch.setattr("openjarvis.engine.multi.time.monotonic", lambda: now)

    engine = _FakeStreamFullEngine([])

    def list_models() -> list[str]:
        nonlocal calls
        calls += 1
        return ["known"] if calls == 1 else ["known", "late-model"]

    monkeypatch.setattr(engine, "list_models", list_models)
    multi = MultiEngine([("local", engine)])
    assert calls == 1

    # Within cooldown (5s): missing model lookup does not re-poll.
    now = 202.0
    assert multi.engine_key_for("late-model") is None
    assert calls == 1
    with pytest.raises(ValueError, match="not found"):
        multi._engine_for("late-model")
    assert calls == 1

    # After cooldown: refreshes and finds newly advertised model.
    now = 206.0
    assert multi._engine_for("late-model") is engine
    assert calls == 2


def test_multi_engine_health_returns_fast_without_waiting_for_slow_engine():
    import threading
    import time

    release_slow = threading.Event()

    class _SlowDeadEngine(_FakeStreamFullEngine):
        def health(self) -> bool:
            release_slow.wait(timeout=2.0)
            return False

    class _FastHealthyEngine(_FakeStreamFullEngine):
        def health(self) -> bool:
            return True

    multi = MultiEngine(
        [
            ("slow", _SlowDeadEngine([])),
            ("fast", _FastHealthyEngine([])),
        ]
    )
    start = time.monotonic()
    healthy = multi.health()
    elapsed = time.monotonic() - start
    release_slow.set()

    assert healthy is True
    assert elapsed < 0.5


def test_multi_engine_health_returns_false_when_all_unhealthy_or_raising():
    class _FailingEngine(_FakeStreamFullEngine):
        def health(self) -> bool:
            raise RuntimeError("boom")

    class _UnhealthyEngine(_FakeStreamFullEngine):
        def health(self) -> bool:
            return False

    multi = MultiEngine(
        [
            ("fail", _FailingEngine([])),
            ("down", _UnhealthyEngine([])),
        ]
    )
    assert multi.health() is False
    assert MultiEngine([]).health() is False


# ---------------------------------------------------------------------------
# Fake engine that yields predetermined StreamChunks via stream_full
# ---------------------------------------------------------------------------


class _FakeStreamFullEngine(InferenceEngine):
    engine_id = "fake-sf"

    def __init__(self, chunks: list[StreamChunk]) -> None:
        self._chunks = chunks

    def generate(self, messages, *, model, **kwargs) -> Dict[str, Any]:
        return {"content": "ok", "usage": {}}

    async def stream(self, messages, *, model, **kwargs) -> AsyncIterator[str]:
        yield "ok"

    async def stream_full(
        self, messages, *, model, **kwargs
    ) -> AsyncIterator[StreamChunk]:
        for c in self._chunks:
            yield c

    def list_models(self) -> List[str]:
        return ["fake-model"]

    def health(self) -> bool:
        return True


# ---------------------------------------------------------------------------
# InstrumentedEngine.stream_full delegation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_instrumented_delegates_stream_full():
    """InstrumentedEngine.stream_full delegates to inner engine."""
    expected = [
        StreamChunk(content="Hello"),
        StreamChunk(content=" world"),
        StreamChunk(finish_reason="stop"),
    ]
    inner = _FakeStreamFullEngine(expected)
    bus = EventBus(record_history=True)
    engine = InstrumentedEngine(inner, bus)

    result = []
    async for chunk in engine.stream_full(
        [Message(role=Role.USER, content="test")],
        model="fake-model",
    ):
        result.append(chunk)

    assert len(result) == 3
    assert result[0].content == "Hello"
    assert result[1].content == " world"
    assert result[2].finish_reason == "stop"


# ---------------------------------------------------------------------------
# GuardrailsEngine.stream_full delegation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_guardrails_delegates_stream_full():
    """GuardrailsEngine.stream_full delegates to wrapped engine."""
    expected = [
        StreamChunk(content="safe output"),
        StreamChunk(finish_reason="stop"),
    ]
    inner = _FakeStreamFullEngine(expected)
    engine = GuardrailsEngine(inner, scanners=[])

    result = []
    async for chunk in engine.stream_full(
        [Message(role=Role.USER, content="test")],
        model="fake-model",
    ):
        result.append(chunk)

    assert len(result) == 2
    assert result[0].content == "safe output"
    assert result[1].finish_reason == "stop"


# ---------------------------------------------------------------------------
# MultiEngine.stream_full routing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_multi_routes_stream_full_by_model():
    """MultiEngine routes stream_full to the correct engine by model name."""
    chunks_a = [StreamChunk(content="from A"), StreamChunk(finish_reason="stop")]
    chunks_b = [StreamChunk(content="from B"), StreamChunk(finish_reason="stop")]

    engine_a = _FakeStreamFullEngine(chunks_a)
    engine_a.list_models = lambda: ["model-a"]

    engine_b = _FakeStreamFullEngine(chunks_b)
    engine_b.list_models = lambda: ["model-b"]

    multi = MultiEngine([("a", engine_a), ("b", engine_b)])
    assert multi.engine_key_for("model-a") == "a"
    assert multi.engine_key_for("model-b") == "b"
    assert multi.engine_key_for("missing") is None

    # Route to engine A
    result_a = []
    async for chunk in multi.stream_full(
        [Message(role=Role.USER, content="test")],
        model="model-a",
    ):
        result_a.append(chunk)

    assert result_a[0].content == "from A"

    # Route to engine B
    result_b = []
    async for chunk in multi.stream_full(
        [Message(role=Role.USER, content="test")],
        model="model-b",
    ):
        result_b.append(chunk)

    assert result_b[0].content == "from B"
