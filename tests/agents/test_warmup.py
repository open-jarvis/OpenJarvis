"""Background prompt-cache warm-up."""

from __future__ import annotations

from openjarvis.agents.warmup import warm_up_in_background


class _Agent:
    def __init__(self, results):
        self.results = list(results)
        self.calls = 0

    def warm_up(self):
        self.calls += 1
        return self.results.pop(0)


def test_retries_until_engine_answers():
    agent = _Agent([False, False, True])
    thread = warm_up_in_background(agent, sleep=lambda s: None)
    thread.join(timeout=5)
    assert agent.calls == 3


def test_gives_up_after_attempts():
    agent = _Agent([False] * 3)
    thread = warm_up_in_background(agent, attempts=3, sleep=lambda s: None)
    thread.join(timeout=5)
    assert agent.calls == 3


def test_agents_without_warm_up_are_skipped():
    assert warm_up_in_background(object()) is None
