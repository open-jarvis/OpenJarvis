"""OrchestratorAgent — multi-turn agent with tool-calling loop.

Supports two modes:

- **function_calling** (default): Uses OpenAI-format tool definitions and
  parses ``tool_calls`` from the engine response.
- **structured**: Uses a THOUGHT/TOOL/INPUT/FINAL_ANSWER text format
  (like ReAct) with a canonical system prompt from the orchestrator
  prompt registry.  This is the format used by the SFT/GRPO training
  pipelines, making the Orchestrator a distinctive trainable agent type.
"""

from __future__ import annotations

import concurrent.futures
import contextvars
import json
import logging
import re
import time
from typing import Any, Callable, List, Optional

from openjarvis.agents._ha_commands import HomeCommandMixin
from openjarvis.agents._stubs import AgentContext, AgentResult, ToolUsingAgent
from openjarvis.agents._utility_commands import UtilityCommandMixin, is_timeout_error
from openjarvis.core.events import EventBus
from openjarvis.core.registry import AgentRegistry
from openjarvis.core.types import (
    Message,
    Role,
    ToolCall,
    ToolResult,
    extract_current_turn,
)
from openjarvis.engine._stubs import InferenceEngine
from openjarvis.tools._stubs import BaseTool

logger = logging.getLogger(__name__)

# Real devices need a moment to report a new state after a write, so the
# verification read waits this long; one retry bounds the total wait.
_HA_SETTLE_SECONDS = 5.0
_HA_VERIFY_READS = 2


def _protocol_marker_view(text: str) -> str:
    """Mask fenced THOUGHT/INPUT examples without changing character offsets."""
    field = ""
    fence: tuple[str, int] | None = None
    lines = []
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip(" \t")
        if fence is not None:
            char, length = fence
            if re.fullmatch(
                rf"{re.escape(char)}{{{length},}}[ \t]*", stripped.rstrip("\r\n")
            ):
                fence = None
            else:
                line = re.sub(r"[^\r\n]", " ", line)
        else:
            marker = re.match(
                r"(THOUGHT|TOOL|INPUT|FINAL[_ ]?ANSWER):[ \t]*",
                stripped,
                re.IGNORECASE,
            )
            if marker:
                field = marker.group(1).upper()
                stripped = stripped[marker.end() :]
            if field in {"THOUGHT", "INPUT"}:
                opening = re.match(r"(`{3,}|~{3,})", stripped)
                if opening:
                    value = opening.group(1)
                    fence = (value[0], len(value))
        lines.append(line)
    return "".join(lines)


@AgentRegistry.register("orchestrator")
class OrchestratorAgent(UtilityCommandMixin, HomeCommandMixin, ToolUsingAgent):
    """Multi-turn agent that routes between tools and the LLM.

    Implements a tool-calling loop:
    1. Send messages with tool definitions to the engine.
    2. If the response contains tool_calls, execute them and loop.
    3. If no tool_calls, return the final answer.
    4. Stop after ``max_turns`` iterations.

    In **structured** mode the agent instead uses a
    ``THOUGHT: / TOOL: / INPUT: / FINAL_ANSWER:`` text protocol
    identical to the format used by the orchestrator SFT/GRPO
    training pipelines.
    """

    agent_id = "orchestrator"
    _default_temperature = 0.7
    _default_max_tokens = 1024
    _default_max_turns = 10

    def __init__(
        self,
        engine: InferenceEngine,
        model: str,
        *,
        tools: Optional[List[BaseTool]] = None,
        bus: Optional[EventBus] = None,
        max_turns: Optional[int] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        mode: str = "function_calling",
        system_prompt: Optional[str] = None,
        prompt_builder: Optional[Any] = None,
        parallel_tools: bool = True,
        interactive: bool = False,
        confirm_callback=None,
        capability_policy: Optional[Any] = None,
        agent_id: Optional[str] = None,
        rate_limiter: Optional[Any] = None,
        before_tool_call: Optional[Callable[[str, dict[str, Any]], bool]] = None,
    ) -> None:
        super().__init__(
            engine,
            model,
            tools=tools,
            bus=bus,
            max_turns=max_turns,
            temperature=temperature,
            max_tokens=max_tokens,
            interactive=interactive,
            confirm_callback=confirm_callback,
            prompt_builder=prompt_builder,
            capability_policy=capability_policy,
            agent_id=agent_id,
            rate_limiter=rate_limiter,
        )
        self._mode = mode
        self._system_prompt = system_prompt
        self._parallel_tools = parallel_tools
        self._before_tool_call = before_tool_call

    def run(
        self,
        input: str,
        context: Optional[AgentContext] = None,
        **kwargs: Any,
    ) -> AgentResult:
        from openjarvis.tools.request_context import execution_deadline

        with execution_deadline(kwargs.get("timeout")) as deadline:
            request_kwargs = dict(kwargs)
            request_kwargs["_execution_deadline"] = deadline
            if self._mode == "structured":
                return self._run_structured(input, context, **request_kwargs)
            return self._run_function_calling(input, context, **request_kwargs)

    # ------------------------------------------------------------------
    # Governance hook
    # ------------------------------------------------------------------

    @staticmethod
    def _governance_denial(tool_name: str, reason: str) -> ToolResult:
        return ToolResult(
            tool_name=tool_name,
            content=(
                f"[Governance] Tool '{tool_name}' was not approved ({reason}). "
                "Adjust your plan and try a different approach."
            ),
            success=False,
        )

    def _check_tool_allowed(self, tc: ToolCall) -> Optional[ToolResult]:
        """Call before_tool_call hook if set.

        Returns None to allow execution, or a denial ToolResult to inject
        instead of running the tool. Only a literal ``True`` allows; any other
        return value (including truthy non-bools such as ``"deny"`` or a
        decision object), invalid arguments, and hook failures deny execution
        so a governance integration cannot fail open.
        """
        if self._before_tool_call is None:
            return None

        try:
            tool_args = json.loads(tc.arguments) if tc.arguments else {}
        except (json.JSONDecodeError, TypeError):
            return self._governance_denial(tc.name, "invalid tool arguments")
        if not isinstance(tool_args, dict):
            return self._governance_denial(tc.name, "tool arguments are not an object")

        try:
            set_requester = getattr(
                self._before_tool_call,
                "set_requester",
                None,
            )
            if callable(set_requester):
                set_requester(getattr(tc, "requester_id", ""))
            try:
                allowed = self._before_tool_call(tc.name, tool_args)
            finally:
                if callable(set_requester):
                    set_requester("")
        except Exception:
            logger.exception("before_tool_call hook failed for tool %s", tc.name)
            return self._governance_denial(tc.name, "governance check failed")
        if isinstance(allowed, ToolResult):
            return allowed
        if allowed is True:
            return None
        if not isinstance(allowed, bool):
            logger.warning(
                "before_tool_call hook returned non-bool %s for tool %s; denying",
                type(allowed).__name__,
                tc.name,
            )
        return self._governance_denial(tc.name, "policy denied the call")

    # ------------------------------------------------------------------
    # Structured mode (THOUGHT/TOOL/INPUT/FINAL_ANSWER)
    # ------------------------------------------------------------------

    def _run_structured(
        self,
        input: str,
        context: Optional[AgentContext] = None,
        **kwargs: Any,
    ) -> AgentResult:
        self._emit_turn_start(input)
        overall_timeout = kwargs.get("timeout")
        deadline = kwargs.get("_execution_deadline")
        try:
            timeout_seconds = (
                float(overall_timeout) if overall_timeout is not None else 0.0
            )
        except (TypeError, ValueError):
            timeout_seconds = 0.0

        def _remaining_timeout() -> float:
            if deadline is None:
                return 0.0
            return max(0.0, float(deadline) - time.monotonic())

        def _deadline_reached() -> bool:
            return deadline is not None and time.monotonic() >= float(deadline)

        # Build system prompt
        if self._system_prompt:
            sys_prompt = self._system_prompt
        else:
            from openjarvis.learning.intelligence.orchestrator.prompt_registry import (
                build_system_prompt,
            )

            sys_prompt = build_system_prompt(tools=self._tools)

        messages = self._build_messages(input, context, system_prompt=sys_prompt)

        all_tool_results: list[ToolResult] = []
        turns = 0

        for _turn in range(self._max_turns):
            turns += 1
            if _deadline_reached():
                return self._timeout_result(
                    input,
                    timeout_seconds,
                    all_tool_results,
                    turns,
                )

            if self._loop_guard:
                messages = self._loop_guard.compress_context(messages)

            gen_kwargs: dict[str, Any] = {}
            if deadline is not None:
                remaining = _remaining_timeout()
                if remaining <= 0:
                    return self._timeout_result(
                        input,
                        timeout_seconds,
                        all_tool_results,
                        turns,
                    )
                gen_kwargs["timeout"] = remaining
            else:
                request_timeout = kwargs.get("timeout")
                if request_timeout is not None:
                    gen_kwargs["timeout"] = request_timeout
            try:
                result = self._generate(messages, **gen_kwargs)
            except Exception as exc:
                if deadline is not None and is_timeout_error(exc):
                    return self._timeout_result(
                        input,
                        timeout_seconds,
                        all_tool_results,
                        turns,
                    )
                raise
            content = self._check_continuation(
                result,
                messages,
                **gen_kwargs,
            )
            if result.get("_continuation_timed_out"):
                return self._timeout_result(
                    input,
                    timeout_seconds,
                    all_tool_results,
                    turns,
                )
            if result.get("_continuation_timed_out"):
                return self._timeout_result(
                    input,
                    timeout_seconds,
                    all_tool_results,
                    turns,
                )
            content = self._strip_think_tags(content)

            parsed = self._parse_structured_response(content)

            # FINAL_ANSWER -> done
            if parsed["final_answer"]:
                self._emit_turn_end(turns=turns)
                return AgentResult(
                    content=parsed["final_answer"],
                    tool_results=all_tool_results,
                    turns=turns,
                )

            # TOOL -> execute
            if parsed["tool"]:
                messages.append(Message(role=Role.ASSISTANT, content=content))

                tool_call = ToolCall(
                    id=f"orch_{turns}",
                    name=parsed["tool"],
                    arguments=self._normalize_structured_tool_input(
                        parsed["tool"],
                        parsed["input"],
                    ),
                    requester_id=(
                        context.metadata.get("requester_id", "")
                        if context is not None
                        else ""
                    ),
                    chat_id=(
                        context.metadata.get("chat_id", "")
                        if context is not None
                        else ""
                    ),
                    correlation_id=(
                        context.metadata.get("correlation_id", "")
                        if context is not None
                        else ""
                    ),
                    owner_id=(
                        context.metadata.get("owner_id", "")
                        if context is not None
                        else ""
                    ),
                )
                denial = self._check_tool_allowed(tool_call)
                if denial is not None:
                    tool_result = denial
                else:
                    # Same loop-guard check as function-calling mode: without
                    # it a model repeating one call was only stopped by
                    # max_turns.
                    verdict = (
                        self._loop_guard.check_call(tool_call.name, tool_call.arguments)
                        if self._loop_guard
                        else None
                    )
                    if verdict is not None and verdict.blocked:
                        tool_result = ToolResult(
                            tool_name=tool_call.name,
                            content=f"Loop guard: {verdict.reason}",
                            success=False,
                        )
                    else:
                        remaining = _remaining_timeout()
                        if deadline is not None and remaining <= 0:
                            return self._timeout_result(
                                input,
                                timeout_seconds,
                                all_tool_results,
                                turns,
                            )
                        tool_result = self._executor.execute(
                            tool_call,
                            timeout_override=(
                                remaining if deadline is not None else None
                            ),
                        )
                all_tool_results.append(tool_result)

                if tool_result.success:
                    observation = f"Observation: {tool_result.content}"
                else:
                    observation = (
                        f"Observation: Tool '{tool_result.tool_name}' failed: "
                        f"{tool_result.content}"
                    )
                messages.append(Message(role=Role.USER, content=observation))
                continue

            # Neither -> treat content as final answer
            self._emit_turn_end(turns=turns)
            return AgentResult(
                content=content,
                tool_results=all_tool_results,
                turns=turns,
            )

        # Max turns exceeded
        return self._max_turns_result(all_tool_results, turns)

    def _normalize_structured_tool_input(
        self,
        tool_name: str,
        raw_input: str,
    ) -> str:
        """Map unambiguous structured text input to a string parameter."""
        if not raw_input:
            return "{}"

        try:
            parsed_input = json.loads(raw_input)
        except json.JSONDecodeError:
            invalid_json = True
            string_value = raw_input
        else:
            invalid_json = False
            if isinstance(parsed_input, dict):
                return raw_input
            # INPUT is a text protocol. A non-object JSON value such as 42,
            # true, null, or [1, 2] may still be the intended text for a tool's
            # string parameter. Quoted JSON strings are decoded to remove only
            # their surrounding quotes; other values retain their source text.
            string_value = parsed_input if isinstance(parsed_input, str) else raw_input

        tool_spec = None
        for candidate in reversed(self._tools):
            candidate_spec = candidate.spec
            if candidate_spec.name == tool_name:
                tool_spec = candidate_spec
                break
        if tool_spec is None:
            return raw_input

        parameters = tool_spec.parameters
        parameter_container_type = parameters.get("type")
        if parameter_container_type not in (None, "object"):
            return raw_input

        properties = parameters.get("properties", {})
        required = parameters.get("required", [])
        if not isinstance(properties, dict) or not isinstance(required, list):
            return raw_input

        if len(required) == 1 and required[0] in properties:
            parameter_name = required[0]
        elif not required and len(properties) == 1:
            parameter_name = next(iter(properties))
        else:
            return raw_input

        parameter_schema = properties[parameter_name]
        if not isinstance(parameter_schema, dict):
            return raw_input
        parameter_type = parameter_schema.get("type")
        accepts_string = parameter_type == "string" or (
            isinstance(parameter_type, list) and "string" in parameter_type
        )
        if not accepts_string:
            return raw_input

        allow_object_text = (
            tool_spec.metadata.get("structured_allow_object_text") is True
        )
        starts_like_object = raw_input.lstrip("\ufeff \t\r\n").startswith("{")
        if invalid_json and starts_like_object and not allow_object_text:
            return raw_input

        return json.dumps({parameter_name: string_value})

    @staticmethod
    def _parse_structured_response(text: str) -> dict:
        """Parse THOUGHT/TOOL/INPUT/FINAL_ANSWER from model output."""
        result = {
            "thought": "",
            "tool": "",
            "input": "",
            "final_answer": "",
        }
        markers = _protocol_marker_view(text)

        def field_value(match: re.Match) -> str:
            start, end = match.span(1)
            return text[start:end].strip()

        next_field = r"(?=^[ \t]*(?:THOUGHT|TOOL|INPUT|FINAL[_ ]?ANSWER):|\Z)"
        flags = re.DOTALL | re.IGNORECASE | re.MULTILINE
        thought_match = re.search(
            rf"^[ \t]*THOUGHT:[ \t]*(.*?){next_field}",
            markers,
            flags,
        )
        if thought_match:
            result["thought"] = field_value(thought_match)

        # Field markers only count at the start of a line. Unanchored, prose
        # inside THOUGHT such as "I need a tool: search" or "before the final
        # answer: ..." was parsed as a real TOOL / FINAL_ANSWER field.
        final_match = re.search(
            r"^[ \t]*FINAL[_ ]?ANSWER:[ \t]*(.*)",
            markers,
            flags,
        )
        if final_match:
            result["final_answer"] = field_value(final_match)
            return result

        tool_match = re.search(
            r"^[ \t]*TOOL:[ \t]*([^\r\n]*)",
            markers,
            re.IGNORECASE | re.MULTILINE,
        )
        if tool_match:
            result["tool"] = field_value(tool_match)

        input_match = re.search(
            rf"^[ \t]*INPUT:[ \t]*(.*?){next_field}",
            markers,
            flags,
        )
        if input_match:
            result["input"] = field_value(input_match)

        return result

    # ------------------------------------------------------------------
    # Function-calling mode (original behaviour)
    # ------------------------------------------------------------------

    def _try_home_assistant_read(
        self,
        input_text: str,
        context: Optional[AgentContext] = None,
        timeout_override: Optional[float] = None,
    ) -> Optional[AgentResult]:
        """Handle live Home Assistant state reads outside the LLM loop."""
        input_text = extract_current_turn(input_text)
        try:
            from openjarvis.smart_home.policy import (
                filter_homeassistant_appliances,
                format_climate_temperature_summary,
                format_homeassistant_active_summary,
                homeassistant_entity_in_room,
                idle_homeassistant_media,
                infer_homeassistant_read_domains,
                infer_homeassistant_room,
                is_active_homeassistant_state,
                is_temperature_query,
                looks_like_homeassistant_follow_up,
                looks_like_homeassistant_read,
                parse_homeassistant_search_entities,
                resolve_homeassistant_follow_up_context,
            )
        except Exception:
            return None
        resolved_context: dict[str, Any] = {}
        if not looks_like_homeassistant_read(input_text):
            prior_messages = (
                context.conversation.messages[-6:] if context is not None else None
            )
            if not looks_like_homeassistant_follow_up(input_text, prior_messages):
                return None
            resolved_context = resolve_homeassistant_follow_up_context(
                input_text,
                prior_messages,
            )

        entity_match = re.search(
            r"\b(?:light|switch|climate|sensor|binary_sensor|automation|"
            r"cover|fan|media_player|alarm_control_panel|lock)\.[a-zA-Z0-9_-]+\b",
            input_text,
        )
        if entity_match is None and resolved_context:
            unique_entity_id = str(
                resolved_context.get("unique_entity_id") or ""
            ).strip()
            if unique_entity_id:
                entity_match = re.search(
                    re.escape(unique_entity_id),
                    unique_entity_id,
                )
        if (
            entity_match is None
            and resolved_context
            and bool(resolved_context.get("ambiguous"))
            and bool(resolved_context.get("pronoun"))
        ):
            hebrew = bool(re.search(r"[א-ת]", input_text))
            return AgentResult(
                content=(
                    "לא ברור לאיזה מכשיר או ישות הכוונה. ציין בדיוק למשל "
                    '"המזגן בסלון" או "האור במטבח".'
                    if hebrew
                    else "It is unclear which device or entity you mean. "
                    "Please specify, for example 'the living-room air conditioner' "
                    "or 'the kitchen light'."
                ),
                tool_results=[],
                turns=1,
                metadata={"home_assistant_read": True},
            )
        if entity_match is not None:
            entity_id = entity_match.group(0)
            read_proxy = None
            for tool in self._tools:
                spec = getattr(tool, "spec", None)
                if getattr(spec, "name", "") == "ha_call_read_tool":
                    read_proxy = tool
                    break
            if read_proxy is None:
                return None
            read_call = ToolCall(
                id=f"ha_read_{entity_id}",
                name="ha_call_read_tool",
                arguments=json.dumps(
                    {
                        "name": "ha_get_state",
                        "arguments": {"entity_id": entity_id},
                    },
                    ensure_ascii=False,
                ),
                requester_id=(
                    context.metadata.get("requester_id", "")
                    if context is not None
                    else ""
                ),
                chat_id=(
                    context.metadata.get("chat_id", "") if context is not None else ""
                ),
                correlation_id=(
                    context.metadata.get("correlation_id", "")
                    if context is not None
                    else ""
                ),
                owner_id=(
                    context.metadata.get("owner_id", "") if context is not None else ""
                ),
            )
            result = self._executor.execute(
                read_call,
                timeout_override=timeout_override,
            )
            if not result.success:
                return AgentResult(
                    content=f"לא הצלחתי לקרוא את המצב של {entity_id}.",
                    tool_results=[result],
                    turns=1,
                    metadata={"home_assistant_read": True},
                )
            payload: Any = result.content
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except (json.JSONDecodeError, TypeError):
                    payload = {}
            data = payload.get("data", payload) if isinstance(payload, dict) else {}
            if not isinstance(data, dict):
                data = {}
            returned_entity_id = str(
                data.get("entity_id")
                or data.get("verified_entity_id")
                or (payload.get("entity_id") if isinstance(payload, dict) else "")
                or (
                    payload.get("verified_entity_id")
                    if isinstance(payload, dict)
                    else ""
                )
            ).strip()
            if not returned_entity_id or returned_entity_id != entity_id:
                return AgentResult(
                    content=f"לא התקבל מזהה ישות מאומת עבור {entity_id}.",
                    tool_results=[result],
                    turns=1,
                    metadata={"home_assistant_read": True},
                )
            state = (
                str(
                    data.get("state")
                    or data.get("verified_state")
                    or (payload.get("state") if isinstance(payload, dict) else "")
                    or (
                        payload.get("verified_state")
                        if isinstance(payload, dict)
                        else ""
                    )
                    or ""
                )
                .strip()
                .lower()
            )
            if not state:
                return AgentResult(
                    content=f"לא התקבל state עבור {entity_id}.",
                    tool_results=[result],
                    turns=1,
                    metadata={"home_assistant_read": True},
                )
            friendly_name = str(
                data.get("friendly_name") or data.get("entity_id") or entity_id
            )
            if is_temperature_query(input_text) and entity_id.startswith("climate."):
                return AgentResult(
                    content=format_climate_temperature_summary(
                        [
                            {
                                "entity_id": entity_id,
                                "friendly_name": friendly_name,
                                "domain": "climate",
                                "state": state,
                            }
                        ],
                        {entity_id: payload},
                        hebrew=bool(re.search(r"[א-ת]", input_text)),
                    ),
                    tool_results=[result],
                    turns=1,
                    metadata={"home_assistant_read": True},
                )
            return AgentResult(
                content=f"המצב הנוכחי של **{friendly_name}** הוא **{state}**.",
                tool_results=[result],
                turns=1,
                metadata={"home_assistant_read": True},
            )

        search_tool = None
        for tool in self._tools:
            spec = getattr(tool, "spec", None)
            if getattr(spec, "name", "") == "ha_search":
                search_tool = tool
                break
        if search_tool is None:
            return None

        entities: list[dict] = []
        tool_results: list[ToolResult] = []
        domains = infer_homeassistant_read_domains(input_text)
        room = infer_homeassistant_room(input_text)
        if resolved_context:
            if not room:
                room = str(resolved_context.get("room") or "").strip()
            resolved_domains = tuple(resolved_context.get("domains") or ())
            explicit_domain_markers = (
                "light",
                "אור",
                "תאורה",
                "climate",
                "מזגן",
                "switch",
                "מפסק",
                "sensor",
                "חיישן",
                "tv",
                "טלוויזיה",
                "media",
            )
            if resolved_domains and not any(
                marker in input_text.lower() for marker in explicit_domain_markers
            ):
                domains = resolved_domains
        for domain in domains:
            arguments = {
                "query": room,
                "domain_filter": domain,
                "exact_match": False,
                "limit": 100,
                "result_fields": [
                    "entity_id",
                    "friendly_name",
                    "domain",
                    "state",
                    "area",
                ],
            }
            search_call = ToolCall(
                id=f"ha_search_{domain}",
                name="ha_search",
                arguments=json.dumps(arguments, ensure_ascii=False),
                requester_id=(
                    context.metadata.get("requester_id", "")
                    if context is not None
                    else ""
                ),
                chat_id=(
                    context.metadata.get("chat_id", "") if context is not None else ""
                ),
                correlation_id=(
                    context.metadata.get("correlation_id", "")
                    if context is not None
                    else ""
                ),
                owner_id=(
                    context.metadata.get("owner_id", "") if context is not None else ""
                ),
            )
            result = self._executor.execute(
                search_call,
                timeout_override=timeout_override,
            )
            tool_results.append(result)
            if not result.success:
                continue
            entities.extend(parse_homeassistant_search_entities(result.content))

        entities = filter_homeassistant_appliances(entities)
        if room:
            entities = [
                item for item in entities if homeassistant_entity_in_room(item, room)
            ]

        if is_temperature_query(input_text):
            climate_entities = [
                item
                for item in entities
                if str(item.get("domain") or "").strip().lower() == "climate"
                or str(item.get("entity_id") or "").startswith("climate.")
            ]
            if climate_entities:
                read_proxy = None
                for tool in self._tools:
                    spec = getattr(tool, "spec", None)
                    if getattr(spec, "name", "") == "ha_call_read_tool":
                        read_proxy = tool
                        break
                if read_proxy is None:
                    return AgentResult(
                        content="לא הצלחתי לקרוא את נתוני הטמפרטורה כרגע.",
                        tool_results=tool_results,
                        turns=1,
                        metadata={"home_assistant_read": True},
                    )
                payloads: dict[str, Any] = {}
                read_results: list[ToolResult] = []
                for item in climate_entities:
                    entity_id = str(item.get("entity_id") or "").strip()
                    if not entity_id:
                        continue
                    read_call = ToolCall(
                        id=f"ha_temperature_{entity_id}",
                        name="ha_call_read_tool",
                        arguments=json.dumps(
                            {
                                "name": "ha_get_state",
                                "arguments": {"entity_id": entity_id},
                            },
                            ensure_ascii=False,
                        ),
                        requester_id=(
                            context.metadata.get("requester_id", "")
                            if context is not None
                            else ""
                        ),
                        chat_id=(
                            context.metadata.get("chat_id", "")
                            if context is not None
                            else ""
                        ),
                        correlation_id=(
                            context.metadata.get("correlation_id", "")
                            if context is not None
                            else ""
                        ),
                        owner_id=(
                            context.metadata.get("owner_id", "")
                            if context is not None
                            else ""
                        ),
                    )
                    read_result = self._executor.execute(
                        read_call,
                        timeout_override=timeout_override,
                    )
                    read_results.append(read_result)
                    if read_result.success:
                        payloads[entity_id] = read_result.content
                if any(not result.success for result in read_results):
                    return AgentResult(
                        content="לא הצלחתי לאמת את כל נתוני הטמפרטורה כרגע.",
                        tool_results=[*tool_results, *read_results],
                        turns=1,
                        metadata={"home_assistant_read": True},
                    )
                content = format_climate_temperature_summary(
                    climate_entities,
                    payloads,
                    hebrew=bool(re.search(r"[א-ת]", input_text)),
                )
                return AgentResult(
                    content=content,
                    tool_results=[*tool_results, *read_results],
                    turns=1,
                    metadata={"home_assistant_read": True},
                )

        if not entities:
            if any(not result.success for result in tool_results):
                content = "לא הצלחתי לאמת את מצב המכשירים כרגע."
            else:
                content = (
                    "לא נמצאו מכשירים דולקים או פועלים כרגע."
                    if re.search(r"[א-ת]", input_text)
                    else "No active or on devices were found."
                )
            return AgentResult(
                content=content,
                tool_results=tool_results,
                turns=1,
                metadata={"home_assistant_read": True},
            )

        active_entities = [
            item
            for item in entities
            if is_active_homeassistant_state(item.get("state"))
        ]
        unknown_entities = [
            item
            for item in entities
            if str(item.get("state") or "").strip().lower()
            in {"unknown", "unavailable"}
        ]
        content = format_homeassistant_active_summary(
            active_entities,
            unknown_entities,
            hebrew=bool(re.search(r"[א-ת]", input_text)),
            idle_media=idle_homeassistant_media(entities),
        )
        return AgentResult(
            content=content,
            tool_results=tool_results,
            turns=1,
            metadata={"home_assistant_read": True},
        )

    def _run_function_calling(
        self,
        input: str,
        context: Optional[AgentContext] = None,
        **kwargs: Any,
    ) -> AgentResult:
        self._emit_turn_start(input)

        utility = self._try_utility_command(input, context)
        if utility is not None:
            self._emit_turn_end(turns=1, content_length=len(utility.content))
            return utility

        # Deterministic command parsing handles device commands (questions,
        # negation and conditions are rejected there); the earlier regex-based
        # handlers were removed because they lacked those guards.
        ha_action = self._try_home_command(input, context)
        if ha_action is not None:
            self._emit_turn_end(turns=1, content_length=len(ha_action.content))
            return ha_action

        deadline = kwargs.get("_execution_deadline")
        timeout_override = (
            max(0.0, float(deadline) - time.monotonic())
            if deadline is not None
            else None
        )
        ha_read = self._try_home_assistant_read(
            input,
            context,
            timeout_override=timeout_override,
        )
        if ha_read is not None:
            self._emit_turn_end(turns=1, content_length=len(ha_read.content))
            return ha_read

        # Build initial messages
        messages = self._build_messages(
            input,
            context,
            system_prompt=self._system_prompt,
        )

        # Get OpenAI-format tool definitions
        openai_tools = self._executor.get_openai_tools() if self._tools else []

        all_tool_results: list[ToolResult] = []
        turns = 0
        total_prompt_tokens = 0
        total_completion_tokens = 0
        overall_timeout = kwargs.get("timeout")
        try:
            timeout_seconds = (
                float(overall_timeout) if overall_timeout is not None else 0.0
            )
        except (TypeError, ValueError):
            timeout_seconds = 0.0
        deadline = kwargs.get("_execution_deadline")
        if deadline is None and overall_timeout is not None:
            try:
                deadline = time.monotonic() + float(overall_timeout)
            except (TypeError, ValueError):
                deadline = None

        def _remaining_timeout() -> float:
            if deadline is None:
                return 0.0
            return max(0.0, float(deadline) - time.monotonic())

        for _turn in range(self._max_turns):
            turns += 1

            if self._loop_guard:
                messages = self._loop_guard.compress_context(messages)

            # Build generate kwargs
            gen_kwargs: dict[str, Any] = {}
            if openai_tools:
                gen_kwargs["tools"] = openai_tools
            if deadline is not None:
                # One wall-clock budget for the whole message, not per model call.
                remaining = deadline - time.monotonic()
                if remaining < 1.0:
                    return self._timeout_result(
                        input, timeout_seconds, all_tool_results, turns
                    )
                gen_kwargs["timeout"] = remaining
            try:
                result = self._generate(messages, **gen_kwargs)
            except Exception as exc:
                if deadline is not None and is_timeout_error(exc):
                    return self._timeout_result(
                        input, timeout_seconds, all_tool_results, turns
                    )
                raise

            # Accumulate token usage
            usage = result.get("usage", {})
            total_prompt_tokens += usage.get("prompt_tokens", 0)
            total_completion_tokens += usage.get("completion_tokens", 0)

            content = result.get("content", "")
            raw_tool_calls = result.get("tool_calls", [])

            # No tool calls -> check continuation, then final answer
            if not raw_tool_calls:
                content = self._check_continuation(
                    result,
                    messages,
                    **gen_kwargs,
                )
                content = self._strip_think_tags(content)
                raw_tool_calls = result.get("tool_calls", [])
                if not raw_tool_calls:
                    self._emit_turn_end(
                        turns=turns,
                        content_length=len(content),
                    )
                    return AgentResult(
                        content=content,
                        tool_results=all_tool_results,
                        turns=turns,
                        metadata={
                            "prompt_tokens": total_prompt_tokens,
                            "completion_tokens": (total_completion_tokens),
                            "total_tokens": (
                                total_prompt_tokens + total_completion_tokens
                            ),
                        },
                    )

            # Build ToolCall objects from raw dicts
            tool_calls = [
                ToolCall(
                    id=tc.get("id", f"call_{i}"),
                    name=tc.get("name", ""),
                    arguments=tc.get("arguments", "{}"),
                    requester_id=(
                        context.metadata.get("requester_id", "")
                        if context is not None
                        else ""
                    ),
                    chat_id=(
                        context.metadata.get("chat_id", "")
                        if context is not None
                        else ""
                    ),
                    correlation_id=(
                        context.metadata.get("correlation_id", "")
                        if context is not None
                        else ""
                    ),
                    owner_id=(
                        context.metadata.get("owner_id", "")
                        if context is not None
                        else ""
                    ),
                )
                for i, tc in enumerate(raw_tool_calls)
            ]

            # Append assistant message with tool calls
            messages.append(
                Message(
                    role=Role.ASSISTANT,
                    content=content,
                    tool_calls=tool_calls,
                )
            )

            # Execute each tool (with loop guard check) and append results
            if self._parallel_tools and len(tool_calls) > 1:
                # Governance callbacks often wrap stateful policy engines and
                # are not assumed to be thread-safe. Evaluate them in request
                # order before dispatching the approved tool work in parallel.
                results_map: dict[int, tuple[ToolCall, ToolResult]] = {}
                approved_calls: list[ToolCall] = []
                for tc in tool_calls:
                    denial = self._check_tool_allowed(tc)
                    if denial is None:
                        approved_calls.append(tc)
                    else:
                        results_map[id(tc)] = (tc, denial)

                def _exec_tool(tc: ToolCall) -> tuple:
                    if self._loop_guard:
                        verdict = self._loop_guard.check_call(
                            tc.name,
                            tc.arguments,
                        )
                        if verdict.blocked:
                            return tc, ToolResult(
                                tool_name=tc.name,
                                content=f"Loop guard: {verdict.reason}",
                                success=False,
                            )
                    remaining = _remaining_timeout()
                    if deadline is not None and remaining <= 0:
                        return tc, ToolResult(
                            tool_name=tc.name,
                            content=(
                                "Tool execution rejected: the shared request "
                                "deadline has already expired."
                            ),
                            success=False,
                        )
                    return tc, self._executor.execute(
                        tc,
                        timeout_override=remaining if deadline is not None else None,
                    )

                if approved_calls:
                    taint_sink_names = frozenset(
                        {
                            "http_request",
                            "channel_send",
                            "file_write",
                            "apply_patch",
                            "shell_exec",
                            "memory_store",
                            "memory_index",
                            "memory_manage",
                            "sms_send",
                            "email_delete",
                            "email_archive",
                            "calendar_accept",
                            "calendar_decline",
                            "webhook_send",
                        }
                    )
                    if any(tc.name in taint_sink_names for tc in approved_calls):
                        for tc in approved_calls:
                            results_map[id(tc)] = _exec_tool(tc)
                    else:
                        with concurrent.futures.ThreadPoolExecutor(
                            max_workers=min(8, len(approved_calls)),
                        ) as pool:
                            futures = {
                                pool.submit(
                                    contextvars.copy_context().run,
                                    _exec_tool,
                                    tc,
                                ): tc
                                for tc in approved_calls
                            }
                            for future in concurrent.futures.as_completed(futures):
                                tc_orig = futures[future]
                                results_map[id(tc_orig)] = future.result()

                # Append results in original order
                for tc in tool_calls:
                    _, tool_result = results_map[id(tc)]
                    all_tool_results.append(tool_result)
                    messages.append(
                        Message(
                            role=Role.TOOL,
                            content=tool_result.content,
                            tool_call_id=tc.id,
                            name=tc.name,
                        )
                    )
            else:
                # Sequential execution
                for tc in tool_calls:
                    # Governance hook check before execution
                    denial = self._check_tool_allowed(tc)
                    if denial is not None:
                        all_tool_results.append(denial)
                        messages.append(
                            Message(
                                role=Role.TOOL,
                                content=denial.content,
                                tool_call_id=tc.id,
                                name=tc.name,
                            )
                        )
                        continue

                    # Loop guard check before execution
                    if self._loop_guard:
                        verdict = self._loop_guard.check_call(
                            tc.name,
                            tc.arguments,
                        )
                        if verdict.blocked:
                            tool_result = ToolResult(
                                tool_name=tc.name,
                                content=f"Loop guard: {verdict.reason}",
                                success=False,
                            )
                            all_tool_results.append(tool_result)
                            messages.append(
                                Message(
                                    role=Role.TOOL,
                                    content=tool_result.content,
                                    tool_call_id=tc.id,
                                    name=tc.name,
                                )
                            )
                            continue

                    remaining = _remaining_timeout()
                    if deadline is not None and remaining <= 0:
                        tool_result = ToolResult(
                            tool_name=tc.name,
                            content=(
                                "Tool execution rejected: the shared request "
                                "deadline has already expired."
                            ),
                            success=False,
                        )
                    else:
                        tool_result = self._executor.execute(
                            tc,
                            timeout_override=(
                                remaining if deadline is not None else None
                            ),
                        )
                    all_tool_results.append(tool_result)

                    # Append tool response message
                    messages.append(
                        Message(
                            role=Role.TOOL,
                            content=tool_result.content,
                            tool_call_id=tc.id,
                            name=tc.name,
                        )
                    )

        # Max turns exceeded
        final_content = self._strip_think_tags(content) if content else ""
        self._emit_turn_end(turns=turns, max_turns_exceeded=True)
        return AgentResult(
            content=final_content or "Maximum turns reached without a final answer.",
            tool_results=all_tool_results,
            turns=turns,
            metadata={
                "max_turns_exceeded": True,
                "prompt_tokens": total_prompt_tokens,
                "completion_tokens": total_completion_tokens,
                "total_tokens": total_prompt_tokens + total_completion_tokens,
            },
        )


__all__ = ["OrchestratorAgent"]
