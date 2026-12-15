"""Discord calls: each request is one approval request."""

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
