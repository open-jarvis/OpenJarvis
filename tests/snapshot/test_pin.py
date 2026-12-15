from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

from openjarvis.snapshot import pin as pin_mod
from openjarvis.snapshot.pin import (
    ConversationPin,
    WebPinStore,
    conversation_turn,
    pinned_snapshot,
    use_snapshot,
)

T0 = datetime(2026, 12, 15, 10, 0, tzinfo=timezone.utc)
MIN = timedelta(minutes=1)


def _renderer():
    calls = []

    def render():
        calls.append(1)
        return f"snap{len(calls)}"

    return render, calls


def test_text_stays_identical_during_active_conversation():
    render, calls = _renderer()
    p = ConversationPin()
    texts = set()
    for i in range(11):
        start = T0 + 2 * i * MIN
        texts.add(p.text_for_turn(render, start))
        p.turn_finished(start + MIN)
    assert len(calls) == 1
    assert texts == {"snap1"}


def test_repins_after_idle_pause():
    render, calls = _renderer()
    p = ConversationPin()
    p.text_for_turn(render, T0)
    p.turn_finished(T0 + 10 * MIN)
    assert p.text_for_turn(render, T0 + 20 * MIN) == "snap2"
    assert len(calls) == 2


def test_repins_on_new_day():
    render, calls = _renderer()
    p = ConversationPin()
    a = datetime(2026, 12, 15, 23, 58, tzinfo=timezone.utc)
    p.text_for_turn(render, a)
    p.turn_finished(a + MIN)
    assert p.text_for_turn(render, a + 3 * MIN) == "snap2"


def test_web_new_conversation_gets_fresh_pin():
    store = WebPinStore()
    first = store.pin_for([("user", "hi")], T0)
    again = store.pin_for([("user", "hi")], T0 + MIN)
    assert first is not again


def test_web_follow_up_reuses_pin_and_miss_creates_one():
    store = WebPinStore()
    first = store.pin_for([("user", "hi")], T0)
    follow = [("system", "x"), ("user", "hi"), ("assistant", "yo"), ("user", "more")]
    assert store.pin_for(follow, T0 + MIN) is first
    miss = store.pin_for([("user", "other"), ("assistant", "a"), ("user", "b")], T0)
    assert miss is not first
    assert store.pin_for([("user", "other"), ("assistant", "a")], T0) is miss


def test_web_store_evicts_expired_and_oldest():
    store = WebPinStore(max_entries=2, ttl=timedelta(hours=1))
    conv = lambda t: [("user", t), ("assistant", "a")]  # noqa: E731
    a = store.pin_for(conv("a"), T0)
    store.pin_for(conv("b"), T0 + MIN)
    store.pin_for(conv("c"), T0 + 2 * MIN)  # evicts oldest (a)
    assert store.pin_for(conv("a"), T0 + 3 * MIN) is not a
    b2 = store.pin_for(conv("b"), T0 + 4 * MIN)
    late = T0 + timedelta(hours=3)
    assert store.pin_for(conv("b"), late) is not b2  # expired


def test_pins_do_not_leak_between_threads():
    barrier = threading.Barrier(2)
    seen = {}

    def run(name):
        with use_snapshot(name):
            barrier.wait()
            seen[name] = pinned_snapshot()
            barrier.wait()

    ts = [threading.Thread(target=run, args=(n,)) for n in ("A", "B")]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert seen == {"A": "A", "B": "B"}
    assert pinned_snapshot() == ""


def test_conversation_turn_without_service_is_noop(monkeypatch):
    monkeypatch.setattr(
        "openjarvis.snapshot.service.get_snapshot_service", lambda: None
    )
    with conversation_turn(ConversationPin()):
        assert pinned_snapshot() == ""
    with conversation_turn(None, lambda: "x"):
        assert pinned_snapshot() == ""


def test_conversation_turn_sets_text_and_records_end():
    p = ConversationPin()
    try:
        with conversation_turn(p, lambda: "hello"):
            assert pinned_snapshot() == "hello"
            raise RuntimeError
    except RuntimeError:
        pass
    assert pinned_snapshot() == ""
    assert p._last_turn_end is not None
    assert pin_mod.REPIN_AFTER == timedelta(minutes=15)


def test_conversation_turn_survives_failing_render(caplog):
    p = ConversationPin()

    def boom():
        raise ValueError("secret subject line")

    with caplog.at_level("WARNING", logger="openjarvis.snapshot"):
        with conversation_turn(p, boom):
            assert pinned_snapshot() == ""
    assert "ValueError" in caplog.text
    assert "secret subject line" not in caplog.text
    assert p._last_turn_end is not None


def test_conversation_turn_uses_the_services_timezone(monkeypatch):
    class FakeService:
        timezone = "Pacific/Kiritimati"  # UTC+14, never the host's zone

        def render(self, now=None):
            return "x"

    monkeypatch.setattr(
        "openjarvis.snapshot.service.get_snapshot_service", lambda: FakeService()
    )
    p = ConversationPin()
    with conversation_turn(p):
        pass
    assert p._pinned_at.utcoffset() == timedelta(hours=14)
    assert p._last_turn_end.utcoffset() == timedelta(hours=14)
