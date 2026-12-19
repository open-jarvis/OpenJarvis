"""Deterministic Home Assistant commands: intent, target, approval, readback."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from openjarvis.agents._stubs import AgentContext
from openjarvis.agents.orchestrator import OrchestratorAgent
from openjarvis.core.types import ToolResult
from openjarvis.smart_home.policy import SmartHomeToolPolicy, set_active_policy
from openjarvis.tools._stubs import BaseTool, ToolSpec
from openjarvis.tools.approval_store import TIER_MEDIUM, ApprovalStore

OWNER = "telegram:owner"


class _Tool(BaseTool):
    def __init__(self, name: str, ha: bool = False) -> None:
        self._name = name
        self._ha = ha
        self.calls: list[dict] = []

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self._name,
            description=self._name,
            parameters={"type": "object", "properties": {}},
            metadata={"homeassistant": True} if self._ha else {},
        )


class _Search(_Tool):
    def __init__(self, entities_by_domain: dict) -> None:
        super().__init__("ha_search")
        self.entities_by_domain = entities_by_domain

    def execute(self, **params) -> ToolResult:
        self.calls.append(params)
        entities = self.entities_by_domain.get(params.get("domain_filter"), [])
        return ToolResult(
            tool_name="ha_search",
            content=json.dumps({"success": True, "entities": entities}),
            success=True,
        )


class _Write(_Tool):
    def __init__(self, ha: bool = False, fail: str = "") -> None:
        super().__init__("ha_call_write_tool", ha)
        self.fail = fail

    def execute(self, **params) -> ToolResult:
        self.calls.append(params)
        if self.fail:
            return ToolResult(tool_name=self._name, content=self.fail, success=False)
        entity_id = params["arguments"]["entity_id"]
        return ToolResult(
            tool_name=self._name,
            content=json.dumps({"entity_id": entity_id, "success": True}),
            success=True,
        )


class _Read(_Tool):
    def __init__(self, states: dict, temps: dict | None = None, ha=False) -> None:
        super().__init__("ha_call_read_tool", ha)
        self.states = states
        self.temps = temps or {}

    def execute(self, **params) -> ToolResult:
        self.calls.append(params)
        entity_id = params["arguments"]["entity_id"]
        data = {"entity_id": entity_id, "state": self.states.get(entity_id, "off")}
        if entity_id in self.temps:
            data["attributes"] = {"temperature": self.temps[entity_id]}
        return ToolResult(
            tool_name=self._name, content=json.dumps({"data": data}), success=True
        )


def _entity(entity_id, name, state, area="סלון"):
    return {
        "entity_id": entity_id,
        "friendly_name": name,
        "domain": entity_id.split(".")[0],
        "state": state,
        "area": area,
    }


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    import openjarvis.agents.orchestrator as orchestrator

    monkeypatch.setattr(orchestrator, "_HA_SETTLE_SECONDS", 0.0)


class _AllowAllPolicy:
    """Stand-in for the central policy in router-only tests.

    The executor guards every tool *named* ``ha_*`` with the process-wide
    policy (even when the stub is not tagged), so without this the default
    policy would queue writes for approval. These tests check which device the
    router picks and whether it writes at all; the policy itself is covered by
    the ``store`` tests below and by tests/smart_home.
    """

    def evaluate(self, tool_name, arguments, requester_id):
        return True


@pytest.fixture(autouse=True)
def _router_only_policy():
    set_active_policy(_AllowAllPolicy())
    yield
    set_active_policy(None)


def _agent(*tools):
    engine = MagicMock()
    agent = OrchestratorAgent(engine, "m", tools=list(tools))
    return agent, engine


def _run(agent, text, requester=OWNER):
    return agent.run(text, context=AgentContext(metadata={"requester_id": requester}))


def test_english_off_replies_in_english() -> None:
    write = _Write()
    agent, engine = _agent(
        _Search({"media_player": [_entity("media_player.tv", "TV", "on")]}),
        write,
        _Read({"media_player.tv": "off"}),
    )
    result = _run(agent, "please turn off the TV")
    assert result.content == "Turned off TV."
    assert result.metadata["ha_outcome"] == "verified"
    assert write.calls[0]["arguments"]["service"] == "turn_off"
    engine.generate.assert_not_called()


def test_hebrew_turn_on_inactive_light() -> None:
    write = _Write()
    agent, _ = _agent(
        _Search({"light": [_entity("light.lamp", "מנורה", "off")]}),
        write,
        _Read({"light.lamp": "on"}),
    )
    result = _run(agent, "תדליק את האור בסלון")
    assert result.content == "הדלקתי את מנורה."
    assert write.calls[0]["arguments"]["service"] == "turn_on"


def test_polite_hebrew_request_is_an_action() -> None:
    write = _Write()
    agent, _ = _agent(
        _Search({"light": [_entity("light.lamp", "מנורה", "off")]}),
        write,
        _Read({"light.lamp": "on"}),
    )
    assert "הדלקתי" in _run(agent, "אפשר להדליק את האור בסלון?").content
    assert len(write.calls) == 1


def test_negated_and_ambiguous_requests_do_not_write() -> None:
    write = _Write()
    agent, engine = _agent(
        _Search({"light": [_entity("light.lamp", "מנורה", "on")]}), write
    )
    assert _run(agent, "אל תכבה את האור").metadata["ha_outcome"] == "no_action"
    assert _run(agent, "don't turn off the light").metadata["ha_outcome"] == "no_action"
    assert _run(agent, "כבה והדלק את האור").metadata["ha_outcome"] == "clarify"
    assert write.calls == []
    engine.generate.assert_not_called()


def test_state_question_is_not_an_action() -> None:
    write = _Write()
    agent, engine = _agent(write)
    engine.generate.return_value = {"content": "yes", "usage": {}}
    _run(agent, "is the light on?")
    assert write.calls == []


def test_ac_temperature_set_is_verified_by_readback() -> None:
    write = _Write()
    agent, _ = _agent(
        _Search({"climate": [_entity("climate.ac", "מזגן", "cool")]}),
        write,
        _Read({"climate.ac": "cool"}, {"climate.ac": 24}),
    )
    result = _run(agent, "תעלה את המזגן ל-24")
    assert result.content == "קבעתי את מזגן על 24°C."
    assert write.calls[0]["arguments"]["data"] == {"temperature": 24.0}
    assert write.calls[0]["arguments"]["service"] == "set_temperature"


def test_ac_temperature_mismatch_is_reported_honestly() -> None:
    agent, _ = _agent(
        _Search({"climate": [_entity("climate.ac", "AC", "cool")]}),
        _Write(),
        _Read({"climate.ac": "cool"}, {"climate.ac": 22}),
    )
    result = _run(agent, "set the AC to 25")
    assert result.metadata["ha_outcome"] == "mismatch"
    assert "not confirmed" in result.content
    assert "Set AC" not in result.content


@pytest.mark.parametrize("text", ["תוריד את המזגן ל-17", "set the AC to 30"])
def test_ac_out_of_range_never_reaches_home_assistant(text) -> None:
    write = _Write()
    agent, _ = _agent(
        _Search({"climate": [_entity("climate.ac", "AC", "cool")]}), write
    )
    result = _run(agent, text)
    assert result.metadata["ha_outcome"] == "out_of_range"
    assert "18" in result.content and "28" in result.content
    assert write.calls == []


def test_ac_without_number_asks_for_temperature() -> None:
    write = _Write()
    agent, _ = _agent(write)
    result = _run(agent, "תעלה את המזגן")
    assert result.metadata["ha_outcome"] == "clarify"
    assert write.calls == []


def test_known_alias_acts_on_exact_entity_without_search() -> None:
    write = _Write()
    agent, _ = _agent(write, _Read({"switch.mtbkh_channel_1_switch": "on"}))
    result = _run(agent, "תדליק את האור מעל הדלת")
    assert result.content == "הדלקתי את האור מעל הדלת."
    assert write.calls[0]["arguments"]["entity_id"] == "switch.mtbkh_channel_1_switch"


def test_alias_selects_the_right_entity_among_live_matches() -> None:
    write = _Write()
    agent, _ = _agent(
        _Search(
            {
                "climate": [
                    _entity("climate.midea_0", "Midea 0", "cool"),
                    _entity("climate.midea_3", "Midea 3", "cool"),
                ]
            }
        ),
        write,
        _Read({"climate.midea_3": "off"}),
    )
    result = _run(agent, "כבה את מזגן סלון")
    assert result.metadata["ha_outcome"] == "verified"
    assert write.calls[0]["arguments"]["entity_id"] == "climate.midea_3"


def test_write_timeout_and_unavailable_state_are_explicit() -> None:
    agent, _ = _agent(
        _Search({"light": [_entity("light.lamp", "Lamp", "on")]}),
        _Write(fail="Tool 'ha_call_write_tool' timed out after 30s."),
    )
    assert _run(agent, "turn off the light").metadata["ha_outcome"] == "timeout"

    agent, _ = _agent(
        _Search({"light": [_entity("light.lamp", "Lamp", "on")]}),
        _Write(),
        _Read({"light.lamp": "unavailable"}),
    )
    result = _run(agent, "turn off the light")
    assert result.metadata["ha_outcome"] == "unavailable"
    assert "Turned off" not in result.content


@pytest.fixture()
def store(tmp_path):
    store = ApprovalStore(str(tmp_path / "approvals.db"))
    set_active_policy(SmartHomeToolPolicy((), approval_store=store))
    yield store
    set_active_policy(None)
    store.close()


def test_media_player_write_waits_for_approval_and_says_so(store) -> None:
    write = _Write(ha=True)
    agent, _ = _agent(
        _Search({"media_player": [_entity("media_player.tv", "טלוויזיה", "on")]}),
        write,
        _Read({"media_player.tv": "off"}, ha=True),
    )
    result = _run(agent, "כבה את הטלוויזיה")

    pending = store.list_pending(requester_id=OWNER)
    assert len(pending) == 1 and pending[0].tier == TIER_MEDIUM
    assert write.calls == []
    assert result.metadata["ha_outcome"] == "pending_approval"
    assert f"/approve {pending[0].id}" in result.content
    assert "כיביתי" not in result.content


def test_allowlisted_light_runs_through_guard_without_approval(store) -> None:
    write = _Write(ha=True)
    agent, _ = _agent(write, _Read({"light.khnyvn_garage_light": "on"}, ha=True))
    result = _run(agent, "turn on the garage light")
    assert result.metadata["ha_outcome"] == "verified"
    assert store.list_pending(requester_id=OWNER) == []


def test_turn_off_everything_reports_each_outcome(store) -> None:
    write = _Write(ha=True)
    agent, _ = _agent(
        _Search(
            {
                "media_player": [_entity("media_player.tv", "TV", "on")],
                "light": [_entity("light.khnyvn_garage_light", "Garage", "on")],
            }
        ),
        write,
        _Read({"light.khnyvn_garage_light": "off"}, ha=True),
    )
    result = _run(agent, "turn off everything")
    assert "Turned off Garage" in result.content
    assert "TV wait for your approval" in result.content
    assert [c["arguments"]["entity_id"] for c in write.calls] == [
        "light.khnyvn_garage_light"
    ]


def _context_with(*turns):
    from openjarvis.core.types import Message

    context = AgentContext(metadata={"requester_id": OWNER})
    for role, content in turns:
        context.conversation.add(Message(role=role, content=content))
    return context


def test_follow_up_it_refers_to_the_device_just_discussed() -> None:
    from openjarvis.core.types import Role

    write = _Write()
    agent, _ = _agent(
        _Search({"climate": [_entity("climate.ac", "מזגן", "cool")]}),
        write,
        _Read({"climate.ac": "off"}),
    )
    context = _context_with(
        (Role.USER, "מה מצב המזגן?"), (Role.ASSISTANT, "המזגן פועל על קירור")
    )
    result = agent.run("תכבה אותו", context=context)
    assert result.metadata["ha_outcome"] == "verified"
    assert write.calls[0]["arguments"]["entity_id"] == "climate.ac"


def test_follow_up_without_a_known_device_asks_instead_of_guessing() -> None:
    from openjarvis.core.types import Role

    write = _Write()
    agent, _ = _agent(write)
    assert _run(agent, "turn it off").metadata["ha_outcome"] == "clarify"
    both = _context_with((Role.ASSISTANT, "המזגן פועל והטלוויזיה דולקת"))
    result = agent.run("כבה אותו", context=both)
    assert result.metadata["ha_outcome"] == "clarify"
    assert write.calls == []


@pytest.mark.parametrize(
    "text",
    [
        "תזכיר לי לכבות את האור בסלון",
        "turn off the garage light in 10 minutes",
        "if it gets above 28 turn the AC on",
        "כבה את האור מחר בבוקר",
    ],
)
def test_scheduled_or_conditional_requests_are_refused_without_a_write(text) -> None:
    write = _Write()
    agent, engine = _agent(
        _Search({"light": [_entity("light.lamp", "Lamp", "on")]}), write
    )
    result = _run(agent, text)
    assert result.metadata["ha_outcome"] == "no_action"
    assert write.calls == []
    engine.generate.assert_not_called()


def test_reply_language_follows_the_latest_message_not_the_history() -> None:
    from openjarvis.core.types import Message, Role

    write = _Write()
    agent, _ = _agent(
        _Search({"media_player": [_entity("media_player.tv", "TV", "on")]}),
        write,
        _Read({"media_player.tv": "off"}),
    )
    context = AgentContext(metadata={"requester_id": OWNER})
    context.conversation.add(Message(role=Role.USER, content="שלום, מה שלומך?"))
    context.conversation.add(Message(role=Role.ASSISTANT, content="הכל טוב, תודה"))

    result = agent.run("please turn off the TV", context=context)

    assert result.content == "Turned off TV."

    context.conversation.add(Message(role=Role.USER, content="thanks"))
    hebrew = agent.run("תכבה את הטלוויזיה", context=context)
    assert (
        "כיביתי" in hebrew.content or "כבר" in hebrew.content or "TV" in hebrew.content
    )


def test_policy_denial_is_reported_as_denied_not_as_a_failure() -> None:
    agent, _ = _agent(
        _Search({"climate": [_entity("climate.ac", "AC", "cool")]}),
        _Write(fail="פעולת בית חכם נדחתה: טמפרטורה מחוץ לטווח"),
        _Read({"climate.ac": "cool"}),
    )
    result = _run(agent, "turn off the AC")
    assert result.metadata["ha_outcome"] == "denied"
    assert "blocked by the safety policy" in result.content


def test_missing_readback_tool_is_reported_unverified_never_success() -> None:
    agent, _ = _agent(
        _Search({"light": [_entity("light.lamp", "Lamp", "on")]}), _Write()
    )
    result = _run(agent, "turn off the light")
    assert result.metadata["ha_outcome"] == "unverified"
    assert "Turned off" not in result.content


def test_unavailable_write_tool_is_reported_unavailable() -> None:
    agent, _ = _agent(_Search({"light": [_entity("light.lamp", "Lamp", "on")]}))
    result = _run(agent, "turn off the light")
    assert result.metadata["ha_outcome"] == "unavailable"


def test_unknown_device_is_never_guessed_nor_handed_to_the_model() -> None:
    write = _Write()
    agent, engine = _agent(_Search({"light": [], "switch": []}), write)
    result = _run(agent, "turn off the flux capacitor")
    assert write.calls == []
    assert result.metadata["ha_outcome"] == "not_found"
    assert "did nothing" in result.content
    engine.generate.assert_not_called()


def test_command_without_any_device_word_asks_which_device() -> None:
    write = _Write()
    agent, engine = _agent(_Search({}), write)
    result = _run(agent, "כבה")
    assert result.metadata["ha_outcome"] == "clarify" and write.calls == []
    engine.generate.assert_not_called()


def test_it_after_a_status_listing_asks_which_device_instead_of_picking_one() -> None:
    from openjarvis.core.types import Message, Role

    write = _Write()
    agent, _ = _agent(
        _Search({"switch": [_entity("switch.x", "פס לד בסלון", "on")]}), write
    )
    context = AgentContext(metadata={"requester_id": OWNER})
    context.conversation.add(Message(role=Role.USER, content="מה דולק?"))
    context.conversation.add(
        Message(
            role=Role.ASSISTANT,
            content="דולקים: האור מעל הדלת, פס לד בסלון והאור במוסך",
        )
    )

    result = agent.run("תכבה אותו", context=context)

    assert result.metadata["ha_outcome"] == "clarify"
    assert write.calls == []


def test_it_refers_to_the_single_known_device_just_mentioned() -> None:
    from openjarvis.core.types import Message, Role

    write = _Write()
    agent, _ = _agent(write, _Read({"light.khnyvn_garage_light": "off"}))
    context = AgentContext(metadata={"requester_id": OWNER})
    context.conversation.add(Message(role=Role.ASSISTANT, content="האור במוסך דולק"))

    result = agent.run("תכבה אותו", context=context)

    assert result.metadata["ha_outcome"] == "verified"
    assert write.calls[0]["arguments"]["entity_id"] == "light.khnyvn_garage_light"


def test_turn_off_everything_stops_at_its_time_budget(monkeypatch) -> None:
    import openjarvis.agents._ha_commands as ha_commands

    monkeypatch.setattr(ha_commands, "_OFF_ALL_BUDGET_SECONDS", 0.0)
    write = _Write()
    agent, _ = _agent(
        _Search(
            {
                "light": [
                    _entity("light.a", "Lamp A", "on"),
                    _entity("light.b", "Lamp B", "on"),
                ]
            }
        ),
        write,
        _Read({"light.a": "off", "light.b": "off"}),
    )

    result = _run(agent, "turn off everything")

    assert write.calls == []
    assert result.metadata["ha_outcome"] == "failed"
    assert "ran out of time" in result.content
    assert "Lamp A" in result.content and "Lamp B" in result.content


# --- Review findings: the router must never write for a request it was not -----
# --- clearly given, and must never pick a device the user did not name. --------


def _house():
    """A household with something active in every domain (old code wrote to all)."""
    return _Search(
        {
            "light": [_entity("light.khnyvn_garage_light", "Garage", "on")],
            "switch": [_entity("switch.strip", "פס לד", "on", "מטבח")],
            "climate": [_entity("climate.ac", "AC", "cool")],
        }
    )


def _assert_refused(result, write, engine, outcome="no_action") -> None:
    assert result.metadata["ha_outcome"] == outcome
    assert write.calls == []
    engine.generate.assert_not_called()


@pytest.mark.parametrize(
    "text",
    [
        "remind me to turn off everything",
        "מחר תכבה הכל",
        "if I'm not home by 10 turn off everything",
        "היה כיבוי כללי אתמול",
        "turn off everything at 10pm",
    ],
)
def test_off_everything_lookalikes_are_refused_without_a_write(text) -> None:
    write = _Write()
    agent, engine = _agent(_house(), write, _Read({}))
    _assert_refused(_run(agent, text), write, engine)


@pytest.mark.parametrize(
    "text", ["תכבה הכל", "כבה את הכל", "turn everything off", "turn off everything"]
)
def test_whole_message_house_wide_shutdown_still_writes(text) -> None:
    write = _Write()
    agent, _ = _agent(
        _Search({"light": [_entity("light.khnyvn_garage_light", "Garage", "on")]}),
        write,
        _Read({"light.khnyvn_garage_light": "off"}),
    )
    result = _run(agent, text)
    assert result.metadata["ha_outcome"] == "verified"
    assert [c["arguments"]["entity_id"] for c in write.calls] == [
        "light.khnyvn_garage_light"
    ]


@pytest.mark.parametrize(
    "text",
    [
        "Don\u2019t turn off the garage light",
        "Don\u2018t turn off the garage light",
        "please, not to turn off the garage light",
        "no need to turn off the garage light",
        "never turn off the garage light",
        "אין צורך לכבות את האור במוסך",
        "לא צריך לכבות את האור במוסך",
        "אל תכבה את האור במוסך",
    ],
)
def test_negation_with_smart_quotes_or_new_negators_never_writes(text) -> None:
    write = _Write()
    agent, engine = _agent(write, _Read({"light.khnyvn_garage_light": "off"}))
    _assert_refused(_run(agent, text), write, engine)


@pytest.mark.parametrize(
    "text",
    [
        "תכבה את האור במוסך עוד 5 דקות",
        "turn off the garage light in five minutes",
        "turn off the garage light in 5 min",
        "turn off the garage light at 22:00",
        "turn off the garage light at 10pm",
        "turn off the garage light tonight",
        "turn off the garage light tomorrow",
        "turn off the garage light later",
        "turn off the garage light after 5 minutes",
        "turn on the garage light for 20 minutes",
        "תכבה את האור במוסך ב-10 דקות",
        "תדליק את האור במוסך ל-20 דקות",
        "turn on the AC for 20 minutes",
        "turn off the AC at 10",
    ],
)
def test_time_and_duration_expressions_are_refused_without_a_write(text) -> None:
    write = _Write()
    agent, engine = _agent(_house(), write, _Read({}))
    _assert_refused(_run(agent, text), write, engine)


@pytest.mark.parametrize(
    "text",
    [
        "תפעיל את המזגן ל-20 דקות",
        "set the AC to 24 for 20 minutes",
        "תעלה את המזגן ל-24 למשך שעה",
    ],
)
def test_ac_duration_is_never_read_as_a_temperature(text) -> None:
    write = _Write()
    agent, engine = _agent(_house(), write, _Read({}))
    _assert_refused(_run(agent, text), write, engine)


@pytest.mark.parametrize(
    "text",
    [
        "Should I turn off the garage light? please advise",
        "אפשר לדעת איך לכבות את האור במוסך?",
        "how do I turn off the garage light",
        "should I turn off the TV?",
        "האם לכבות את הטלוויזיה?",
    ],
)
def test_questions_about_acting_get_a_no_write_reply(text) -> None:
    write = _Write()
    agent, engine = _agent(_house(), write, _Read({}))
    _assert_refused(_run(agent, text), write, engine)


@pytest.mark.parametrize(
    "text",
    [
        "turn off the garage light",
        "תכבה את האור במוסך",
        "can you turn off the garage light?",
        "אפשר לכבות את האור במוסך?",
        "please turn off the garage light",
    ],
)
def test_plain_and_polite_commands_still_write(text) -> None:
    write = _Write()
    agent, _ = _agent(write, _Read({"light.khnyvn_garage_light": "off"}))
    result = _run(agent, text)
    assert result.metadata["ha_outcome"] == "verified"
    assert write.calls[0]["arguments"]["entity_id"] == "light.khnyvn_garage_light"
    assert write.calls[0]["arguments"]["service"] == "turn_off"


def test_can_you_turn_on_the_light_is_deliberately_a_command() -> None:
    write = _Write()
    agent, _ = _agent(
        _Search({"light": [_entity("light.lamp", "Lamp", "off")]}),
        write,
        _Read({"light.lamp": "on"}),
    )
    result = _run(agent, "can you turn on the light?")
    assert result.content == "Turned on Lamp."
    assert write.calls[0]["arguments"]["service"] == "turn_on"


@pytest.mark.parametrize(
    ("text", "degrees"),
    [("set the AC to 24", 24.0), ("תעשה את המזגן 23 מעלות", 23.0)],
)
def test_plain_temperature_commands_still_write(text, degrees) -> None:
    write = _Write()
    agent, _ = _agent(
        _Search({"climate": [_entity("climate.ac", "AC", "cool")]}),
        write,
        _Read({"climate.ac": "cool"}, {"climate.ac": degrees}),
    )
    result = _run(agent, text)
    assert result.metadata["ha_outcome"] == "verified"
    assert write.calls[0]["arguments"]["data"] == {"temperature": degrees}


# --- M2a: a name that matches nothing never falls back to "whatever is on" ---


def test_unmatched_device_name_is_not_found_instead_of_another_light() -> None:
    write = _Write()
    kitchen = [
        _entity("switch.kitchen_strip", "פס לד מטבח", "on", "מטבח"),
        _entity("switch.island", "תאורה מעל האי", "off", "מטבח"),
    ]
    agent, engine = _agent(_Search({"switch": kitchen}), write, _Read({}))

    english = _run(agent, "turn off the bathroom light")
    assert english.metadata["ha_outcome"] == "not_found"
    assert "bathroom" in english.content and "did nothing" in english.content
    hebrew = _run(agent, "תכבה את האור בשירותים")
    assert hebrew.metadata["ha_outcome"] == "not_found"
    assert "בשירותים" in hebrew.content
    assert write.calls == []
    engine.generate.assert_not_called()


def test_lone_light_is_not_switched_for_a_name_it_does_not_have() -> None:
    write = _Write()
    agent, engine = _agent(
        _Search({"light": [_entity("light.lamp", "Lamp", "on")]}), write, _Read({})
    )
    result = _run(agent, "turn off the bathroom light")
    assert result.metadata["ha_outcome"] == "not_found"
    assert write.calls == []
    engine.generate.assert_not_called()


def test_matching_qualifier_still_selects_that_entity() -> None:
    write = _Write()
    agent, _ = _agent(
        _Search(
            {
                "light": [
                    _entity("light.bath", "Bathroom Light", "on", "bath"),
                    _entity("light.kitchen", "Kitchen Light", "on", "kitchen"),
                ]
            }
        ),
        write,
        _Read({"light.bath": "off"}),
    )
    result = _run(agent, "turn off the bathroom light")
    assert result.metadata["ha_outcome"] == "verified"
    assert [c["arguments"]["entity_id"] for c in write.calls] == ["light.bath"]


@pytest.mark.parametrize(
    "text",
    [
        "turn off the light now, thanks",
        "hey jarvis, could you please turn off the light for me",
        "turn off the living room light",
        "אפשר לכבות את האור בבקשה תודה?",
        "תכבה את האור בסלון",
    ],
)
def test_filler_words_and_room_phrases_are_not_device_names(text) -> None:
    write = _Write()
    agent, _ = _agent(
        _Search(
            {
                "light": [
                    _entity("light.lamp", "מנורה", "on", "סלון"),
                    _entity("light.other", "פס לד", "off", "מטבח"),
                ]
            }
        ),
        write,
        _Read({"light.lamp": "off"}),
    )
    result = _run(agent, text)
    assert result.metadata["ha_outcome"] == "verified"
    assert [c["arguments"]["entity_id"] for c in write.calls] == ["light.lamp"]


@pytest.mark.parametrize(
    ("text", "domain", "entity_id", "name"),
    [
        ("turn off the air conditioner", "climate", "climate.ac", "מזגן"),
        ("shut off the TV", "media_player", "media_player.tv", "טלוויזיה"),
        ("disable the light", "light", "light.lamp", "מנורה"),
        ("תעשה לי טובה ותכבה את האור", "light", "light.lamp", "מנורה"),
        ("turn off the light bulb", "light", "light.lamp", "מנורה"),
        ("turn off the light in the room", "light", "light.lamp", "מנורה"),
        ("turn off the light over there", "light", "light.lamp", "מנורה"),
        ("תכבה את האור בחדר", "light", "light.lamp", "מנורה"),
    ],
)
def test_common_phrasings_are_not_mistaken_for_device_names(
    text, domain, entity_id, name
) -> None:
    write = _Write()
    agent, _ = _agent(
        _Search({domain: [_entity(entity_id, name, "on")]}),
        write,
        _Read({entity_id: "off"}),
    )
    result = _run(agent, text)
    assert result.metadata["ha_outcome"] == "verified"
    assert [c["arguments"]["entity_id"] for c in write.calls] == [entity_id]


def test_set_temperature_verb_forms_outside_the_word_lists_still_write() -> None:
    write = _Write()
    agent, _ = _agent(
        _Search({"climate": [_entity("climate.ac", "מזגן", "cool")]}),
        write,
        _Read({"climate.ac": "cool"}, {"climate.ac": 24}),
    )
    result = _run(agent, "תקבע את המזגן על 24")
    assert result.metadata["ha_outcome"] == "verified"
    assert write.calls[0]["arguments"]["data"] == {"temperature": 24.0}


# --- M2b: several devices or an excluded one -> ask, never guess ------------


@pytest.mark.parametrize(
    "text",
    [
        "turn off the kitchen light, not the garage light",
        "תכבה את האור במטבח ולא במוסך",
        "turn off the garage light but not the door light",
        "turn off the garage light except the kitchen one",
        "turn off the TV and the AC",
        "turn off the garage light and the TV",
        "כבה את הטלוויזיה והמזגן",
        "תכבה את האור במוסך ואת האור מעל הדלת",
    ],
)
def test_contrast_and_multi_device_commands_ask_instead_of_guessing(text) -> None:
    write = _Write()
    agent, engine = _agent(
        _Search(
            {
                "media_player": [_entity("media_player.tv", "TV", "on")],
                "climate": [_entity("climate.ac", "AC", "cool")],
            }
        ),
        write,
        _Read({}),
    )
    _assert_refused(_run(agent, text), write, engine, outcome="clarify")


# --- M2c: "it" stops at the latest message about ANY device -----------------


@pytest.mark.parametrize(
    ("turns", "text"),
    [
        (
            [
                ("user", "turn on the garage light"),
                ("assistant", "Turned on the garage light."),
                ("user", "is the front door camera recording?"),
                ("assistant", "Yes, the front door camera is recording."),
            ],
            "turn it off",
        ),
        (
            [
                ("assistant", "האור במוסך דולק"),
                ("user", "מה עם המצלמה בכניסה?"),
                ("assistant", "המצלמה בכניסה פועלת"),
            ],
            "תכבה אותו",
        ),
        (
            [
                ("assistant", "Turned on the garage light."),
                ("assistant", "The front door lock is engaged."),
            ],
            "turn it off",
        ),
        (
            [
                ("assistant", "Turned on the garage light."),
                ("assistant", "The garage door is open and the garage light is on."),
            ],
            "turn it off",
        ),
    ],
)
def test_it_does_not_skip_back_over_a_device_the_router_cannot_control(
    turns, text
) -> None:
    from openjarvis.core.types import Role

    write = _Write()
    agent, engine = _agent(write, _Read({"light.khnyvn_garage_light": "off"}))
    context = _context_with(*((Role(role), content) for role, content in turns))
    result = agent.run(text, context=context)
    _assert_refused(result, write, engine, outcome="clarify")


def test_it_after_an_unmatched_name_reply_has_no_referent() -> None:
    from openjarvis.core.types import Role

    write = _Write()
    agent, engine = _agent(
        _Search({"light": [_entity("light.lamp", "Lamp", "on")]}), write
    )
    first = _run(agent, "turn off the bathroom light")
    context = _context_with(
        (Role.USER, "turn off the bathroom light"), (Role.ASSISTANT, first.content)
    )
    result = agent.run("turn it off", context=context)
    _assert_refused(result, write, engine, outcome="clarify")


# --- M3: no known noun must not mean "hand it to the model" -----------------


@pytest.mark.parametrize(
    "text",
    [
        "אל תכבה את התנור",
        "don't turn off the oven",
        "turn off everything at 10pm",
        "remind me to turn off the oven at 6",
        "אל תפתח את הדלת",
        "close the garage door tomorrow",
        "never turn off the Xbox",
    ],
)
def test_negation_and_deferral_without_a_known_noun_never_reach_the_model(
    text,
) -> None:
    write = _Write()
    agent, engine = _agent(_house(), write, _Read({}))
    _assert_refused(_run(agent, text), write, engine)


def test_mixed_on_and_off_without_a_noun_asks_which() -> None:
    write = _Write()
    agent, engine = _agent(_house(), write, _Read({}))
    _assert_refused(_run(agent, "כבה והדלק"), write, engine, outcome="clarify")


@pytest.mark.parametrize(
    "text",
    [
        "what's the weather like today?",
        "how do I turn on dark mode in Chrome?",
        "is the garage light on?",
        "מי כבה את האור?",
        "האם האור כבה?",
        "מה השעה?",
        "hello",
    ],
)
def test_ordinary_chat_is_not_intercepted_by_the_router(text) -> None:
    agent, _ = _agent(_house(), _Write(), _Read({}))
    assert agent._try_home_command(text) is None


# --- Review round 2 -----------------------------------------------------------


def _household():
    """Known devices in several rooms, all switched on."""
    e = _entity
    return _Search(
        {
            "light": [e("light.khnyvn_garage_light", "Garage", "on", "מוסך")],
            "switch": [
                e("switch.slvn_channel_1_switch", "פס לד סלון", "on", "סלון"),
                e("switch.mtbkh_channel_2_switch", "תאורה מעל האי", "on", "מטבח"),
                e("switch.mtbkh_channel_1_switch", "האור מעל הדלת", "on", "כניסה"),
            ],
            "climate": [e("climate.midea_3", "מזגן סלון", "cool", "סלון")],
            "media_player": [e("media_player.tv", "טלוויזיה", "on", "סלון")],
        }
    )


def _lamp(state="on"):
    return _Search({"light": [_entity("light.lamp", "Lamp", state)]})


class _PartlyFailingSearch(_Search):
    def __init__(self, entities_by_domain: dict, broken: set) -> None:
        super().__init__(entities_by_domain)
        self.broken = broken

    def execute(self, **params) -> ToolResult:
        if params.get("domain_filter") in self.broken:
            self.calls.append(params)
            return ToolResult(tool_name="ha_search", content="boom", success=False)
        return super().execute(**params)


@pytest.mark.parametrize(
    "text",
    [
        "כבה את המצלמה בסלון",
        "turn off the speaker in the living room",
        "תדליק את האור מעל השולחן",
    ],
)
def test_an_unlisted_device_never_turns_into_the_room_device(text) -> None:
    write = _Write()
    agent, engine = _agent(_household(), write, _Read({}))
    _assert_refused(_run(agent, text), write, engine, outcome="not_found")


def test_the_room_word_alone_never_carries_an_unlisted_device() -> None:
    write = _Write()
    agent, engine = _agent(
        _Search(
            {
                "switch": [
                    _entity("switch.strip", "Living Room Strip", "on", "living room")
                ],
                "climate": [
                    _entity("climate.ac", "Living Room AC", "cool", "living room")
                ],
                "media_player": [
                    _entity("media_player.tv", "Living Room TV", "on", "living room")
                ],
            }
        ),
        write,
        _Read({}),
    )
    result = _run(agent, "turn off the speaker in the living room")
    _assert_refused(result, write, engine, outcome="not_found")
    assert "speaker" in result.content


def test_an_unlisted_device_is_refused_even_without_a_search_tool() -> None:
    write = _Write()
    agent, engine = _agent(write, _Read({}))
    result = _run(agent, "כבה את המצלמה בסלון")
    _assert_refused(result, write, engine, outcome="not_found")
    assert "מצלמה" in result.content


def test_every_naming_word_must_match_not_just_one_of_them() -> None:
    write = _Write()
    agent, engine = _agent(
        _Search({"light": [_entity("light.main", "Main Light", "on", "hall")]}),
        write,
        _Read({}),
    )
    result = _run(agent, "turn off the main bathroom light")
    _assert_refused(result, write, engine, outcome="not_found")
    assert "bathroom" in result.content


def test_a_number_that_names_the_device_still_selects_it() -> None:
    write = _Write()
    agent, _ = _agent(
        _Search(
            {
                "light": [
                    _entity("light.room10", "Room 10 Light", "on", "room 10"),
                    _entity("light.hall", "Hall Light", "on", "hall"),
                ]
            }
        ),
        write,
        _Read({"light.room10": "off"}),
    )
    result = _run(agent, "turn off the light in room 10")
    assert result.metadata["ha_outcome"] == "verified"
    assert [c["arguments"]["entity_id"] for c in write.calls] == ["light.room10"]


def test_lights_in_the_living_room_still_work() -> None:
    write = _Write()
    agent, _ = _agent(
        _Search(
            {
                "light": [
                    _entity("light.lamp", "מנורה", "on", "סלון"),
                    _entity("light.other", "פס לד", "off", "מטבח"),
                ]
            }
        ),
        write,
        _Read({"light.lamp": "off"}),
    )
    result = _run(agent, "turn off the lights in the living room")
    assert result.metadata["ha_outcome"] == "verified"
    assert [c["arguments"]["entity_id"] for c in write.calls] == ["light.lamp"]


@pytest.mark.parametrize(
    "text",
    [
        "turn off everything and leave the living room AC on",
        "תכבה הכל ותשאיר את מזגן הסלון",
        "תכבה הכל בלי מזגן הסלון",
    ],
)
def test_everything_together_with_a_named_device_asks_instead_of_guessing(text) -> None:
    write = _Write()
    agent, engine = _agent(_household(), write, _Read({}))
    _assert_refused(_run(agent, text), write, engine, outcome="clarify")


@pytest.mark.parametrize(
    "text",
    [
        "אי אפשר לכבות את התאורה",
        "he said turn off the garage light",
        "הוא אמר לכבות את האור במוסך",
    ],
)
def test_impossible_and_reported_requests_never_write(text) -> None:
    write = _Write()
    agent, engine = _agent(_household(), write, _Read({}))
    _assert_refused(_run(agent, text), write, engine)


def test_a_known_name_with_an_extra_unplaced_word_is_not_guessed() -> None:
    write = _Write()
    agent, engine = _agent(write, _Read({"light.khnyvn_garage_light": "off"}))
    result = _run(agent, "turn off the garage light for the dog")
    _assert_refused(result, write, engine, outcome="not_found")
    assert "dog" in result.content


def test_island_light_alias_still_resolves_by_its_own_phrase() -> None:
    write = _Write()
    agent, _ = _agent(write, _Read({"switch.mtbkh_channel_2_switch": "off"}))
    result = _run(agent, "תכבה את התאורה מעל האי")
    assert result.metadata["ha_outcome"] == "verified"
    assert write.calls[0]["arguments"]["entity_id"] == "switch.mtbkh_channel_2_switch"


def test_switch_it_off_binds_to_the_device_just_discussed() -> None:
    from openjarvis.core.types import Role

    write = _Write()
    agent, _ = _agent(
        _Search(
            {
                "climate": [_entity("climate.ac", "מזגן", "cool")],
                "switch": [_entity("switch.lone", "Lone plug", "on")],
            }
        ),
        write,
        _Read({"climate.ac": "off"}),
    )
    context = _context_with(
        (Role.USER, "מה מצב המזגן?"), (Role.ASSISTANT, "המזגן פועל על קירור")
    )
    result = agent.run("switch it off", context=context)
    assert result.metadata["ha_outcome"] == "verified"
    assert [c["arguments"]["entity_id"] for c in write.calls] == ["climate.ac"]


@pytest.mark.parametrize(
    ("text", "domain", "entity_id", "name"),
    [
        ("switch off the garage light", "light", "light.khnyvn_garage_light", "Garage"),
        ("switch off the TV", "media_player", "media_player.tv", "TV"),
    ],
)
def test_switch_as_a_verb_is_not_a_second_device(text, domain, entity_id, name) -> None:
    write = _Write()
    agent, _ = _agent(
        _Search({domain: [_entity(entity_id, name, "on")]}),
        write,
        _Read({entity_id: "off"}),
    )
    result = _run(agent, text)
    assert result.metadata["ha_outcome"] == "verified"
    assert [c["arguments"]["entity_id"] for c in write.calls] == [entity_id]


def test_a_statement_about_a_switch_is_not_a_command() -> None:
    write = _Write()
    agent, _ = _agent(
        _Search({"switch": [_entity("switch.plug", "Plug", "on")]}), write, _Read({})
    )
    assert agent._try_home_command("the switch is off") is None
    assert write.calls == []


@pytest.mark.parametrize(
    "text",
    ["hey jarvis should I turn off the AC", "jarvis can I turn off the light"],
)
def test_greeting_prefixed_questions_never_write(text) -> None:
    write = _Write()
    agent, engine = _agent(_household(), write, _Read({}))
    _assert_refused(_run(agent, text), write, engine)


@pytest.mark.parametrize(
    "text",
    [
        "שלא תכבה את האור במוסך",
        "make sure the living room AC doesn't turn off",
        "I can't turn off the AC",
        "the TV won't turn on",
        "תכבה את האור במוסך לא עכשיו",
        "אַל תכבה את האור במוסך",
    ],
)
def test_negation_gaps_never_write(text) -> None:
    write = _Write()
    agent, engine = _agent(_household(), write, _Read({}))
    _assert_refused(_run(agent, text), write, engine)


@pytest.mark.parametrize(
    "text",
    [
        "turn off the garage light at ten",
        "תכבה את האור במוסך בעשר",
        "תדליק את האור במוסך לשעה",
        "set the AC to 24 at 10",
        "תעלה את המזגן ל-24 בשעה 10",
    ],
)
def test_spelled_and_bare_times_never_write(text) -> None:
    write = _Write()
    agent, engine = _agent(_household(), write, _Read({}))
    _assert_refused(_run(agent, text), write, engine)


@pytest.mark.parametrize("text", ["האור כבה", "המזגן כבה", "האורות כבו"])
def test_hebrew_past_tense_statements_never_write(text) -> None:
    write = _Write()
    agent, _ = _agent(_household(), write, _Read({}))
    assert agent._try_home_command(text) is None
    assert write.calls == []


@pytest.mark.parametrize("text", ["כבה את האור במוסך", "בבקשה כבה את האור במוסך"])
def test_hebrew_imperative_off_still_writes(text) -> None:
    write = _Write()
    agent, _ = _agent(write, _Read({"light.khnyvn_garage_light": "off"}))
    assert _run(agent, text).metadata["ha_outcome"] == "verified"
    assert len(write.calls) == 1


def _memory_blocks(*extra):
    from openjarvis.core.types import Role

    context = _context_with((Role.ASSISTANT, "הדלקתי את האור במוסך."))
    for message in extra:
        context.conversation.add(message)
    return context


def test_it_never_binds_to_a_system_memory_block() -> None:
    from openjarvis.core.types import Message, Role

    write = _Write()
    agent, _ = _agent(write, _Read({"light.khnyvn_garage_light": "off"}))
    context = _memory_blocks(
        Message(role=Role.SYSTEM, content="Remembered: the TV is in the living room.")
    )
    result = agent.run("turn it off", context=context)
    assert result.metadata["ha_outcome"] == "verified"
    assert [c["arguments"]["entity_id"] for c in write.calls] == [
        "light.khnyvn_garage_light"
    ]


def test_it_never_binds_to_a_message_flagged_as_memory_context() -> None:
    from openjarvis.core.types import Message, Role

    write = _Write()
    agent, _ = _agent(write, _Read({"light.khnyvn_garage_light": "off"}))
    context = _memory_blocks(
        Message(
            role=Role.USER,
            content="Memory: the AC is in the living room.",
            metadata={"memory_context": True},
        )
    )
    agent.run("turn it off", context=context)
    assert [c["arguments"]["entity_id"] for c in write.calls] == [
        "light.khnyvn_garage_light"
    ]


def test_it_has_no_referent_when_only_a_memory_block_names_a_device() -> None:
    from openjarvis.core.types import Message, Role

    write = _Write()
    agent, engine = _agent(write, _Read({}))
    context = AgentContext(metadata={"requester_id": OWNER})
    context.conversation.add(
        Message(role=Role.SYSTEM, content="Remembered: the TV is in the living room.")
    )
    _assert_refused(
        agent.run("turn it off", context=context), write, engine, outcome="clarify"
    )


@pytest.mark.parametrize(
    "text", ["good night, turn off everything", "ג'רוויס, כבה הכל"]
)
def test_a_greeting_does_not_block_a_house_wide_shutdown(text) -> None:
    write = _Write()
    agent, _ = _agent(
        _Search({"light": [_entity("light.khnyvn_garage_light", "Garage", "on")]}),
        write,
        _Read({"light.khnyvn_garage_light": "off"}),
    )
    result = _run(agent, text)
    assert result.metadata["ha_outcome"] == "verified"
    assert [c["arguments"]["entity_id"] for c in write.calls] == [
        "light.khnyvn_garage_light"
    ]


@pytest.mark.parametrize(
    "text",
    [
        "turn off the light pls",
        "turn off the light real quick",
        "יאללה תכבה את האור",
        "תכבה את האור מיד",
        "תכבה את האור בשעה זו",
        "turn off every light",
        "turn off the light at once",
        "turn off the light as soon as possible",
    ],
)
def test_fillers_and_false_deferrals_no_longer_block_a_command(text) -> None:
    write = _Write()
    agent, _ = _agent(_lamp("on"), write, _Read({"light.lamp": "off"}))
    result = _run(agent, text)
    assert result.metadata["ha_outcome"] == "verified"
    assert [c["arguments"]["entity_id"] for c in write.calls] == ["light.lamp"]


def test_turn_on_the_light_for_the_kids_is_a_command() -> None:
    write = _Write()
    agent, _ = _agent(_lamp("off"), write, _Read({"light.lamp": "on"}))
    result = _run(agent, "turn on the light for the kids")
    assert result.metadata["ha_outcome"] == "verified"
    assert write.calls[0]["arguments"]["service"] == "turn_on"


def test_a_night_lamp_is_not_tonight() -> None:
    write = _Write()
    agent, _ = _agent(
        _Search({"light": [_entity("light.night", "מנורת הלילה", "off", "חדר")]}),
        write,
        _Read({"light.night": "on"}),
    )
    result = _run(agent, "תדליק את מנורת הלילה")
    assert result.metadata["ha_outcome"] == "verified"
    assert write.calls[0]["arguments"]["entity_id"] == "light.night"


def test_plural_imperatives_write_and_negated_ones_do_not() -> None:
    write = _Write()
    agent, engine = _agent(_lamp("on"), write, _Read({"light.lamp": "off"}))
    assert _run(agent, "תכבו את האור").metadata["ha_outcome"] == "verified"
    assert len(write.calls) == 1
    write.calls.clear()
    _assert_refused(_run(agent, "אל תדליקו את האור"), write, engine)


@pytest.mark.parametrize(
    "text",
    [
        "should I turn off the Xbox?",
        "what if I turn off the AC",
        "should I turn it off?",
    ],
)
def test_proposals_and_hypotheticals_get_a_no_write_reply(text) -> None:
    write = _Write()
    agent, engine = _agent(_household(), write, _Read({}))
    _assert_refused(_run(agent, text), write, engine)


@pytest.mark.parametrize(
    ("text", "claim", "note"),
    [
        (
            "turn off everything",
            "Turned off all active devices",
            "couldn't check: air conditioners",
        ),
        ("תכבה הכל", "כל המכשירים", "לא הצלחתי לבדוק: מזגנים"),
    ],
)
def test_house_wide_shutdown_says_which_domains_it_could_not_check(
    text, claim, note
) -> None:
    write = _Write()
    agent, _ = _agent(
        _PartlyFailingSearch(
            {"light": [_entity("light.khnyvn_garage_light", "Garage", "on")]},
            {"climate"},
        ),
        write,
        _Read({"light.khnyvn_garage_light": "off"}),
    )
    result = _run(agent, text)
    assert result.metadata["ha_outcome"] == "partial"
    assert claim not in result.content
    assert note in result.content
    assert [c["arguments"]["entity_id"] for c in write.calls] == [
        "light.khnyvn_garage_light"
    ]
