from types import SimpleNamespace

from openjarvis.cli.chat_cmd import _run_agent_turn
from openjarvis.snapshot.pin import ConversationPin, pinned_snapshot


class _Service:
    def __init__(self):
        self.n = 0

    def render(self):
        self.n += 1
        return f"## Snapshot {self.n}"


class _Agent:
    def __init__(self):
        self.seen = []

    def run(self, text, context=None):
        self.seen.append(pinned_snapshot())
        return SimpleNamespace(content="ok")


def test_turn_runs_with_pinned_snapshot(monkeypatch):
    svc = _Service()
    monkeypatch.setattr("openjarvis.snapshot.service.get_snapshot_service", lambda: svc)
    agent = _Agent()
    pin = ConversationPin()
    _run_agent_turn(agent, pin, "hi", None)
    assert agent.seen == ["## Snapshot 1"]


def test_new_pin_after_clear_rerenders(monkeypatch):
    svc = _Service()
    monkeypatch.setattr("openjarvis.snapshot.service.get_snapshot_service", lambda: svc)
    agent = _Agent()
    pin = ConversationPin()
    _run_agent_turn(agent, pin, "a", None)
    _run_agent_turn(agent, pin, "b", None)
    assert svc.n == 1
    _run_agent_turn(agent, ConversationPin(), "c", None)
    assert svc.n == 2
    assert agent.seen == ["## Snapshot 1", "## Snapshot 1", "## Snapshot 2"]


def test_each_turn_is_one_approval_request(monkeypatch):
    from openjarvis.tools.user_approval import UserConfirmation

    monkeypatch.setattr(
        "openjarvis.snapshot.service.get_snapshot_service", lambda: None
    )
    questions = []

    def user(question):
        questions.append(question)
        return True

    approvals = UserConfirmation(user)

    class _Asking:
        def run(self, text, context=None):
            assert approvals.ask_user("rm a?") and approvals.ask_user("rm b?")
            return SimpleNamespace(content="ok")

    _run_agent_turn(_Asking(), ConversationPin(), "delete a", None, approvals)
    assert len(questions) == 1
    _run_agent_turn(_Asking(), ConversationPin(), "delete b", None, approvals)
    assert len(questions) == 2
