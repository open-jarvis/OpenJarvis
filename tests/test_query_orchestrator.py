"""Isolated QueryOrchestrator tests using a minimal fake system."""

from __future__ import annotations

import json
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
    @pytest.mark.parametrize(
        "query",
        [
            "מה דולק?",
            "מה דואלק?",
            "איזה מכשירים פועלים עכשיו?",
            "תבדוק אם נשאר משהו פועל.",
            "מה מצב התאורה?",
            "המזגן עדיין עובד?",
            "/status",
            "/lights",
            "/climate",
            "/security",
            "/home",
            "תן סיכום קצר בעברית של מצב הבית החכם",
            "status of the smart home",
            "What devices are currently on?",
            "Is the air conditioner still running?",
        ],
    )
    def test_natural_ha_read_variants_are_detected(self, query):
        from openjarvis.smart_home.policy import looks_like_homeassistant_read

        assert looks_like_homeassistant_read(query) is True

    @pytest.mark.parametrize(
        "query",
        [
            "good morning",
            "tell me a joke",
            "what is 2 plus 2?",
            "מה השעה?",
            "לא מובן",
            "מה זה 2 ועוד 2?",
            "?",
            ".",
            "הדלק את האור בסלון",
            "turn off the living room light",
        ],
    )
    def test_general_chat_not_detected_as_ha_read(self, query):
        from openjarvis.smart_home.policy import looks_like_homeassistant_read

        assert looks_like_homeassistant_read(query) is False

    def test_follow_up_that_is_general_chat_is_not_ha_read(self):
        from openjarvis.smart_home.policy import looks_like_homeassistant_follow_up

        prior = [
            Message(role=Role.ASSISTANT, content="כרגע דולק: Garage Light"),
        ]
        assert (
            looks_like_homeassistant_follow_up("מה השעה?", prior)
            is False
        )
        assert looks_like_homeassistant_follow_up("ומה בסלון?", prior) is True
        assert (
            looks_like_homeassistant_follow_up("מה לגבי האור שם?", prior)
            is True
        )
        assert (
            looks_like_homeassistant_follow_up(
                "what about the living room?",
                prior,
            )
            is True
        )
        assert looks_like_homeassistant_follow_up("?", prior) is False
        assert looks_like_homeassistant_follow_up(".", prior) is False
        assert looks_like_homeassistant_follow_up("לא מובן", prior) is False
        assert (
            looks_like_homeassistant_follow_up("ומה בקשת השמש?", prior)
            is False
        )
        assert (
            looks_like_homeassistant_follow_up(
                "ומה בסלון?",
                [Message(role=Role.ASSISTANT, content="Hello!")],
            )
            is False
        )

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

    def test_exact_entity_read_receives_shared_deadline(self):
        engine = _FakeEngine({"content": "stale model answer"})
        captured: Dict[str, Any] = {}

        class _FakeReadProxy:
            spec = SimpleNamespace(name="ha_call_read_tool")

            def execute(self, **params):
                return ToolResult(
                    tool_name="ha_call_read_tool",
                    success=True,
                    content=(
                        '{"data":{"entity_id":"light.khnyvn_garage_light",'
                        '"state":"off","friendly_name":"Garage Light"}}'
                    ),
                )

        class _DeadlineExecutor:
            def execute(self, call, timeout_override=None):
                captured["call"] = call
                captured["timeout_override"] = timeout_override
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
        system.tool_executor = _DeadlineExecutor()

        result = QueryOrchestrator(system).ask(
            "מה מצב light.khnyvn_garage_light?",
            context=False,
            timeout=5.0,
        )

        assert engine.calls == []
        assert captured["call"].name == "ha_call_read_tool"
        override = captured["timeout_override"]
        assert override is not None
        assert 0 < override <= 5.0
        assert result["engine"] == "home_assistant"

    def test_general_hebrew_on_devices_bypass_llm(self):
        engine = _FakeEngine({"content": "stale model answer"})
        calls: List[Dict[str, Any]] = []

        class _FakeSearchProxy:
            spec = SimpleNamespace(name="ha_search")

            def execute(self, **params):
                calls.append(params)
                domain = str(params.get("domain_filter") or "")
                if domain == "light":
                    entities = [
                        {
                            "entity_id": "light.khnyvn_garage_light",
                            "friendly_name": "Garage Light",
                            "domain": "light",
                            "state": "off",
                        }
                    ]
                elif domain == "climate":
                    entities = [
                        {
                            "entity_id": "climate.midea_3",
                            "friendly_name": "סלון",
                            "domain": "climate",
                            "state": "heat",
                        }
                    ]
                elif domain == "switch":
                    entities = [
                        {
                            "entity_id": "switch.garage_microphone",
                            "friendly_name": "Garage Microphone",
                            "domain": "switch",
                            "state": "on",
                        }
                    ]
                else:
                    entities = []
                return ToolResult(
                    tool_name="ha_search",
                    success=True,
                    content=json.dumps(
                        {"success": True, "entities": entities},
                        ensure_ascii=False,
                    ),
                )

        system = _FakeSystem(
            engine=engine,
            agent_name="none",
            tools=[_FakeSearchProxy()],
        )
        result = QueryOrchestrator(system).ask(
            "מה דולק?",
            context=False,
        )

        assert engine.calls == []
        assert calls
        assert "סלון" in result["content"] or "Garage Microphone" in result["content"]
        assert "לא נמצאו" not in result["content"]
        assert result["engine"] == "home_assistant"

        def test_temperature_query_reads_live_current_and_target_attributes(self):
            engine = _FakeEngine({"content": "stale model temperature"})
            calls: Dict[str, Any] = {}

            class _SearchProxy:
                spec = SimpleNamespace(name="ha_search")

                def execute(self, **params):
                    return ToolResult(
                        tool_name="ha_search",
                        success=True,
                        content=json.dumps(
                            {
                                "success": True,
                                "entities": [
                                    {
                                        "entity_id": "climate.midea_3",
                                        "friendly_name": "סלון",
                                        "domain": "climate",
                                        "state": "heat",
                                        "area": "סלון",
                                    }
                                ],
                            },
                            ensure_ascii=False,
                        ),
                    )

            class _ReadProxy:
                spec = SimpleNamespace(name="ha_call_read_tool")

                def execute(self, **params):
                    calls.update(params)
                    return ToolResult(
                        tool_name="ha_call_read_tool",
                        success=True,
                        content=json.dumps(
                            {
                                "data": {
                                    "entity_id": "climate.midea_3",
                                    "state": "heat",
                                    "attributes": {
                                        "friendly_name": "סלון",
                                        "temperature_unit": "°C",
                                        "current_temperature": 28,
                                        "temperature": 27,
                                    },
                                }
                            },
                            ensure_ascii=False,
                        ),
                    )

            system = _FakeSystem(
                engine=engine,
                agent_name="none",
                tools=[_SearchProxy(), _ReadProxy()],
            )
            result = QueryOrchestrator(system).ask(
                "מה הטמפרטורה בסלון?",
                context=False,
            )

            assert engine.calls == []
            assert "סלון" in result["content"]
            assert "28°C" in result["content"]
            assert "27°C" in result["content"]
            assert "heat" in result["content"]
            assert calls == {
                "name": "ha_get_state",
                "arguments": {"entity_id": "climate.midea_3"},
            }
            assert result["engine"] == "home_assistant"

        def test_general_english_devices_bypass_llm(self):
            engine = _FakeEngine({"content": "stale model answer"})

            class _FakeSearchProxy:
                spec = SimpleNamespace(name="ha_search")

                def execute(self, **params):
                    domain = str(params.get("domain_filter") or "")
                    if domain == "switch":
                        entities = [
                            {
                                "entity_id": "switch.garage_microphone",
                                "friendly_name": "Garage Microphone",
                                "domain": "switch",
                                "state": "on",
                            }
                        ]
                    else:
                        entities = []
                    return ToolResult(
                        tool_name="ha_search",
                        success=True,
                        content=json.dumps(
                            {"success": True, "entities": entities},
                            ensure_ascii=False,
                        ),
                    )

            system = _FakeSystem(
                engine=engine,
                agent_name="none",
                tools=[_FakeSearchProxy()],
            )
            result = QueryOrchestrator(system).ask(
                "What devices are currently on?",
                context=False,
            )

            assert engine.calls == []
            assert "Garage Microphone" in result["content"]
            assert result["engine"] == "home_assistant"

    def test_follow_up_room_context_uses_ha_live_search(self):
        engine = _FakeEngine({"content": "stale model answer"})

        class _FakeSearchProxy:
            spec = SimpleNamespace(name="ha_search")

            def execute(self, **params):
                domain = str(params.get("domain_filter") or "")
                entities = (
                    [
                        {
                            "entity_id": "climate.midea_3",
                            "friendly_name": "סלון",
                            "domain": "climate",
                            "state": "heat",
                        }
                    ]
                    if domain == "climate"
                    else []
                )
                return ToolResult(
                    tool_name="ha_search",
                    success=True,
                    content=json.dumps(
                        {"success": True, "entities": entities},
                        ensure_ascii=False,
                    ),
                )

        system = _FakeSystem(
            engine=engine,
            agent_name="none",
            tools=[_FakeSearchProxy()],
        )
        result = QueryOrchestrator(system).ask(
            "ומה בסלון?",
            context=False,
            prior_messages=[
                Message(role=Role.USER, content="מה מצב המזגן?"),
                Message(role=Role.ASSISTANT, content="המזגן בסלון פועל."),
            ],
        )

        assert engine.calls == []
        assert "סלון" in result["content"]
        assert "חימום" in result["content"]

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


def test_active_summary_is_grouped_capped_and_flags_unavailable():
    from openjarvis.smart_home.policy import format_homeassistant_active_summary

    active = [
        {"entity_id": "light.a", "friendly_name": "מנורה", "state": "on"},
        {"entity_id": "climate.b", "friendly_name": "סלון", "state": "heat"},
        *[
            {"entity_id": f"switch.s{i}", "friendly_name": f"מתג {i}", "state": "on"}
            for i in range(11)
        ],
    ]
    unavailable = [{"entity_id": "switch.x", "friendly_name": "שבור"}]

    text = format_homeassistant_active_summary(active, unavailable, hebrew=True)

    assert "תאורה (1): מנורה" in text
    assert "סלון (חימום)" in text
    assert "מתגים ושקעים (11)" in text
    assert "ועוד 3" in text
    assert "לא ניתן לאמת כרגע: שבור" in text
    assert "None" not in text
    empty = format_homeassistant_active_summary([], [], hebrew=False)
    assert empty == "No active or on devices were found."


def test_config_switches_without_area_are_dropped_but_appliances_kept():
    from openjarvis.smart_home.policy import (
        filter_homeassistant_appliances,
        homeassistant_entity_in_room,
    )

    entities = [
        {"entity_id": "switch.cam_mic", "friendly_name": "Mic", "area": None},
        {"entity_id": "switch.strip", "friendly_name": "פס לד", "area": "סלון"},
        {"entity_id": "light.x", "friendly_name": "מנורה", "area": None},
        {"entity_id": "switch.unknown_area", "friendly_name": "Plug"},
    ]

    kept = [e["entity_id"] for e in filter_homeassistant_appliances(entities)]

    assert kept == ["switch.strip", "light.x", "switch.unknown_area"]
    assert homeassistant_entity_in_room(entities[1], "סלון") is True
    assert homeassistant_entity_in_room(entities[0], "סלון") is False


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        (
            "בדוק ודווח בעברית קצרה מהם מצבי הנורות והמפסקים הדומיננטיים בבית.",
            ("light", "switch"),
        ),
        (
            "בדוק ודווח בעברית קצרה את מצבי המזגנים והטמפרטורות הזמינות בבית.",
            ("climate",),
        ),
        (
            "בדוק ודווח בעברית קצרה את מצב אזעקת הבית, מנעולים, דלתות וחיישני תנועה.",
            ("alarm_control_panel", "lock", "binary_sensor", "sensor", "camera"),
        ),
    ],
)
def test_smart_home_command_prompts_select_live_domains(prompt, expected):
    from openjarvis.smart_home.policy import (
        infer_homeassistant_read_domains,
        looks_like_homeassistant_read,
    )

    assert looks_like_homeassistant_read(prompt) is True
    domains = infer_homeassistant_read_domains(prompt)
    assert all(domain in domains for domain in expected)


def test_status_synthetic_prompt_reads_live_home_assistant_domains():
    from openjarvis.smart_home.policy import (
        infer_homeassistant_read_domains,
        looks_like_homeassistant_read,
    )

    status_prompt = (
        "תן סיכום קצר בעברית של מצב הבית החכם: תאורה, מזגנים, "
        "אזעקה וחיישנים חשובים."
    )

    assert looks_like_homeassistant_read(status_prompt) is True
    domains = infer_homeassistant_read_domains(status_prompt)
    assert "light" in domains
    assert "switch" in domains
    assert "climate" in domains
    assert "media_player" in domains


def test_status_synthetic_prompt_bypasses_model_and_filters_config_switches():
    engine = _FakeEngine({"content": "stale model status"})

    class _StatusSearchProxy:
        spec = SimpleNamespace(name="ha_search")

        def execute(self, **params):
            domain = str(params.get("domain_filter") or "")
            if domain == "climate":
                entities = [{
                    "entity_id": "climate.living",
                    "friendly_name": "סלון",
                    "domain": "climate",
                    "state": "heat",
                    "area": "סלון",
                }]
            elif domain == "media_player":
                entities = [{
                    "entity_id": "media_player.tv",
                    "friendly_name": "טלוויזיה",
                    "domain": "media_player",
                    "state": "off",
                    "area": "סלון",
                }]
            elif domain == "switch":
                entities = [{
                    "entity_id": "switch.real",
                    "friendly_name": "פס לד",
                    "domain": "switch",
                    "state": "on",
                    "area": "סלון",
                }, {
                    "entity_id": "switch.camera_setting",
                    "friendly_name": "Garage Camera setting",
                    "domain": "switch",
                    "state": "on",
                    "area": None,
                }]
            else:
                entities = []
            return ToolResult(
                tool_name="ha_search",
                success=True,
                content=json.dumps(
                    {"success": True, "entities": entities},
                    ensure_ascii=False,
                ),
            )

    system = _FakeSystem(
        engine=engine,
        agent_name="none",
        tools=[_StatusSearchProxy()],
    )
    result = QueryOrchestrator(system).ask(
        "תן סיכום קצר בעברית של מצב הבית החכם: תאורה, מזגנים.",
        context=False,
    )

    assert engine.calls == []
    assert "סלון" in result["content"]
    assert "טלוויזיה" in result["content"]
    assert "פס לד" in result["content"]
    assert "Garage Camera setting" not in result["content"]


def test_temperature_query_is_detected_and_climate_domains_only():
    from openjarvis.smart_home.policy import (
        infer_homeassistant_read_domains,
        is_temperature_query,
    )

    assert is_temperature_query("מה הטמפרטורה בסלון?")
    assert is_temperature_query("What is the temperature in the living room?")
    assert is_temperature_query("כמה מעלות בממד?")
    assert not is_temperature_query("מה דולק?")
    assert infer_homeassistant_read_domains("מה הטמפרטורה בבבית") == ("climate",)


def test_climate_temperature_summary_uses_live_attributes():
    from openjarvis.smart_home.policy import format_climate_temperature_summary

    payload = {
        "data": {
            "entity_id": "climate.midea_3",
            "state": "heat",
            "attributes": {
                "friendly_name": "סלון",
                "temperature_unit": "°C",
                "current_temperature": 28,
                "temperature": 27,
            },
        }
    }
    text = format_climate_temperature_summary(
        [{
            "entity_id": "climate.midea_3",
            "friendly_name": "סלון",
            "domain": "climate",
            "state": "heat",
        }],
        {"climate.midea_3": payload},
        hebrew=True,
    )

    assert "סלון" in text
    assert "28°C" in text
    assert "27°C" in text
    assert "heat" in text


def test_tv_that_is_off_is_still_listed_with_its_state():
    from openjarvis.smart_home.policy import (
        format_homeassistant_active_summary,
        idle_homeassistant_media,
    )

    tv = {
        "entity_id": "media_player.tv",
        "friendly_name": "טלוויזיה",
        "state": "off",
    }
    light = {"entity_id": "light.a", "friendly_name": "מנורה", "state": "off"}

    idle = idle_homeassistant_media([tv, light])
    only_tv = format_homeassistant_active_summary([], [], hebrew=True, idle_media=idle)
    with_active = format_homeassistant_active_summary(
        [{"entity_id": "light.b", "friendly_name": "ספוט", "state": "on"}],
        [],
        hebrew=True,
        idle_media=idle,
    )

    assert idle == [tv]
    assert "טלוויזיה (כבוי)" in only_tv
    assert "לא נמצאו מכשירים דולקים" in only_tv
    assert "ספוט" in with_active and "טלוויזיה (כבוי)" in with_active
