"""Discord calls: each request is one approval request."""

import asyncio
import threading
from types import SimpleNamespace

import pytest

from openjarvis.discord_voice import bridge as mod
from openjarvis.tools.user_approval import UserConfirmation


class _Agent:
    accepts_tools = True

    def __init__(self, engine, model, **kwargs):
        self.kwargs = kwargs


@pytest.fixture
def bridge(monkeypatch):
    b = mod.DiscordVoiceBridge.__new__(mod.DiscordVoiceBridge)
    b._system = SimpleNamespace(
        agent_name="fake",
        bus=None,
        tools=[],
        mcp_tools=[],
        capability_policy=None,
        rate_limiter=None,
        engine=None,
        model="m",
    )
    b.config = SimpleNamespace(agent=SimpleNamespace(max_turns=3))
    b.dv = SimpleNamespace()
    monkeypatch.setattr(
        "openjarvis.core.registry.AgentRegistry.get", lambda name: _Agent
    )
    monkeypatch.setattr(
        "openjarvis.security.runtime.agent_security_kwargs", lambda *a, **k: {}
    )
    monkeypatch.setattr(
        "openjarvis.security.runtime.wire_agent_security", lambda *a, **k: None
    )
    monkeypatch.setattr(mod, "CallEngine", lambda engine, options: engine)
    monkeypatch.setattr(mod, "call_engine_options", lambda dv: {})
    return b


def test_warm_up_agent_without_a_call(bridge):
    agent = bridge._make_agent(None)
    assert isinstance(agent.kwargs["confirm_callback"], UserConfirmation)


def test_call_keeps_the_agents_approvals(bridge):
    call = SimpleNamespace(approvals=None)
    agent = bridge._make_agent(call)
    assert call.approvals is agent.kwargs["confirm_callback"]


# --- approvals while the answer is being spoken ----------------------------------

PREAMBLE = "I'll delete the report now. "


def _agent_asking(b, results, *, before_asking=None, preamble=PREAMBLE):
    """A fake ``_run_agent``: streams ``preamble``, then asks for approval."""
    from openjarvis.engine.streaming import current_reply

    def run_agent(call, command):
        current_reply().feed(preamble)
        if before_asking is not None:
            before_asking()
        approved = b._confirm(call, "Delete report.txt?")
        results.append(approved)
        return preamble + ("Deleted it." if approved else "Left it alone.")

    return run_agent


def _is_question(text):
    return text.startswith("Confirmation needed")


def test_discord_confirm_waits_for_stream_idle(speaking_bridge, monkeypatch):
    """The question starts only after the queued preamble has played, and no
    answer is collected while the preamble plays."""
    b, call, speaker = speaking_bridge
    monkeypatch.setattr(mod, "_WAIT_POLL_SECONDS", 0.01)
    waiting = threading.Event()  # the approval is polling for the sync point

    def clock():
        if threading.current_thread() is not loop_thread:
            waiting.set()
        return mod.time.monotonic()

    monkeypatch.setattr(mod, "_clock", clock)
    seen, results = [], []

    async def on_play(text):
        seen.append((text, call.awaiting_confirmation))
        if text == "I'll delete the report now.":
            # Hold the first piece until the approval is waiting for its turn.
            await asyncio.to_thread(waiting.wait, 5)
        elif _is_question(text):
            call.confirm_answers.put("yes")

    speaker.on_play = on_play
    monkeypatch.setattr(
        b,
        "_run_agent",
        _agent_asking(b, results, preamble=PREAMBLE + "It is the old one"),
        raising=False,
    )

    async def run():
        nonlocal loop_thread
        loop_thread = threading.current_thread()
        b._loop = asyncio.get_running_loop()
        await asyncio.wait_for(b._answer(call, "delete the report"), 10)

    loop_thread = None
    asyncio.run(run())
    assert results == [True]
    texts = [text for text, _ in seen]
    # The unfinished sentence is flushed and spoken before the question.
    assert texts[:2] == ["I'll delete the report now.", "It is the old one"]
    assert _is_question(texts[2])
    assert texts[-1] == "Deleted it."
    assert [busy for text, busy in seen[:2]] == [False, False]


def test_confirm_denied_when_the_speaker_stalls(speaking_bridge, monkeypatch):
    """No progress for the stall limit: deny, and never ask over the reply."""
    b, call, speaker = speaking_bridge
    monkeypatch.setattr(mod, "_WAIT_POLL_SECONDS", 0.01)
    monkeypatch.setattr(mod, "_CONFIRM_STALL_SECONDS", 0)
    settled = threading.Event()
    results, awaiting = [], []

    async def on_play(text):
        awaiting.append(call.awaiting_confirmation)
        if text == "I'll delete the report now.":
            await asyncio.to_thread(settled.wait, 5)  # stuck until decided

    speaker.on_play = on_play
    asking = _agent_asking(b, results)

    def run_agent(call, command):
        try:
            return asking(call, command)
        finally:
            settled.set()

    monkeypatch.setattr(b, "_run_agent", run_agent, raising=False)

    async def run():
        b._loop = asyncio.get_running_loop()
        await asyncio.wait_for(b._answer(call, "delete the report"), 10)

    asyncio.run(run())
    assert results == [False]
    assert not any(_is_question(text) for text in speaker.played)
    assert speaker.played == ["I'll delete the report now.", "Left it alone."]
    assert awaiting == [False, False]
    assert call.confirm_asked_at == 0.0


def test_long_speech_before_approval_is_waited_out(speaking_bridge, monkeypatch):
    """The stall limit counts from the speaker's last progress, not the start."""
    b, call, speaker = speaking_bridge
    monkeypatch.setattr(mod, "_WAIT_POLL_SECONDS", 0.01)
    monkeypatch.setattr(mod, "_CONFIRM_STALL_SECONDS", 10)
    now = [1000.0]
    polled = threading.Event()  # the approval read the clock

    def clock():
        if threading.current_thread() is not loop_thread:
            polled.set()
        return now[0]

    monkeypatch.setattr(mod, "_clock", clock)
    preamble = "".join(f"Sentence number {n} is here. " for n in range(1, 5))
    seen, results = [], []

    async def on_play(text):
        seen.append((text, call.awaiting_confirmation))
        if text.startswith("Sentence number"):
            # Each sentence "plays" for 6 s; the approval checks meanwhile.
            now[0] += 6
            polled.clear()
            await asyncio.to_thread(polled.wait, 5)
        elif _is_question(text):
            call.confirm_answers.put("yes")

    speaker.on_play = on_play
    monkeypatch.setattr(
        b, "_run_agent", _agent_asking(b, results, preamble=preamble), raising=False
    )

    async def run():
        nonlocal loop_thread
        loop_thread = threading.current_thread()
        b._loop = asyncio.get_running_loop()
        await asyncio.wait_for(b._answer(call, "delete the report"), 10)

    loop_thread = None
    asyncio.run(run())
    assert results == [True]
    texts = [text for text, _ in seen]
    assert texts[:4] == [f"Sentence number {n} is here." for n in range(1, 5)]
    assert _is_question(texts[4])
    assert [busy for _, busy in seen[:4]] == [False] * 4


def test_confirm_after_a_barge_in_is_asked_at_once(speaking_bridge, monkeypatch):
    """A cut reply stops the speaker; the approval need not wait for it."""
    b, call, speaker = speaking_bridge
    monkeypatch.setattr(mod, "_WAIT_POLL_SECONDS", 0.01)
    monkeypatch.setattr(mod, "_CONFIRM_STALL_SECONDS", 5)
    cut = threading.Event()
    results = []

    def on_play(text):
        if text == "I'll delete the report now.":
            call.stop_speaking()
            cut.set()
        elif _is_question(text):
            call.confirm_answers.put("yes")

    speaker.on_play = on_play
    monkeypatch.setattr(
        b,
        "_run_agent",
        _agent_asking(b, results, before_asking=lambda: cut.wait(5)),
        raising=False,
    )

    async def run():
        b._loop = asyncio.get_running_loop()
        await asyncio.wait_for(b._answer(call, "delete the report"), 10)

    asyncio.run(run())
    assert results == [True]
    assert speaker.played[0] == "I'll delete the report now."
    assert any(_is_question(text) for text in speaker.played)
    assert "Deleted it." not in speaker.played  # the reply stays cut
