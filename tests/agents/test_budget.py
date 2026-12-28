import pytest

from openjarvis.agents._stubs import AgentResult
from openjarvis.agents.executor import AgentExecutor
from openjarvis.agents.manager import AgentManager
from openjarvis.core.events import EventBus, EventType


def test_budget_exceeded_sets_status(tmp_path):
    """Agent exceeding max_cost gets status budget_exceeded."""
    mgr = AgentManager(str(tmp_path / "test.db"))
    bus = EventBus(record_history=True)
    executor = AgentExecutor(mgr, bus)

    agent = mgr.create_agent("expensive", config={"max_cost": 1.0})
    mgr.start_tick(agent["id"])

    result = AgentResult(content="done", metadata={"cost": 1.50, "tokens_used": 100})
    executor._finalize_tick(agent["id"], result, error=None, duration=1.0)

    updated = mgr.get_agent(agent["id"])
    assert updated["status"] == "budget_exceeded"

    budget_events = [
        e for e in bus.history if e.event_type == EventType.AGENT_BUDGET_EXCEEDED
    ]
    assert len(budget_events) == 1
    mgr.close()


def test_budget_not_exceeded_stays_idle(tmp_path):
    """Agent under budget stays idle."""
    mgr = AgentManager(str(tmp_path / "test.db"))
    bus = EventBus(record_history=True)
    executor = AgentExecutor(mgr, bus)

    agent = mgr.create_agent("cheap", config={"max_cost": 10.0})
    mgr.start_tick(agent["id"])

    result = AgentResult(content="done", metadata={"cost": 0.50, "tokens_used": 50})
    executor._finalize_tick(agent["id"], result, error=None, duration=1.0)

    updated = mgr.get_agent(agent["id"])
    assert updated["status"] == "idle"
    mgr.close()


def test_budget_unlimited_skips_check(tmp_path):
    """max_cost=0 means unlimited — no budget enforcement."""
    mgr = AgentManager(str(tmp_path / "test.db"))
    bus = EventBus()
    executor = AgentExecutor(mgr, bus)

    agent = mgr.create_agent("unlimited", config={"max_cost": 0})
    mgr.start_tick(agent["id"])

    result = AgentResult(
        content="done",
        metadata={"cost": 999.99, "tokens_used": 1000000},
    )
    executor._finalize_tick(agent["id"], result, error=None, duration=1.0)

    updated = mgr.get_agent(agent["id"])
    assert updated["status"] == "idle"
    mgr.close()


def test_token_budget_exceeded(tmp_path):
    """Agent exceeding max_total_tokens gets budget_exceeded."""
    mgr = AgentManager(str(tmp_path / "test.db"))
    bus = EventBus()
    executor = AgentExecutor(mgr, bus)

    agent = mgr.create_agent("token-heavy", config={"max_total_tokens": 1000})
    mgr.start_tick(agent["id"])

    result = AgentResult(content="done", metadata={"cost": 0.01, "tokens_used": 1500})
    executor._finalize_tick(agent["id"], result, error=None, duration=1.0)

    updated = mgr.get_agent(agent["id"])
    assert updated["status"] == "budget_exceeded"
    mgr.close()


def test_per_response_max_tokens_is_not_a_lifetime_budget(tmp_path):
    """``max_tokens`` caps one response; it must not disable the agent.

    Agent templates and the agent chat route use ``config["max_tokens"]`` as
    the per-response generation limit (like ``temperature``). Reading the
    same key as a lifetime token budget flipped such agents to
    ``budget_exceeded`` once their cumulative usage passed that number, and
    the scheduler then skipped them for good.
    """
    mgr = AgentManager(str(tmp_path / "test.db"))
    bus = EventBus(record_history=True)
    executor = AgentExecutor(mgr, bus)

    agent = mgr.create_agent("chatty", config={"max_tokens": 4096})
    mgr.start_tick(agent["id"])

    result = AgentResult(content="done", metadata={"cost": 0.0, "tokens_used": 9000})
    executor._finalize_tick(agent["id"], result, error=None, duration=1.0)

    updated = mgr.get_agent(agent["id"])
    assert updated["status"] == "idle"
    assert not [
        e for e in bus.history if e.event_type == EventType.AGENT_BUDGET_EXCEEDED
    ]
    mgr.close()


def test_bundled_template_agent_survives_a_tick(tmp_path):
    """An agent created from a bundled template keeps running after one tick.

    ``personal_deep_research`` ships with ``max_tokens = 4096``; a single
    research run uses more tokens than that.
    """
    mgr = AgentManager(str(tmp_path / "test.db"))
    bus = EventBus()
    executor = AgentExecutor(mgr, bus)

    agent = mgr.create_from_template("personal_deep_research", "researcher")
    assert agent["config"]["max_tokens"] == 4096
    mgr.start_tick(agent["id"])

    result = AgentResult(content="report", metadata={"tokens_used": 20000})
    executor._finalize_tick(agent["id"], result, error=None, duration=1.0)

    assert mgr.get_agent(agent["id"])["status"] == "idle"
    mgr.close()


def test_lifetime_budget_accumulates_across_ticks_with_response_limit(tmp_path):
    """A response limit and a lifetime limit remain independent."""
    mgr = AgentManager(str(tmp_path / "test.db"))
    bus = EventBus(record_history=True)
    executor = AgentExecutor(mgr, bus)
    agent = mgr.create_agent(
        "bounded", config={"max_tokens": 50, "max_total_tokens": 1000}
    )

    for tokens, expected_status in (
        (400, "idle"),
        (600, "idle"),
        (1, "budget_exceeded"),
    ):
        mgr.start_tick(agent["id"])
        result = AgentResult(content="done", metadata={"tokens_used": tokens})
        executor._finalize_tick(agent["id"], result, error=None, duration=1.0)
        assert mgr.get_agent(agent["id"])["status"] == expected_status

    events = [e for e in bus.history if e.event_type == EventType.AGENT_BUDGET_EXCEEDED]
    assert len(events) == 1
    assert events[0].data["total_tokens"] == 1001
    assert events[0].data["max_tokens"] == 1000
    mgr.close()


# ---------------------------------------------------------------------------
# Cost limit with the cost coming from the engine, as it does in production
# ---------------------------------------------------------------------------


def _script(harness, *responses):
    harness.engine._responses = list(responses)
    harness.engine._call_count = 0


def test_engine_cost_stops_the_agent_and_the_scheduler(scenario_harness):
    """``cost_usd`` from the engine counts toward ``max_cost`` across ticks."""
    h = scenario_harness
    _script(h, {"content": "Report.", "cost_usd": 0.3})
    aid = h.manager.create_agent(
        "paid",
        config={"max_cost": 0.5, "schedule_type": "interval", "schedule_value": 60},
    )["id"]
    h.scheduler.register_agent(aid)

    def fire():
        h.scheduler._agents[aid]["next_fire"] = 0
        h.scheduler._check_due_agents()
        return h.manager.get_agent(aid)

    first = fire()
    assert first["total_cost"] == pytest.approx(0.3)
    assert first["status"] == "idle"

    second = fire()
    assert second["total_cost"] == pytest.approx(0.6)
    assert second["status"] == "budget_exceeded"

    third = fire()
    assert third["total_runs"] == 2
    assert h.engine.call_count == 2


def test_cost_covers_every_call_of_a_run(scenario_harness):
    """Agent turns and engine calls made by tools are all counted."""
    from openjarvis.agents.orchestrator import OrchestratorAgent
    from openjarvis.core.registry import AgentRegistry, ToolRegistry
    from openjarvis.tools.llm_tool import LLMTool

    if not AgentRegistry.contains("orchestrator"):
        AgentRegistry.register("orchestrator")(OrchestratorAgent)
    if not ToolRegistry.contains("llm"):
        ToolRegistry.register("llm")(LLMTool)

    h = scenario_harness
    _script(
        h,
        {
            "content": "",
            "tool_calls": [
                {"id": "1", "name": "llm", "arguments": '{"prompt": "Summarize."}'}
            ],
            "cost_usd": 0.1,
        },
        {"content": "Summary.", "cost_usd": 0.02},
        {"content": "Done.", "cost_usd": 0.1},
    )
    aid = h.manager.create_agent(
        "tool-user", agent_type="orchestrator", config={"tools": ["llm"]}
    )["id"]

    h.executor.execute_tick(aid)

    assert h.engine.call_count == 3
    assert h.manager.get_agent(aid)["total_cost"] == pytest.approx(0.22)


def test_cost_includes_the_retry_of_an_empty_answer(scenario_harness):
    h = scenario_harness
    _script(
        h,
        {"content": "", "cost_usd": 0.1},
        {"content": "Answer.", "cost_usd": 0.1},
    )
    aid = h.manager.create_agent("quiet")["id"]

    h.executor.execute_tick(aid)

    assert h.manager.get_agent(aid)["total_cost"] == pytest.approx(0.2)


@pytest.mark.parametrize(
    ("max_cost", "expected_status"), [(0.5, "budget_exceeded"), (5.0, "error")]
)
def test_failed_run_spends_the_budget(
    scenario_harness, monkeypatch, max_cost, expected_status
):
    """Every attempt that paid for a call before failing is counted."""
    from openjarvis.agents.simple import SimpleAgent
    from openjarvis.core.registry import AgentRegistry

    class PaysThenFails(SimpleAgent):
        def run(self, input, context=None, **kwargs):
            super().run(input, context, **kwargs)
            raise ConnectionError("connection reset")

    AgentRegistry.register("pays_then_fails")(PaysThenFails)
    monkeypatch.setattr("openjarvis.agents.executor.retry_delay", lambda attempt: 0)
    h = scenario_harness
    _script(h, {"content": "Partial.", "cost_usd": 0.2})
    aid = h.manager.create_agent(
        "flaky", agent_type="pays_then_fails", config={"max_cost": max_cost}
    )["id"]

    h.executor.execute_tick(aid)

    updated = h.manager.get_agent(aid)
    assert h.engine.call_count == 3
    assert updated["total_cost"] == pytest.approx(0.6)
    assert updated["status"] == expected_status
    assert updated["summary_memory"].startswith("ERROR: ")


@pytest.mark.parametrize("key", ["cost", "cost_usd"])
def test_cost_reported_by_the_agent_is_not_counted_twice(scenario_harness, key):
    from openjarvis.agents.simple import SimpleAgent
    from openjarvis.core.registry import AgentRegistry

    class PricesItself(SimpleAgent):
        def run(self, input, context=None, **kwargs):
            result = super().run(input, context, **kwargs)
            result.metadata[key] = 0.25
            return result

    AgentRegistry.register("prices_itself")(PricesItself)
    h = scenario_harness
    _script(h, {"content": "Done.", "cost_usd": 0.2})
    aid = h.manager.create_agent("self-priced", agent_type="prices_itself")["id"]

    h.executor.execute_tick(aid)

    assert h.manager.get_agent(aid)["total_cost"] == pytest.approx(0.25)


def test_limit_saved_as_budget_by_the_web_wizard_is_enforced(scenario_harness):
    h = scenario_harness
    _script(h, {"content": "Report.", "cost_usd": 0.3})
    aid = h.manager.create_agent("from-wizard", config={"budget": 0.2})["id"]
    assert h.manager.get_agent(aid)["config"]["max_cost"] == 0.2

    h.executor.execute_tick(aid)

    assert h.manager.get_agent(aid)["status"] == "budget_exceeded"


@pytest.mark.parametrize("max_cost", [0, 1.0])
def test_explicit_max_cost_wins_over_an_old_budget(tmp_path, max_cost):
    mgr = AgentManager(str(tmp_path / "test.db"))
    agent = mgr.create_agent("edited", config={"budget": 0.2, "max_cost": max_cost})

    assert mgr.get_agent(agent["id"])["config"]["max_cost"] == max_cost
    mgr.close()
