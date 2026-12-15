"""Discord calls: refresh the snapshot at call start and pin it per call."""

import asyncio
import time
from concurrent.futures import Future
from types import SimpleNamespace

from openjarvis.discord_voice import bridge as mod
from openjarvis.discord_voice.conversation import CallConversation
from openjarvis.discord_voice.segmenter import UtteranceSegmenter
from openjarvis.snapshot.pin import pinned_snapshot


class FakeService:
    def __init__(self, text="before"):
        self.text = text
        self.refreshes = 0
        self.future = Future()

    def refresh_soon(self):
        self.refreshes += 1
        return self.future

    def render(self, now=None):
        return self.text


class FakeAgent:
    def __init__(self):
        self.seen = []

    def run(self, query, context=None):
        self.seen.append(pinned_snapshot())
        return SimpleNamespace(content="ok")


def _bridge(monkeypatch, service):
    b = mod.DiscordVoiceBridge.__new__(mod.DiscordVoiceBridge)
    b.dv = SimpleNamespace(wake_word="Jarvis", follow_up_seconds=10)
    b._call = None
    agent = FakeAgent()
    monkeypatch.setattr(b, "_make_agent", lambda call: agent, raising=False)
    monkeypatch.setattr(
        "openjarvis.snapshot.service.get_snapshot_service", lambda: service
    )
    monkeypatch.setattr(mod, "get_snapshot_service", lambda: service)
    return b, agent


def _call():
    return mod._Call(
        conversation=CallConversation("Jarvis"), segmenter=UtteranceSegmenter()
    )


def test_call_start_triggers_refresh(monkeypatch):
    service = FakeService()
    b, _ = _bridge(monkeypatch, service)

    async def fake_run_call(call, intro, ring):
        pass

    monkeypatch.setattr(b, "_run_call", fake_run_call, raising=False)

    async def go():
        b._start_call("hi", ring=False)
        await asyncio.sleep(0)

    asyncio.run(go())
    assert service.refreshes == 1
    assert b._call.snapshot_ready is service.future


def test_first_question_waits_at_most_two_seconds(monkeypatch):
    service = FakeService("snap")
    b, agent = _bridge(monkeypatch, service)
    call = _call()
    call.snapshot_ready = Future()  # never resolves
    start = time.monotonic()
    b._run_agent(call, "hello")
    assert time.monotonic() - start < 2.3
    assert agent.seen == ["snap"]


def test_call_uses_fresh_snapshot_when_ready(monkeypatch):
    service = FakeService("before")
    b, agent = _bridge(monkeypatch, service)
    call = _call()
    call.snapshot_ready = Future()

    def resolve():
        service.text = "after"
        call.snapshot_ready.set_result(None)

    resolve()
    b._run_agent(call, "hello")
    assert agent.seen == ["after"]


def test_pin_is_stable_within_a_call(monkeypatch):
    service = FakeService("one")
    b, agent = _bridge(monkeypatch, service)
    call = _call()
    b._run_agent(call, "a")
    service.text = "two"
    b._run_agent(call, "b")
    assert agent.seen == ["one", "one"]


def test_warm_up_agent_has_no_snapshot(monkeypatch):
    service = FakeService("snap")
    b, _ = _bridge(monkeypatch, service)
    seen = []

    class Agent:
        pass

    monkeypatch.setattr(b, "_make_agent", lambda call: seen.append(call) or Agent())
    monkeypatch.setattr(
        "openjarvis.agents.warmup.warm_up_in_background", lambda agent: None
    )
    b._warm_prompt_cache()
    assert seen == [None]
    assert pinned_snapshot() == ""
