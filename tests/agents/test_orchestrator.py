"""Tests for the OrchestratorAgent."""

from __future__ import annotations

import json
import threading
import time
from unittest.mock import MagicMock

import pytest

from openjarvis.agents._stubs import AgentContext
from openjarvis.agents.orchestrator import OrchestratorAgent
from openjarvis.core.events import EventBus, EventType
from openjarvis.core.types import Conversation, Message, Role, ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec


class _AllowAllPolicy:
    """Router-only tests drive untagged ``ha_*`` stubs through the executor.

    The executor applies the process-wide Home Assistant policy to any tool
    *named* ``ha_*``, so without this the default policy would queue these
    writes for approval. Those tests check which device the router picks; the
    policy itself is covered by tests/security and tests/smart_home.
    """

    def evaluate(self, tool_name, arguments, requester_id):
        return True


@pytest.fixture
def router_only_policy():
    from openjarvis.smart_home.policy import set_active_policy

    set_active_policy(_AllowAllPolicy())
    yield
    set_active_policy(None)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _CalculatorStub(BaseTool):
    tool_id = "calculator"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="calculator",
            description="Math calculator.",
            parameters={
                "type": "object",
                "properties": {"expression": {"type": "string"}},
                "required": ["expression"],
            },
        )

    def execute(self, **params) -> ToolResult:
        expr = params.get("expression", "0")
        try:
            val = eval(expr)  # noqa: S307 — safe in tests
        except Exception as e:
            return ToolResult(tool_name="calculator", content=str(e), success=False)
        return ToolResult(tool_name="calculator", content=str(val), success=True)


class _ThinkStub(BaseTool):
    tool_id = "think"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="think",
            description="Thinking tool.",
            parameters={
                "type": "object",
                "properties": {"thought": {"type": "string"}},
            },
        )

    def execute(self, **params) -> ToolResult:
        return ToolResult(
            tool_name="think",
            content=params.get("thought", ""),
            success=True,
        )


class _HAReadProxyStub(BaseTool):
    tool_id = "ha_call_read_tool"

    def __init__(
        self,
        *,
        entity_id: str = "light.khnyvn_garage_light",
        state: str = "off",
    ) -> None:
        self.calls = []
        self.entity_id = entity_id
        self.state = state

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="ha_call_read_tool",
            description="Proxy read-only Home Assistant tools.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "arguments": {"type": "object"},
                },
                "required": ["name", "arguments"],
            },
        )

    def execute(self, **params) -> ToolResult:
        self.calls.append(params)
        return ToolResult(
            tool_name="ha_call_read_tool",
            content=(
                json.dumps(
                    {
                        "data": {
                            "entity_id": self.entity_id,
                            "state": self.state,
                            "friendly_name": "Garage Light",
                        }
                    },
                    ensure_ascii=False,
                )
            ),
            success=True,
        )


class _HASearchActionProxy(BaseTool):
    tool_id = "ha_search"

    def __init__(self, entities_by_domain):
        self.entities_by_domain = entities_by_domain
        self.calls = []

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="ha_search",
            description="Proxy live Home Assistant search.",
            parameters={"type": "object", "properties": {}},
        )

    def execute(self, **params) -> ToolResult:
        self.calls.append(params)
        domain = str(params.get("domain_filter") or "")
        entities = self.entities_by_domain.get(domain, [])
        return ToolResult(
            tool_name="ha_search",
            content=json.dumps(
                {"success": True, "entities": entities},
                ensure_ascii=False,
            ),
            success=True,
        )


class _HADynamicReadProxy(BaseTool):
    tool_id = "ha_call_read_tool"

    def __init__(self, states=None):
        self.states = states or {}
        self.calls = []

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="ha_call_read_tool",
            description="Proxy dynamic Home Assistant reads.",
            parameters={"type": "object", "properties": {}},
        )

    def execute(self, **params) -> ToolResult:
        self.calls.append(params)
        arguments = params.get("arguments")
        if not isinstance(arguments, dict):
            arguments = params
        entity_id = str(arguments.get("entity_id") or "").strip()
        state = self.states.get(entity_id, "off")
        return ToolResult(
            tool_name="ha_call_read_tool",
            content=json.dumps(
                {
                    "data": {
                        "entity_id": entity_id,
                        "state": state,
                    }
                },
                ensure_ascii=False,
            ),
            success=True,
        )


class _HAWriteProxyStub(BaseTool):
    tool_id = "ha_call_write_tool"

    def __init__(self) -> None:
        self.calls = []

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="ha_call_write_tool",
            description="Proxy Home Assistant write tools.",
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "arguments": {"type": "object"},
                },
                "required": ["name", "arguments"],
            },
        )

    def execute(self, **params) -> ToolResult:
        self.calls.append(params)
        arguments = params.get("arguments", {})
        state = "on" if arguments.get("service") == "turn_on" else "off"
        entity_id = str(arguments.get("entity_id", "")).strip()
        return ToolResult(
            tool_name="ha_call_write_tool",
            content=json.dumps(
                {
                    "entity_id": entity_id,
                    "verified_state": state,
                    "success": True,
                }
            ),
            success=True,
        )


def _make_engine_no_tools(content: str = "Final answer.") -> MagicMock:
    """Engine that never returns tool calls."""
    engine = MagicMock()
    engine.engine_id = "mock"
    engine.generate.return_value = {
        "content": content,
        "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
        "model": "test-model",
        "finish_reason": "stop",
    }
    return engine


def _make_engine_with_tool_call(
    tool_name: str = "calculator",
    arguments: str = '{"expression":"2+2"}',
    tool_call_id: str = "call_1",
    final_content: str = "The answer is 4.",
) -> MagicMock:
    """Engine that returns one tool call then a final answer."""
    engine = MagicMock()
    engine.engine_id = "mock"
    engine.generate.side_effect = [
        # First call: tool call
        {
            "content": "",
            "tool_calls": [
                {"id": tool_call_id, "name": tool_name, "arguments": arguments}
            ],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
            "model": "test-model",
            "finish_reason": "tool_calls",
        },
        # Second call: final answer
        {
            "content": final_content,
            "usage": {"prompt_tokens": 15, "completion_tokens": 5, "total_tokens": 20},
            "model": "test-model",
            "finish_reason": "stop",
        },
    ]
    return engine


def _make_engine_multi_tool() -> MagicMock:
    """Engine that calls multiple tools in one turn."""
    engine = MagicMock()
    engine.engine_id = "mock"
    engine.generate.side_effect = [
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "name": "calculator",
                    "arguments": '{"expression":"2+2"}',
                },
                {
                    "id": "call_2",
                    "name": "think",
                    "arguments": '{"thought":"thinking..."}',
                },
            ],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
            "model": "test-model",
            "finish_reason": "tool_calls",
        },
        {
            "content": "Done.",
            "usage": {"prompt_tokens": 20, "completion_tokens": 3, "total_tokens": 23},
            "model": "test-model",
            "finish_reason": "stop",
        },
    ]
    return engine


@pytest.fixture(autouse=True)
def _no_physical_settle_delay(monkeypatch):
    """Keep mock HA action tests fast; the settle delay has its own test."""
    import openjarvis.agents.orchestrator as orchestrator_module

    monkeypatch.setattr(orchestrator_module, "_HA_SETTLE_SECONDS", 0.0)


class _InvalidDecision:
    def __bool__(self):
        raise AssertionError("Governance decisions must not invoke truthiness")


class _HASequenceReadProxy(BaseTool):
    """Read proxy whose reported state changes over successive reads."""

    tool_id = "ha_call_read_tool"

    def __init__(self, entity_id: str, states: list[str]) -> None:
        self.entity_id = entity_id
        self.states = list(states)
        self.calls = []

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="ha_call_read_tool",
            description="Proxy sequenced Home Assistant reads.",
            parameters={"type": "object", "properties": {}},
        )

    def execute(self, **params) -> ToolResult:
        self.calls.append(params)
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return ToolResult(
            tool_name="ha_call_read_tool",
            content=json.dumps(
                {"data": {"entity_id": self.entity_id, "state": state}},
                ensure_ascii=False,
            ),
            success=True,
        )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestOrchestratorAgent:
    @pytest.fixture(autouse=True)
    def _no_settle_delay(self, monkeypatch):
        import openjarvis.agents.orchestrator as orchestrator_module

        monkeypatch.setattr(orchestrator_module, "_HA_SETTLE_SECONDS", 0.0)

    def test_off_retries_read_until_device_reports_off(self):
        engine = _make_engine_no_tools("stale model answer")
        search = _HASearchActionProxy(
            {
                "switch": [
                    {
                        "entity_id": "switch.smart_plug_socket",
                        "friendly_name": "פס לד מזנון",
                        "domain": "switch",
                        "state": "on",
                        "area": "סלון",
                    }
                ],
            }
        )
        write = _HAWriteProxyStub()
        read = _HASequenceReadProxy("switch.smart_plug_socket", ["on", "off"])
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[search, write, read],
        )

        result = agent.run("כבה את פס לד מזנון", context=AgentContext())

        assert result.content == "כיביתי את פס לד מזנון."
        assert len(read.calls) == 2
        engine.generate.assert_not_called()

    def test_off_reports_failure_when_device_stays_on(self):
        engine = _make_engine_no_tools("stale model answer")
        search = _HASearchActionProxy(
            {
                "switch": [
                    {
                        "entity_id": "switch.smart_plug_socket",
                        "friendly_name": "פס לד מזנון",
                        "domain": "switch",
                        "state": "on",
                        "area": "סלון",
                    }
                ],
            }
        )
        write = _HAWriteProxyStub()
        read = _HASequenceReadProxy("switch.smart_plug_socket", ["on"])
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[search, write, read],
        )

        result = agent.run("כבה את פס לד מזנון", context=AgentContext())

        assert "כיביתי" not in result.content
        assert "הפעולה לא הצליחה" in result.content
        assert len(read.calls) == 2

    def test_agent_id(self):
        engine = _make_engine_no_tools()
        agent = OrchestratorAgent(engine, "test-model")
        assert agent.agent_id == "orchestrator"

    def test_context_wrapper_does_not_retrigger_previous_entity_read(self):
        engine = _make_engine_no_tools("Answer to the current question.")
        ha_tool = _HAReadProxyStub()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[ha_tool],
        )
        wrapped = (
            "Previous conversation:\n"
            "assistant: המצב הנוכחי של "
            "**switch.mtbkh_channel_1_switch** הוא **off**.\n\n"
            "Current message: מה זה השדה הזה"
        )

        result = agent.run(wrapped, context=AgentContext())

        assert result.content == "Answer to the current question."
        assert ha_tool.calls == []
        engine.generate.assert_called_once()

    def test_explicit_ha_state_read_bypasses_engine(self):
        engine = _make_engine_no_tools("This stale model answer must not be used")
        ha_tool = _HAReadProxyStub()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[ha_tool],
        )

        result = agent.run(
            "מה מצב light.khnyvn_garage_light?",
            context=AgentContext(),
        )

        assert "off" in result.content
        assert result.metadata["home_assistant_read"] is True
        assert ha_tool.calls == [
            {
                "name": "ha_get_state",
                "arguments": {"entity_id": "light.khnyvn_garage_light"},
            }
        ]
        engine.generate.assert_not_called()

    def test_general_ha_live_state_read_bypasses_engine(self):
        engine = _make_engine_no_tools("This stale model answer must not be used")

        class _HASearchProxy(BaseTool):
            tool_id = "ha_search"

            @property
            def spec(self) -> ToolSpec:
                return ToolSpec(
                    name="ha_search",
                    description="Read live HA entity states",
                    parameters={"type": "object", "properties": {}},
                )

            def execute(self, **params) -> ToolResult:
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

        result = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_HASearchProxy()],
        ).run(
            "מה דולק?",
            context=AgentContext(),
        )

        assert "סלון" in result.content
        assert "חימום" in result.content
        assert result.metadata["home_assistant_read"] is True
        engine.generate.assert_not_called()

    def test_explicit_ha_read_requires_exact_returned_entity_id(self):
        engine = _make_engine_no_tools("stale")

        class _MismatchedReadProxy(BaseTool):
            tool_id = "ha_call_read_tool"

            @property
            def spec(self) -> ToolSpec:
                return ToolSpec(
                    name="ha_call_read_tool",
                    description="Mismatched read",
                    parameters={"type": "object", "properties": {}},
                )

            def execute(self, **params) -> ToolResult:
                return ToolResult(
                    tool_name="ha_call_read_tool",
                    content='{"data":{"entity_id":"light.other","state":"off"}}',
                    success=True,
                )

        result = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_MismatchedReadProxy()],
        ).run(
            "מה מצב light.khnyvn_garage_light?",
            context=AgentContext(),
        )
        assert "לא התקבל מזהה ישות מאומת" in result.content
        assert result.metadata["home_assistant_read"] is True

    def test_explicit_ha_action_without_verified_state_is_not_success(self):
        engine = _make_engine_no_tools("This stale model answer must not be used")

        class _UnverifiedWriteProxy(BaseTool):
            tool_id = "ha_call_write_tool"

            @property
            def spec(self) -> ToolSpec:
                return ToolSpec(
                    name="ha_call_write_tool",
                    description="Proxy Home Assistant write tools.",
                    parameters={
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "arguments": {"type": "object"},
                        },
                        "required": ["name", "arguments"],
                    },
                )

            def execute(self, **params) -> ToolResult:
                return ToolResult(
                    tool_name="ha_call_write_tool",
                    content='{"success":true}',
                    success=True,
                )

        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_UnverifiedWriteProxy()],
        )
        result = agent.run(
            "הדלק את light.khnyvn_garage_light",
            context=AgentContext(),
        )

        assert "לא אומת" in result.content or "לא הצלחתי לאמת" in result.content
        assert "הדלקתי" not in result.content
        engine.generate.assert_not_called()

    @pytest.mark.usefixtures("router_only_policy")
    @pytest.mark.parametrize(
        ("query", "entity_id", "friendly_name", "domain"),
        [
            (
                "כבה את הטלוויזיה",
                "media_player.tv",
                "טלוויזיה",
                "media_player",
            ),
            (
                "כבה את המזגן",
                "climate.ac",
                "מזגן",
                "climate",
            ),
        ],
    )
    def test_natural_tv_and_ac_off_bypass_engine(
        self,
        query,
        entity_id,
        friendly_name,
        domain,
    ):
        engine = _make_engine_no_tools("stale model answer")
        search = _HASearchActionProxy(
            {
                domain: [
                    {
                        "entity_id": entity_id,
                        "friendly_name": friendly_name,
                        "domain": domain,
                        "state": "on" if domain == "media_player" else "heat",
                        "area": "סלון",
                    }
                ],
            }
        )
        write = _HAWriteProxyStub()
        read = _HADynamicReadProxy({entity_id: "off"})
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[search, write, read],
        )

        result = agent.run(query, context=AgentContext())

        assert "כיביתי" in result.content
        assert friendly_name in result.content
        assert result.metadata["home_assistant_action"] is True
        assert write.calls
        assert read.calls
        engine.generate.assert_not_called()

    @pytest.mark.usefixtures("router_only_policy")
    def test_general_off_verifies_each_real_appliance(self):
        engine = _make_engine_no_tools("stale model answer")
        search = _HASearchActionProxy(
            {
                "climate": [
                    {
                        "entity_id": "climate.ac",
                        "friendly_name": "מזגן",
                        "domain": "climate",
                        "state": "heat",
                        "area": "סלון",
                    }
                ],
                "media_player": [
                    {
                        "entity_id": "media_player.tv",
                        "friendly_name": "טלוויזיה",
                        "domain": "media_player",
                        "state": "on",
                        "area": "סלון",
                    }
                ],
                "switch": [
                    {
                        "entity_id": "switch.strip",
                        "friendly_name": "פס לד",
                        "domain": "switch",
                        "state": "on",
                        "area": "סלון",
                    },
                    {
                        "entity_id": "switch.camera_setting",
                        "friendly_name": "Garage Camera setting",
                        "domain": "switch",
                        "state": "on",
                        "area": None,
                    },
                ],
            }
        )
        write = _HAWriteProxyStub()
        read = _HADynamicReadProxy(
            {
                "climate.ac": "off",
                "media_player.tv": "off",
                "switch.strip": "off",
            }
        )
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[search, write, read],
        )

        result = agent.run("כיבוי כללי", context=AgentContext())

        assert "כל המכשירים" in result.content
        assert "מזגן" in result.content
        assert "טלוויזיה" in result.content
        assert "פס לד" in result.content
        assert "Garage Camera setting" not in result.content
        turned_ids = {call["arguments"]["entity_id"] for call in write.calls}
        assert turned_ids == {
            "climate.ac",
            "media_player.tv",
            "switch.strip",
        }
        engine.generate.assert_not_called()

    @staticmethod
    def _strip_led_search():
        return _HASearchActionProxy(
            {
                "switch": [
                    {
                        "entity_id": "switch.smart_plug_socket",
                        "friendly_name": "פס לד מזנון",
                        "domain": "switch",
                        "state": "on",
                        "area": "סלון",
                    },
                    {
                        "entity_id": "switch.slvn_channel_1_switch",
                        "friendly_name": "פס לד",
                        "domain": "switch",
                        "state": "on",
                        "area": "סלון",
                    },
                ],
            }
        )

    def test_named_off_by_words_turns_off_unique_match(self):
        engine = _make_engine_no_tools("stale model answer")
        write = _HAWriteProxyStub()
        read = _HADynamicReadProxy({"switch.smart_plug_socket": "off"})
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[self._strip_led_search(), write, read],
        )

        result = agent.run(
            "תכבה את הלד מתחת למזנון",
            context=AgentContext(),
        )

        assert "כיביתי" in result.content
        assert "פס לד מזנון" in result.content
        assert [c["arguments"]["entity_id"] for c in write.calls] == [
            "switch.smart_plug_socket",
        ]
        engine.generate.assert_not_called()

    def test_named_off_ignores_sub_setting_of_same_device(self):
        engine = _make_engine_no_tools("stale model answer")
        search = _HASearchActionProxy(
            {
                "switch": [
                    {
                        "entity_id": "switch.smart_plug_socket",
                        "friendly_name": "פס לד מזנון",
                        "domain": "switch",
                        "state": "on",
                        "area": "סלון",
                    },
                    {
                        "entity_id": "switch.smart_plug_child_lock",
                        "friendly_name": "פס לד מזנון Child lock",
                        "domain": "switch",
                        "state": "off",
                        "area": "סלון",
                    },
                ],
            }
        )
        write = _HAWriteProxyStub()
        read = _HADynamicReadProxy({"switch.smart_plug_socket": "off"})
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[search, write, read],
        )

        result = agent.run(
            "תכבה את הלד מתחת למזנון",
            context=AgentContext(),
        )

        assert "פס לד מזנון" in result.content
        assert [c["arguments"]["entity_id"] for c in write.calls] == [
            "switch.smart_plug_socket",
        ]

    def test_named_off_waits_before_reading_back_state(self, monkeypatch):
        import openjarvis.agents.orchestrator as orchestrator_module

        monkeypatch.setattr(orchestrator_module, "_HA_SETTLE_SECONDS", 5.0)
        events: list[str] = []
        monkeypatch.setattr(
            orchestrator_module.time,
            "sleep",
            lambda seconds: events.append(f"sleep:{seconds}"),
        )

        class _OrderedRead(_HADynamicReadProxy):
            def execute(self, **params):
                events.append("read")
                return super().execute(**params)

        engine = _make_engine_no_tools("stale model answer")
        write = _HAWriteProxyStub()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[
                self._strip_led_search(),
                write,
                _OrderedRead({"switch.smart_plug_socket": "off"}),
            ],
        )

        result = agent.run("תכבה את הלד מתחת למזנון", context=AgentContext())

        assert "כיביתי" in result.content
        assert events == ["sleep:5.0", "read"]

    def test_named_off_with_ambiguous_words_asks_and_does_not_write(self):
        engine = _make_engine_no_tools("stale model answer")
        write = _HAWriteProxyStub()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[self._strip_led_search(), write],
        )

        result = agent.run("כבה את הלד", context=AgentContext())

        assert "ציין את השם המדויק" in result.content
        assert write.calls == []
        engine.generate.assert_not_called()

    def test_named_off_of_already_off_device_reports_it(self):
        engine = _make_engine_no_tools("stale model answer")
        search = _HASearchActionProxy(
            {
                "switch": [
                    {
                        "entity_id": "switch.smart_plug_socket",
                        "friendly_name": "פס לד מזנון",
                        "domain": "switch",
                        "state": "off",
                        "area": "סלון",
                    }
                ],
            }
        )
        write = _HAWriteProxyStub()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[search, write],
        )

        result = agent.run(
            "תכבה את הלד מתחת למזנון",
            context=AgentContext(),
        )

        assert result.content == "פס לד מזנון כבר כבוי."
        assert write.calls == []

    def test_ambiguous_light_off_requests_clarification(self):
        engine = _make_engine_no_tools("stale model answer")
        search = _HASearchActionProxy(
            {
                "light": [
                    {
                        "entity_id": "light.a",
                        "friendly_name": "אור חדר",
                        "domain": "light",
                        "state": "on",
                        "area": "סלון",
                    },
                    {
                        "entity_id": "light.b",
                        "friendly_name": "פס לד",
                        "domain": "light",
                        "state": "on",
                        "area": "סלון",
                    },
                ],
            }
        )
        write = _HAWriteProxyStub()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[search, write],
        )

        result = agent.run("כבה את האור בסלון", context=AgentContext())

        assert "כמה" in result.content
        assert "ציין" in result.content
        assert write.calls == []
        engine.generate.assert_not_called()

    def test_explicit_reversible_ha_action_bypasses_engine(self):
        engine = _make_engine_no_tools("This stale model answer must not be used")
        ha_tool = _HAWriteProxyStub()
        ha_read = _HAReadProxyStub(state="on")
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[ha_tool, ha_read],
        )

        result = agent.run(
            "הדלק את light.khnyvn_garage_light",
            context=AgentContext(),
        )

        assert "הדלקתי" in result.content
        assert result.metadata["home_assistant_action"] is True
        assert ha_tool.calls == [
            {
                "name": "ha_call_service",
                "arguments": {
                    "domain": "light",
                    "service": "turn_on",
                    "entity_id": "light.khnyvn_garage_light",
                    "wait": True,
                },
            }
        ]
        engine.generate.assert_not_called()

    def test_capability_policy_is_forwarded_to_tool_executor(self):
        policy = MagicMock()
        agent = OrchestratorAgent(
            _make_engine_no_tools(),
            "test-model",
            capability_policy=policy,
        )
        assert agent._executor._capability_policy is policy

    def test_no_tools_single_turn(self):
        engine = _make_engine_no_tools("Hello!")
        agent = OrchestratorAgent(engine, "test-model")
        result = agent.run("Hello")
        assert result.content == "Hello!"
        assert result.turns == 1
        assert result.tool_results == []

    def test_single_tool_call(self):
        engine = _make_engine_with_tool_call()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
        )
        result = agent.run("What is 2+2?")
        assert result.content == "The answer is 4."
        assert result.turns == 2
        assert len(result.tool_results) == 1
        assert result.tool_results[0].tool_name == "calculator"
        assert result.tool_results[0].content == "4"

    def test_function_calling_tool_receives_remaining_deadline(self):
        engine = _make_engine_with_tool_call()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
        )
        wrapped_execute = MagicMock(wraps=agent._executor.execute)
        agent._executor.execute = wrapped_execute

        result = agent.run("What is 2+2?", timeout=5.0)

        assert result.content == "The answer is 4."
        assert wrapped_execute.call_count >= 1
        for call in wrapped_execute.call_args_list:
            override = call.kwargs.get("timeout_override")
            assert override is not None
            assert 0 < override <= 5.0

    def test_parallel_tools_receive_remaining_deadline(self):
        engine = _make_engine_multi_tool()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub(), _ThinkStub()],
            parallel_tools=True,
        )
        wrapped_execute = MagicMock(wraps=agent._executor.execute)
        agent._executor.execute = wrapped_execute

        result = agent.run("Think and calculate.", timeout=5.0)

        assert result.content == "Done."
        assert wrapped_execute.call_count == 2
        for call in wrapped_execute.call_args_list:
            override = call.kwargs.get("timeout_override")
            assert override is not None
            assert 0 < override <= 5.0

    def test_multiple_tool_calls_same_turn(self):
        engine = _make_engine_multi_tool()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub(), _ThinkStub()],
        )
        result = agent.run("Think and calculate.")
        assert result.content == "Done."
        assert result.turns == 2
        assert len(result.tool_results) == 2

    def test_with_context_conversation(self):
        engine = _make_engine_no_tools()
        agent = OrchestratorAgent(engine, "test-model")
        conv = Conversation()
        conv.add(Message(role=Role.SYSTEM, content="Be helpful."))
        ctx = AgentContext(conversation=conv)
        agent.run("Hi", context=ctx)
        call_args = engine.generate.call_args
        messages = call_args[0][0]
        assert len(messages) == 2
        assert messages[0].role == Role.SYSTEM

    def test_tools_passed_to_engine(self):
        engine = _make_engine_no_tools()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
        )
        agent.run("Hello")
        call_kwargs = engine.generate.call_args[1]
        assert "tools" in call_kwargs
        assert len(call_kwargs["tools"]) == 1

    def test_no_tools_no_tools_kwarg(self):
        engine = _make_engine_no_tools()
        agent = OrchestratorAgent(engine, "test-model")
        agent.run("Hello")
        call_kwargs = engine.generate.call_args[1]
        assert "tools" not in call_kwargs

    def test_max_turns_exceeded(self):
        """When the engine keeps returning tool calls, stop after max_turns."""
        engine = MagicMock()
        engine.engine_id = "mock"
        engine.generate.return_value = {
            "content": "",
            "tool_calls": [
                {"id": "c1", "name": "calculator", "arguments": '{"expression":"1+1"}'}
            ],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
            "model": "test-model",
            "finish_reason": "tool_calls",
        }
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
            max_turns=3,
        )
        result = agent.run("Loop forever")
        assert result.turns == 3
        assert result.metadata.get("max_turns_exceeded") is True

    def test_unknown_tool_in_response(self):
        engine = _make_engine_with_tool_call(
            tool_name="unknown_tool",
            arguments="{}",
            final_content="Handled.",
        )
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
        )
        result = agent.run("Use unknown tool")
        assert result.content == "Handled."
        assert len(result.tool_results) == 1
        assert result.tool_results[0].success is False

    def test_temperature_passthrough(self):
        engine = _make_engine_no_tools()
        agent = OrchestratorAgent(engine, "test-model", temperature=0.1)
        agent.run("Hello")
        call_kwargs = engine.generate.call_args[1]
        assert call_kwargs["temperature"] == 0.1

    def test_max_tokens_passthrough(self):
        engine = _make_engine_no_tools()
        agent = OrchestratorAgent(engine, "test-model", max_tokens=256)
        agent.run("Hello")
        call_kwargs = engine.generate.call_args[1]
        assert call_kwargs["max_tokens"] == 256

    def test_event_bus_agent_events(self):
        bus = EventBus(record_history=True)
        engine = _make_engine_no_tools()
        agent = OrchestratorAgent(engine, "test-model", bus=bus)
        agent.run("Hello")
        event_types = [e.event_type for e in bus.history]
        assert EventType.AGENT_TURN_START in event_types
        assert EventType.AGENT_TURN_END in event_types

    def test_event_bus_inference_events(self):
        """INFERENCE_START/END are now published by InstrumentedEngine,
        not by agents directly.  Agent tests verify agent-level events."""
        bus = EventBus(record_history=True)
        engine = _make_engine_no_tools()
        agent = OrchestratorAgent(engine, "test-model", bus=bus)
        agent.run("Hello")
        event_types = [e.event_type for e in bus.history]
        assert EventType.AGENT_TURN_START in event_types
        assert EventType.AGENT_TURN_END in event_types

    def test_event_bus_tool_events(self):
        bus = EventBus(record_history=True)
        engine = _make_engine_with_tool_call()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
            bus=bus,
        )
        agent.run("Calc 2+2")
        event_types = [e.event_type for e in bus.history]
        assert EventType.TOOL_CALL_START in event_types
        assert EventType.TOOL_CALL_END in event_types

    def test_messages_accumulate(self):
        """After tool call, messages include assistant + tool messages."""
        engine = _make_engine_with_tool_call()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
        )
        agent.run("What is 2+2?")
        # Second call should include accumulated messages
        second_call = engine.generate.call_args_list[1]
        messages = second_call[0][0]
        roles = [m.role for m in messages]
        assert Role.ASSISTANT in roles
        assert Role.TOOL in roles

    def test_tool_message_has_tool_call_id(self):
        engine = _make_engine_with_tool_call(tool_call_id="abc123")
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
        )
        agent.run("What is 2+2?")
        second_call = engine.generate.call_args_list[1]
        messages = second_call[0][0]
        tool_msgs = [m for m in messages if m.role == Role.TOOL]
        assert len(tool_msgs) == 1
        assert tool_msgs[0].tool_call_id == "abc123"

    def test_no_bus_works(self):
        engine = _make_engine_with_tool_call()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
        )
        result = agent.run("What is 2+2?")
        assert result.content == "The answer is 4."

    def test_empty_tools_list(self):
        engine = _make_engine_no_tools()
        agent = OrchestratorAgent(engine, "test-model", tools=[])
        result = agent.run("Hello")
        assert result.content == "Final answer."

    def test_three_turn_conversation(self):
        """Engine calls a tool twice before answering."""
        engine = MagicMock()
        engine.engine_id = "mock"
        engine.generate.side_effect = [
            {
                "content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "name": "calculator",
                        "arguments": '{"expression":"2+2"}',
                    }
                ],
                "usage": {
                    "prompt_tokens": 5,
                    "completion_tokens": 3,
                    "total_tokens": 8,
                },
                "model": "test-model",
                "finish_reason": "tool_calls",
            },
            {
                "content": "",
                "tool_calls": [
                    {
                        "id": "c2",
                        "name": "calculator",
                        "arguments": '{"expression":"4*3"}',
                    }
                ],
                "usage": {
                    "prompt_tokens": 15,
                    "completion_tokens": 3,
                    "total_tokens": 18,
                },
                "model": "test-model",
                "finish_reason": "tool_calls",
            },
            {
                "content": "2+2=4, 4*3=12",
                "usage": {
                    "prompt_tokens": 25,
                    "completion_tokens": 5,
                    "total_tokens": 30,
                },
                "model": "test-model",
                "finish_reason": "stop",
            },
        ]
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
        )
        result = agent.run("Calculate")
        assert result.turns == 3
        assert len(result.tool_results) == 2
        assert result.tool_results[0].content == "4"
        assert result.tool_results[1].content == "12"

    def test_tool_result_latency_tracked(self):
        engine = _make_engine_with_tool_call()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
        )
        result = agent.run("What is 2+2?")
        assert result.tool_results[0].latency_seconds >= 0

    def test_max_turns_1(self):
        """With max_turns=1 and a tool call, should stop after 1 turn."""
        engine = MagicMock()
        engine.engine_id = "mock"
        engine.generate.return_value = {
            "content": "",
            "tool_calls": [
                {"id": "c1", "name": "calculator", "arguments": '{"expression":"1"}'}
            ],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
            "model": "test-model",
            "finish_reason": "tool_calls",
        }
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
            max_turns=1,
        )
        result = agent.run("Calc")
        assert result.turns == 1
        assert result.metadata.get("max_turns_exceeded") is True

    def test_agent_turn_end_data_no_tools(self):
        bus = EventBus(record_history=True)
        engine = _make_engine_no_tools("reply")
        agent = OrchestratorAgent(engine, "test-model", bus=bus)
        agent.run("Hi")
        end = [e for e in bus.history if e.event_type == EventType.AGENT_TURN_END][0]
        assert end.data["turns"] == 1
        assert end.data["content_length"] == 5

    def test_result_content_on_max_turns(self):
        engine = MagicMock()
        engine.engine_id = "mock"
        engine.generate.return_value = {
            "content": "partial",
            "tool_calls": [
                {"id": "c1", "name": "calculator", "arguments": '{"expression":"1"}'}
            ],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
            "model": "test-model",
            "finish_reason": "tool_calls",
        }
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
            max_turns=2,
        )
        result = agent.run("Calc")
        # Should use the partial content if available
        assert result.content == "partial"


class TestOrchestratorStructuredMode:
    """Tests for the structured (THOUGHT/TOOL/INPUT/FINAL_ANSWER) mode."""

    def test_structured_mode_final_answer(self):
        """Structured mode should parse FINAL_ANSWER: correctly."""
        engine = MagicMock()
        engine.engine_id = "mock"
        engine.generate.return_value = {
            "content": "THOUGHT: Easy question.\nFINAL_ANSWER: Paris",
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            "model": "test-model",
            "finish_reason": "stop",
        }
        agent = OrchestratorAgent(
            engine,
            "test-model",
            mode="structured",
        )
        result = agent.run("What is the capital of France?")
        assert result.content == "Paris"
        assert result.turns == 1
        assert result.tool_results == []

    def test_structured_mode_tool_call(self):
        """Parse TOOL:/INPUT:, execute tool, return final answer."""
        engine = MagicMock()
        engine.engine_id = "mock"
        engine.generate.side_effect = [
            {
                "content": (
                    "THOUGHT: Need to calculate.\n"
                    "TOOL: calculator\n"
                    'INPUT: {"expression":"2+2"}'
                ),
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 10,
                    "total_tokens": 20,
                },
                "model": "test-model",
                "finish_reason": "stop",
            },
            {
                "content": ("THOUGHT: Got 4.\nFINAL_ANSWER: The answer is 4."),
                "usage": {
                    "prompt_tokens": 20,
                    "completion_tokens": 10,
                    "total_tokens": 30,
                },
                "model": "test-model",
                "finish_reason": "stop",
            },
        ]
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
            mode="structured",
        )
        result = agent.run("What is 2+2?")
        assert result.content == "The answer is 4."
        assert result.turns == 2
        assert len(result.tool_results) == 1
        assert result.tool_results[0].tool_name == "calculator"
        assert result.tool_results[0].content == "4"

    def test_structured_mode_enriched_descriptions(self):
        """Structured mode system prompt should contain enriched tool descriptions."""
        engine = MagicMock()
        engine.engine_id = "mock"
        engine.generate.return_value = {
            "content": "FINAL_ANSWER: ok",
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            "model": "test-model",
            "finish_reason": "stop",
        }
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
            mode="structured",
        )
        agent.run("Hello")
        call_args = engine.generate.call_args
        messages = call_args[0][0]
        system_msg = messages[0].content
        assert "### calculator" in system_msg
        assert "expression" in system_msg


class TestOrchestratorParallelTools:
    """Tests for parallel tool execution."""

    def test_parallel_tool_execution(self):
        """Multiple tool calls execute in parallel and return in correct order."""

        class _SlowTool(BaseTool):
            tool_id = "slow"

            @property
            def spec(self) -> ToolSpec:
                return ToolSpec(
                    name="slow",
                    description="Slow tool.",
                    parameters={
                        "type": "object",
                        "properties": {"id": {"type": "string"}},
                    },
                )

            def execute(self, **params) -> ToolResult:
                time.sleep(0.1)  # Simulate slow operation
                return ToolResult(
                    tool_name="slow",
                    content=f"result_{params.get('id', '')}",
                    success=True,
                )

        engine = MagicMock()
        engine.engine_id = "mock"
        engine.generate.side_effect = [
            {
                "content": "",
                "tool_calls": [
                    {"id": "c1", "name": "slow", "arguments": '{"id":"1"}'},
                    {"id": "c2", "name": "slow", "arguments": '{"id":"2"}'},
                    {"id": "c3", "name": "slow", "arguments": '{"id":"3"}'},
                ],
                "usage": {
                    "prompt_tokens": 5,
                    "completion_tokens": 3,
                    "total_tokens": 8,
                },
                "model": "test-model",
                "finish_reason": "tool_calls",
            },
            {
                "content": "All done.",
                "usage": {
                    "prompt_tokens": 20,
                    "completion_tokens": 3,
                    "total_tokens": 23,
                },
                "model": "test-model",
                "finish_reason": "stop",
            },
        ]

        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_SlowTool()],
            parallel_tools=True,
        )
        t0 = time.time()
        result = agent.run("Do things")
        elapsed = time.time() - t0

        assert result.content == "All done."
        assert len(result.tool_results) == 3
        # Results should be in original order
        assert result.tool_results[0].content == "result_1"
        assert result.tool_results[1].content == "result_2"
        assert result.tool_results[2].content == "result_3"
        # Should be parallel — 3 tools at 0.1s each should take < 0.25s, not 0.3s+
        assert elapsed < 0.25

    def test_sequential_tool_execution(self):
        """parallel_tools=False runs tools sequentially."""
        engine = _make_engine_multi_tool()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub(), _ThinkStub()],
            parallel_tools=False,
        )
        result = agent.run("Do things")
        assert result.content == "Done."
        assert len(result.tool_results) == 2

    def test_single_tool_call_no_parallel(self):
        """Single tool call should not use parallel path even if parallel_tools=True."""
        engine = _make_engine_with_tool_call()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
            parallel_tools=True,
        )
        result = agent.run("What is 2+2?")
        assert result.content == "The answer is 4."


class TestOrchestratorGovernanceHook:
    """Tests for the optional before_tool_call governance hook."""

    def test_no_hook_runs_tool_normally(self):
        """Without a hook, tool execution is unchanged."""
        engine = _make_engine_with_tool_call()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
        )
        result = agent.run("What is 2+2?")
        assert result.content == "The answer is 4."
        assert result.tool_results[0].success is True
        assert result.tool_results[0].content == "4"

    def test_hook_returning_true_allows_tool(self):
        """Hook returning True allows the tool to execute normally."""
        engine = _make_engine_with_tool_call()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
            before_tool_call=lambda name, args: True,
        )
        result = agent.run("What is 2+2?")
        assert result.tool_results[0].success is True
        assert result.tool_results[0].content == "4"

    def test_hook_returning_false_blocks_tool(self):
        """Hook returning False injects a denial; the tool is never executed."""
        executed = []

        class _TrackedCalculator(_CalculatorStub):
            def execute(self, **params) -> ToolResult:
                executed.append(params)
                return super().execute(**params)

        engine = _make_engine_with_tool_call()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_TrackedCalculator()],
            before_tool_call=lambda name, args: False,
        )
        result = agent.run("What is 2+2?")
        assert executed == [], "tool must not be called when hook returns False"
        assert result.tool_results[0].success is False
        assert "[Governance]" in result.tool_results[0].content

    def test_hook_receives_correct_tool_name_and_args(self):
        """The hook is called with the exact tool name and parsed argument dict."""
        calls: list[tuple] = []

        def _hook(name: str, args: dict) -> bool:
            calls.append((name, args))
            return True

        engine = _make_engine_with_tool_call(
            tool_name="calculator",
            arguments='{"expression":"3*7"}',
        )
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_CalculatorStub()],
            before_tool_call=_hook,
        )
        agent.run("Calculate")
        assert len(calls) == 1
        assert calls[0][0] == "calculator"
        assert calls[0][1] == {"expression": "3*7"}

    def test_hook_denial_in_parallel_mode(self):
        """Hook returning False blocks tools in the parallel execution path."""
        executed = []

        class _TrackedCalculator(_CalculatorStub):
            def execute(self, **params) -> ToolResult:
                executed.append(params)
                return super().execute(**params)

        engine = _make_engine_multi_tool()
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_TrackedCalculator(), _ThinkStub()],
            parallel_tools=True,
            before_tool_call=lambda name, args: False,
        )
        result = agent.run("Think and calculate.")
        assert executed == [], "no tool must execute when hook denies"
        assert len(result.tool_results) == 2
        assert all(not tr.success for tr in result.tool_results)
        assert all("[Governance]" in tr.content for tr in result.tool_results)

    def test_hook_denial_in_structured_mode(self):
        """Hook returning False blocks a tool in structured (ReAct) mode."""
        executed = []

        class _TrackedCalculator(_CalculatorStub):
            def execute(self, **params) -> ToolResult:
                executed.append(params)
                return super().execute(**params)

        engine = MagicMock()
        engine.engine_id = "mock"
        engine.generate.side_effect = [
            {
                "content": (
                    "THOUGHT: Need to calculate.\n"
                    "TOOL: calculator\n"
                    'INPUT: {"expression":"2+2"}'
                ),
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 10,
                    "total_tokens": 20,
                },
                "model": "test-model",
                "finish_reason": "stop",
            },
            {
                "content": "THOUGHT: Blocked.\nFINAL_ANSWER: Could not calculate.",
                "usage": {
                    "prompt_tokens": 20,
                    "completion_tokens": 10,
                    "total_tokens": 30,
                },
                "model": "test-model",
                "finish_reason": "stop",
            },
        ]
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=[_TrackedCalculator()],
            mode="structured",
            before_tool_call=lambda name, args: False,
        )
        result = agent.run("What is 2+2?")
        assert executed == [], "tool must not execute when hook denies"
        assert len(result.tool_results) == 1
        assert result.tool_results[0].success is False
        assert "[Governance]" in result.tool_results[0].content

    def test_hook_exception_fails_closed_without_aborting_agent(self):
        """A broken policy integration denies the call instead of crashing."""
        executed = []

        class _TrackedCalculator(_CalculatorStub):
            def execute(self, **params) -> ToolResult:
                executed.append(params)
                return super().execute(**params)

        def _broken_hook(name: str, args: dict) -> bool:
            raise RuntimeError("policy service unavailable")

        agent = OrchestratorAgent(
            _make_engine_with_tool_call(),
            "test-model",
            tools=[_TrackedCalculator()],
            before_tool_call=_broken_hook,
        )

        result = agent.run("What is 2+2?")

        assert result.content == "The answer is 4."
        assert executed == []
        assert result.tool_results[0].success is False
        assert "governance check failed" in result.tool_results[0].content

    def test_parallel_hook_callbacks_are_serialized(self):
        """Policy callbacks run deterministically before parallel tool work."""
        state_lock = threading.Lock()
        active_callbacks = 0
        overlapped = False
        callback_threads: list[int] = []
        caller_thread = threading.get_ident()

        def _stateful_hook(name: str, args: dict) -> bool:
            nonlocal active_callbacks, overlapped
            with state_lock:
                active_callbacks += 1
                overlapped = overlapped or active_callbacks > 1
                callback_threads.append(threading.get_ident())
            time.sleep(0.03)
            with state_lock:
                active_callbacks -= 1
            return True

        agent = OrchestratorAgent(
            _make_engine_multi_tool(),
            "test-model",
            tools=[_CalculatorStub(), _ThinkStub()],
            parallel_tools=True,
            before_tool_call=_stateful_hook,
        )

        result = agent.run("Think and calculate.")

        assert all(tool_result.success for tool_result in result.tool_results)
        assert overlapped is False
        assert callback_threads == [caller_thread, caller_thread]

    def test_parallel_hook_failure_denies_only_that_call(self):
        """One failed decision cannot abort other calls in the same batch."""

        def _partially_broken_hook(name: str, args: dict) -> bool:
            if name == "calculator":
                raise RuntimeError("policy service unavailable")
            return True

        agent = OrchestratorAgent(
            _make_engine_multi_tool(),
            "test-model",
            tools=[_CalculatorStub(), _ThinkStub()],
            parallel_tools=True,
            before_tool_call=_partially_broken_hook,
        )

        result = agent.run("Think and calculate.")

        assert result.tool_results[0].success is False
        assert "governance check failed" in result.tool_results[0].content
        assert result.tool_results[1].success is True

    def test_non_object_arguments_fail_closed(self):
        """The documented dict callback never receives a list or scalar."""
        calls = []

        def _hook(name: str, args: dict) -> bool:
            calls.append((name, args))
            return True

        agent = OrchestratorAgent(
            _make_engine_with_tool_call(arguments='["2+2"]'),
            "test-model",
            tools=[_CalculatorStub()],
            before_tool_call=_hook,
        )

        result = agent.run("What is 2+2?")

        assert calls == []
        assert result.tool_results[0].success is False
        assert "not an object" in result.tool_results[0].content

    @pytest.mark.parametrize(
        "decision",
        [
            "deny",
            "BLOCK",
            {"decision": "block"},
            1,
            object(),
            None,
            False,
            0,
            "",
            [],
            _InvalidDecision(),
        ],
        ids=[
            "str-deny",
            "str-block",
            "dict",
            "int",
            "object",
            "none",
            "false",
            "zero",
            "empty-string",
            "empty-list",
            "bad-bool",
        ],
    )
    @pytest.mark.parametrize("execution_mode", ["serial", "parallel", "structured"])
    def test_non_bool_truthy_return_fails_closed(
        self, decision, execution_mode, caplog
    ):
        """Every dispatch path denies non-True decisions before tool side effects."""
        engine = (
            _make_engine_multi_tool()
            if execution_mode == "parallel"
            else _make_engine_with_tool_call()
        )
        if execution_mode == "structured":
            engine.generate.side_effect = [
                {
                    "content": (
                        "THOUGHT: Calculate.\nTOOL: calculator\n"
                        'INPUT: {"expression":"2+2"}'
                    )
                },
                {"content": "FINAL_ANSWER: Blocked."},
            ]
        tools = [_CalculatorStub(), _ThinkStub()]
        for tool in tools:
            tool.execute = MagicMock(wraps=tool.execute)
        agent = OrchestratorAgent(
            engine,
            "test-model",
            tools=tools,
            mode="structured" if execution_mode == "structured" else "function_calling",
            parallel_tools=execution_mode == "parallel",
            before_tool_call=lambda name, args: decision,
        )

        result = agent.run("What is 2+2?")

        assert len(result.tool_results) == (2 if execution_mode == "parallel" else 1)
        assert all(
            not tr.success and "[Governance]" in tr.content
            for tr in result.tool_results
        )
        for tool in tools:
            tool.execute.assert_not_called()
        assert ("hook returned non-bool" in caplog.text) == (type(decision) is not bool)


class TestOrchestratorLoopGuardPerRun:
    """A server reuses one agent for many requests; loop detection must not
    carry identical tool calls over from earlier, unrelated runs."""

    def test_same_tool_call_allowed_across_separate_runs(self):
        tool_turn = {
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "name": "calculator",
                    "arguments": '{"expression":"2+2"}',
                }
            ],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
            "model": "test-model",
            "finish_reason": "tool_calls",
        }
        final_turn = {
            "content": "The answer is 4.",
            "usage": {"prompt_tokens": 15, "completion_tokens": 5, "total_tokens": 20},
            "model": "test-model",
            "finish_reason": "stop",
        }
        runs = 5  # more than LoopGuardConfig.max_identical_calls (3)
        engine = MagicMock()
        engine.engine_id = "mock"
        engine.generate.side_effect = [tool_turn, final_turn] * runs
        agent = OrchestratorAgent(engine, "test-model", tools=[_CalculatorStub()])
        assert agent._loop_guard is not None

        for _ in range(runs):
            result = agent.run("What is 2+2?")
            assert result.tool_results[0].success is True
            assert result.tool_results[0].content == "4"
