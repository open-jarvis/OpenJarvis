"""Isolated QueryOrchestrator tests using a minimal fake system."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import pytest

from openjarvis.agents._stubs import AgentResult
from openjarvis.core.config import JarvisConfig
from openjarvis.core.events import EventBus
from openjarvis.core.types import Message, Role, ToolResult
from openjarvis.system import QueryOrchestrator


class _FakeEngine:
    def __init__(self, reply: Dict[str, Any]) -> None:
        self._reply = reply
        self.calls: List[Dict[str, Any]] = []

    def generate(self, messages, *, model, temperature, max_tokens, **_):
        self.calls.append(
            {
                "messages": list(messages),
                "model": model,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
        )
        return self._reply

    def list_models(self):
        return []


@dataclass
class _FakeSystem:
    """Minimum surface QueryOrchestrator reads — no subsystems wired."""

    config: JarvisConfig = field(default_factory=JarvisConfig)
    bus: EventBus = field(default_factory=EventBus)
    engine: Any = None
    engine_key: str = "fake"
    model: str = "fake-model"
    agent_name: str = ""
    tools: List[Any] = field(default_factory=list)
    memory_backend: Optional[Any] = None
    capability_policy: Optional[Any] = None
    session_store: Optional[Any] = None
    trace_store: Optional[Any] = None
    trace_collector: Optional[Any] = None
    _skill_few_shot_examples: Optional[List[str]] = None


class TestHomeAssistantReadRouting:
    def test_exact_entity_state_bypasses_llm(self):
        engine = _FakeEngine({"content": "stale model answer"})
        calls: Dict[str, Any] = {}

        class _FakeReadProxy:
            spec = SimpleNamespace(name="ha_call_read_tool")

            def execute(self, **params):
                calls.update(params)
                return ToolResult(
                    tool_name="ha_call_read_tool",
                    success=True,
                    content=(
                        '{"data":{"entity_id":"light.khnyvn_garage_light",'
                        '"state":"off","friendly_name":"Garage Light"}}'
                    ),
                )

        system = _FakeSystem(
            engine=engine,
            agent_name="none",
            tools=[_FakeReadProxy()],
        )
        result = QueryOrchestrator(system).ask(
            "מה מצב light.khnyvn_garage_light?",
            context=False,
        )

        assert engine.calls == []
        assert calls == {
            "name": "ha_get_state",
            "arguments": {"entity_id": "light.khnyvn_garage_light"},
        }
        assert "off" in result["content"]
        assert result["engine"] == "home_assistant"
        assert result["tool_results"][0]["success"] is True

    def test_exact_read_rejects_wrong_state_for_entity_domain(self):
        engine = _FakeEngine({"content": "stale model answer"})

        class _FakeReadProxy:
            spec = SimpleNamespace(name="ha_call_read_tool")

            def execute(self, **params):
                return ToolResult(
                    tool_name="ha_call_read_tool",
                    success=True,
                    content=(
                        '{"data":{"entity_id":"lock.front_door","state":"garbage"}}'
                    ),
                )

        system = _FakeSystem(
            engine=engine,
            agent_name="none",
            tools=[_FakeReadProxy()],
        )
        result = QueryOrchestrator(system).ask(
            "מה מצב lock.front_door?",
            context=False,
        )

        assert engine.calls == []
        assert "מצב מאומת" in result["content"]
        assert result["tool_results"][0]["success"] is False

    def test_context_wrapper_does_not_retrigger_previous_entity_read(self):
        engine = _FakeEngine({"content": "answer to the current question"})
        calls: Dict[str, Any] = {}

        class _FakeReadProxy:
            spec = SimpleNamespace(name="ha_call_read_tool")

            def execute(self, **params):
                calls.update(params)
                return ToolResult(
                    tool_name="ha_call_read_tool",
                    success=True,
                    content='{"data":{"state":"off"}}',
                )

        system = _FakeSystem(
            engine=engine,
            agent_name="none",
            tools=[_FakeReadProxy()],
        )
        wrapped = (
            "Previous conversation:\n"
            "assistant: המצב הנוכחי של **switch.mtbkh_channel_1_switch** "
            "הוא **off**.\n\n"
            "Current message: מה זה השדה הזה"
        )
        result = QueryOrchestrator(system).ask(wrapped, context=False)

        assert calls == {}
        assert len(engine.calls) == 1
        assert result["content"] == "answer to the current question"


class TestAskDirectEngineMode:
    def test_direct_engine_returns_content(self):
        engine = _FakeEngine({"content": "hi there", "usage": {"tokens": 4}})
        system = _FakeSystem(engine=engine)
        orchestrator = QueryOrchestrator(system)

        result = orchestrator.ask("hello", context=False)

        assert result["content"] == "hi there"
        assert result["usage"] == {"tokens": 4}
        assert result["model"] == "fake-model"
        assert result["engine"] == "fake"

    def test_direct_engine_receives_prior_messages(self):
        engine = _FakeEngine({"content": "follow-up answer"})
        system = _FakeSystem(engine=engine)
        orchestrator = QueryOrchestrator(system)

        result = orchestrator.ask(
            "follow-up question",
            context=False,
            prior_messages=[
                Message(role=Role.USER, content="first question"),
                Message(role=Role.ASSISTANT, content="first answer"),
            ],
        )

        assert result["content"] == "follow-up answer"
        messages = engine.calls[0]["messages"]
        assert [message.role for message in messages] == [
            Role.USER,
            Role.ASSISTANT,
            Role.USER,
        ]
        assert [message.content for message in messages] == [
            "first question",
            "first answer",
            "follow-up question",
        ]

    def test_forwards_temperature_and_max_tokens(self):
        engine = _FakeEngine({"content": ""})
        system = _FakeSystem(engine=engine)
        orchestrator = QueryOrchestrator(system)

        orchestrator.ask("q", context=False, temperature=0.9, max_tokens=128)

        assert engine.calls[0]["temperature"] == 0.9
        assert engine.calls[0]["max_tokens"] == 128

    def test_uses_config_defaults_when_omitted(self):
        engine = _FakeEngine({"content": ""})
        config = JarvisConfig()
        config.intelligence.temperature = 0.42
        config.intelligence.max_tokens = 77
        system = _FakeSystem(config=config, engine=engine)
        orchestrator = QueryOrchestrator(system)

        orchestrator.ask("q", context=False)

        assert engine.calls[0]["temperature"] == 0.42
        assert engine.calls[0]["max_tokens"] == 77


class TestAskAgentRouting:
    def test_agent_none_stays_on_engine(self):
        engine = _FakeEngine({"content": "engine path"})
        system = _FakeSystem(engine=engine, agent_name="none")
        orchestrator = QueryOrchestrator(system)

        result = orchestrator.ask("plain question", context=False)

        assert result["content"] == "engine path"
        assert len(engine.calls) == 1

    def test_unknown_agent_returns_error_dict(self):
        engine = _FakeEngine({"content": ""})
        system = _FakeSystem(engine=engine, agent_name="does_not_exist")
        orchestrator = QueryOrchestrator(system)

        result = orchestrator.ask("q", context=False)

        assert result.get("error") is True
        assert "does_not_exist" in result["content"]


class TestDetectAgentIntent:
    @pytest.mark.parametrize(
        "query",
        [
            "good morning",
            "morning digest please",
            "can you run the daily briefing",
            "morning briefing time",
        ],
    )
    def test_morning_digest_triggers(self, query):
        from openjarvis.core.registry import AgentRegistry

        # Register a stub so the intent check returns the name.
        try:
            AgentRegistry.get("morning_digest")
            registered = True
        except KeyError:
            registered = False

        system = _FakeSystem()
        orchestrator = QueryOrchestrator(system)
        detected = orchestrator._detect_agent_intent(query)

        if registered:
            assert detected == "morning_digest"
        else:
            assert detected is None

    def test_plain_query_returns_none(self):
        system = _FakeSystem()
        orchestrator = QueryOrchestrator(system)
        assert orchestrator._detect_agent_intent("what's the weather") is None


class TestRunAgentPersonaWiring:
    @staticmethod
    def _run(
        system_prompt: Optional[str], configured_prompt: str = ""
    ) -> Dict[str, Any]:
        seen: Dict[str, Any] = {}

        class _Agent:
            mode = "function_calling"

            def __init__(
                self, engine, model, *, prompt_builder=None, system_prompt=None, **_
            ):
                seen["prompt_builder"] = prompt_builder
                seen["system_prompt"] = system_prompt

            def run(self, *_, **__):
                return AgentResult(content="hi", turns=1)

        system = _FakeSystem()
        system.config.agent.system_prompt = configured_prompt
        orch = QueryOrchestrator(system)
        with patch("openjarvis.core.registry.AgentRegistry.get", return_value=_Agent):
            orch._run_agent(
                "hi",
                [Message(role=Role.USER, content="hi")],
                "orchestrator",
                None,
                0.7,
                1024,
                system_prompt=system_prompt,
            )
        return seen

    def test_channel_turn_gets_the_persona_prompt_builder(self):
        assert self._run(None)["prompt_builder"] is not None

    def test_explicit_system_prompt_is_not_replaced(self):
        seen = self._run("custom prompt", "configured prompt")
        assert seen["prompt_builder"] is None
        assert seen["system_prompt"] == "custom prompt"

    def test_configured_system_prompt_reaches_agent(self):
        seen = self._run(None, "Configured channel persona")
        assert seen["system_prompt"] == "Configured channel persona"
        assert seen["prompt_builder"] is None

    @pytest.mark.parametrize("configured_prompt", ["", " \t\n"])
    def test_blank_config_preserves_persona_builder(self, configured_prompt):
        seen = self._run(None, configured_prompt)
        assert seen["system_prompt"] is None
        assert seen["prompt_builder"] is not None

    def test_explicit_empty_prompt_overrides_config(self):
        seen = self._run("", "configured prompt")
        assert seen["system_prompt"] == ""
        assert seen["prompt_builder"] is None
