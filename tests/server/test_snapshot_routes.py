from types import SimpleNamespace

from openjarvis.server import routes
from openjarvis.server.models import ChatCompletionRequest, ChatMessage
from openjarvis.snapshot.pin import WebPinStore, pinned_snapshot


class _Service:
    def __init__(self):
        self.text = "## Snapshot A"

    def render(self):
        return self.text


class _Agent:
    _model = "m"

    def __init__(self):
        self.seen = []

    def run(self, text, context=None):
        self.seen.append(pinned_snapshot())
        return SimpleNamespace(content="ok", metadata={})


def _req(*pairs):
    return ChatCompletionRequest(
        model="m", messages=[ChatMessage(role=r, content=c) for r, c in pairs]
    )


def test_handle_agent_runs_with_pinned_snapshot(monkeypatch):
    svc = _Service()
    monkeypatch.setattr("openjarvis.snapshot.service.get_snapshot_service", lambda: svc)
    monkeypatch.setattr(routes, "_WEB_PINS", WebPinStore())
    agent = _Agent()
    routes._handle_agent(agent, "m", _req(("user", "hi")))
    svc.text = "## Snapshot B"
    routes._handle_agent(
        agent, "m", _req(("user", "hi"), ("assistant", "yo"), ("user", "more"))
    )
    assert agent.seen == ["## Snapshot A", "## Snapshot A"]


def test_handle_agent_without_service_runs_plainly(monkeypatch):
    monkeypatch.setattr(
        "openjarvis.snapshot.service.get_snapshot_service", lambda: None
    )
    agent = _Agent()
    routes._handle_agent(agent, "m", _req(("user", "hi")))
    assert agent.seen == [""]

