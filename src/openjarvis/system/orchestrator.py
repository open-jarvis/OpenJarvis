"""Executes user queries through the engine or through an agent."""

from __future__ import annotations

import json
import logging
import re
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from openjarvis.core.types import Message, Role, ToolCall, extract_current_turn
from openjarvis.tools._stubs import BaseTool

if TYPE_CHECKING:
    from openjarvis.system.protocols import OrchestratorDeps

logger = logging.getLogger(__name__)


class QueryOrchestrator:
    def __init__(self, system: OrchestratorDeps) -> None:
        self._system = system

    @staticmethod
    def _parse_tool_payload(content: Any) -> Dict[str, Any]:
        if isinstance(content, dict):
            return content
        if not isinstance(content, str):
            return {}
        try:
            parsed = json.loads(content)
        except (json.JSONDecodeError, TypeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    @staticmethod
    def _strict_payload_value(
        payload: Dict[str, Any],
        keys: tuple[str, ...],
    ) -> str:
        candidates: list[str] = []

        def visit(value: Any) -> None:
            if isinstance(value, dict):
                for key in keys:
                    item = value.get(key)
                    if item is not None:
                        raw = str(item)
                        normalized = raw.strip()
                        if normalized:
                            candidates.append(normalized)
                for nested_key in (
                    "data",
                    "result",
                    "entity",
                    "state",
                    "attributes",
                ):
                    if nested_key in value:
                        visit(value.get(nested_key))
            elif isinstance(value, list):
                for item in value:
                    visit(item)

        visit(payload)
        if not candidates:
            return ""
        unique = {candidate for candidate in candidates}
        if len(unique) != 1:
            return ""
        return next(iter(unique))

    def _find_mcp_tool(self, name: str) -> Optional[BaseTool]:
        s = self._system
        candidates: List[Any] = []
        candidates.extend(getattr(s, "tools", []) or [])
        candidates.extend(getattr(s, "mcp_tools", []) or [])
        for tool in candidates:
            spec = getattr(tool, "spec", None)
            if getattr(spec, "name", "") == name:
                return tool
        return None

    def _try_home_assistant_read(
        self,
        query: str,
        prior_messages: Optional[List[Message]] = None,
        timeout_override: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """Resolve read-only HA state queries before model inference."""
        s = self._system
        current_query = extract_current_turn(query)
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
                resolve_homeassistant_follow_up_context,
            )
        except Exception:
            return None
        intent_detected = looks_like_homeassistant_read(current_query)
        resolved_context: dict[str, Any] = {}
        if not intent_detected:
            intent_detected = looks_like_homeassistant_follow_up(
                current_query,
                prior_messages,
            )
            if intent_detected:
                resolved_context = resolve_homeassistant_follow_up_context(
                    current_query,
                    prior_messages,
                )
        if not intent_detected:
            return None

        entity_match = re.search(
            r"\b(?:light|switch|climate|sensor|binary_sensor|automation|"
            r"cover|fan|lock|media_player|alarm_control_panel)\.[a-zA-Z0-9_-]+\b",
            current_query,
        )
        entity_id = entity_match.group(0) if entity_match else ""
        if not entity_id and resolved_context:
            entity_id = str(resolved_context.get("unique_entity_id") or "").strip()

        if (
            not entity_id
            and resolved_context
            and bool(resolved_context.get("ambiguous"))
            and bool(resolved_context.get("pronoun"))
        ):
            hebrew = bool(re.search(r"[א-ת]", current_query))
            return {
                "content": (
                    "לא ברור לאיזה מכשיר או ישות הכוונה. ציין בדיוק למשל "
                    '"המזגן בסלון" או "האור במטבח".'
                    if hebrew
                    else "It is unclear which device or entity you mean. "
                    "Please specify, for example 'the living-room air conditioner' "
                    "or 'the kitchen light'."
                ),
                "usage": {},
                "model": "home-assistant-deterministic-read",
                "engine": "home_assistant",
                "tool_results": [],
                "turns": 1,
            }

        if not entity_id:
            search_tool = self._find_mcp_tool("ha_search")
            if not search_tool:
                return {
                    "content": "לא הצלחתי לאמת את מצב המכשירים כרגע.",
                    "usage": {},
                    "model": "home-assistant-deterministic-read",
                    "engine": "home_assistant",
                    "tool_results": [
                        {
                            "tool_name": "ha_search",
                            "success": False,
                            "content": "HA search tool unavailable",
                        }
                    ],
                    "turns": 1,
                }

            tool_executor = getattr(s, "tool_executor", None)
            entities: list[dict] = []
            tool_results: list[dict] = []
            domains = infer_homeassistant_read_domains(current_query)
            room = infer_homeassistant_room(current_query)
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
                    marker in current_query.lower()
                    for marker in explicit_domain_markers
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
                if tool_executor is not None:
                    search_call = ToolCall(
                        id=f"ha_search_read_{domain}",
                        name="ha_search",
                        arguments=json.dumps(arguments, ensure_ascii=False),
                    )
                    search_result = tool_executor.execute(
                        search_call,
                        timeout_override=timeout_override,
                    )
                else:
                    search_result = search_tool.execute(**arguments)

                tool_results.append(
                    {
                        "tool_name": "ha_search",
                        "success": search_result.success,
                        "content": search_result.content,
                    }
                )
                if not search_result.success:
                    continue
                payload = self._parse_tool_payload(search_result.content)
                domain_entities = (
                    payload.get("entities", []) if isinstance(payload, dict) else []
                )
                if isinstance(domain_entities, list):
                    entities.extend(
                        item for item in domain_entities if isinstance(item, dict)
                    )

            entities = filter_homeassistant_appliances(entities)
            if room:
                entities = [
                    item
                    for item in entities
                    if homeassistant_entity_in_room(item, room)
                ]

            if is_temperature_query(current_query):
                climate_entities = [
                    item
                    for item in entities
                    if str(item.get("domain") or "").strip().lower() == "climate"
                    or str(item.get("entity_id") or "").startswith("climate.")
                ]
                if climate_entities:
                    read_proxy = self._find_mcp_tool("ha_call_read_tool")
                    if not read_proxy:
                        return {
                            "content": "לא הצלחתי לקרוא את נתוני הטמפרטורה כרגע.",
                            "usage": {},
                            "model": "home-assistant-deterministic-read",
                            "engine": "home_assistant",
                            "tool_results": tool_results,
                            "turns": 1,
                        }
                    tool_executor = getattr(s, "tool_executor", None)
                    payloads: dict[str, Any] = {}
                    read_results: list[dict] = []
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
                        )
                        if tool_executor is not None:
                            read_result = tool_executor.execute(
                                read_call,
                                timeout_override=timeout_override,
                            )
                        else:
                            read_result = read_proxy.execute(
                                name="ha_get_state",
                                arguments={"entity_id": entity_id},
                            )
                        read_results.append(
                            {
                                "tool_name": "ha_get_state",
                                "success": read_result.success,
                                "content": read_result.content,
                            }
                        )
                        if read_result.success:
                            payloads[entity_id] = read_result.content
                    all_tool_results = tool_results + read_results
                    if any(not item["success"] for item in read_results):
                        return {
                            "content": "לא הצלחתי לאמת את כל נתוני הטמפרטורה כרגע.",
                            "usage": {},
                            "model": "home-assistant-deterministic-read",
                            "engine": "home_assistant",
                            "tool_results": all_tool_results,
                            "turns": 1,
                        }
                    content = format_climate_temperature_summary(
                        climate_entities,
                        payloads,
                        hebrew=bool(re.search(r"[א-ת]", current_query)),
                    )
                    return {
                        "content": content,
                        "usage": {},
                        "model": "home-assistant-deterministic-read",
                        "engine": "home_assistant",
                        "tool_results": all_tool_results,
                        "turns": 1,
                    }

            if not entities:
                if any(not item["success"] for item in tool_results):
                    return {
                        "content": "לא הצלחתי לאמת את מצב המכשירים כרגע.",
                        "usage": {},
                        "model": "home-assistant-deterministic-read",
                        "engine": "home_assistant",
                        "tool_results": tool_results,
                        "turns": 1,
                    }
                is_hebrew = bool(re.search(r"[א-ת]", current_query))
                content = (
                    "לא נמצאו מכשירים דולקים או פועלים כרגע."
                    if is_hebrew
                    else "No active or on devices were found."
                )
                return {
                    "content": content,
                    "usage": {},
                    "model": "home-assistant-deterministic-read",
                    "engine": "home_assistant",
                    "tool_results": tool_results,
                    "turns": 1,
                }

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
                hebrew=bool(re.search(r"[א-ת]", current_query)),
                idle_media=idle_homeassistant_media(entities),
            )

            return {
                "content": content,
                "usage": {},
                "model": "home-assistant-deterministic-read",
                "engine": "home_assistant",
                "tool_results": tool_results,
                "turns": 1,
            }

        read_proxy = self._find_mcp_tool("ha_call_read_tool")
        if not read_proxy:
            return {
                "content": "לא הצלחתי לאמת את מצב המכשיר כרגע.",
                "usage": {},
                "model": "home-assistant-deterministic-read",
                "engine": "home_assistant",
                "tool_results": [
                    {
                        "tool_name": "ha_get_state",
                        "success": False,
                        "content": "HA read tool unavailable",
                    }
                ],
                "turns": 1,
            }

        tool_executor = getattr(s, "tool_executor", None)
        if tool_executor is not None:
            state_call = ToolCall(
                id=f"ha_read_{entity_id}",
                name="ha_call_read_tool",
                arguments=json.dumps(
                    {
                        "name": "ha_get_state",
                        "arguments": {"entity_id": entity_id},
                    },
                    ensure_ascii=False,
                ),
            )
            state_result = tool_executor.execute(
                state_call,
                timeout_override=timeout_override,
            )
        else:
            state_result = read_proxy.execute(
                name="ha_get_state",
                arguments={"entity_id": entity_id},
            )
        if not state_result.success:
            return {
                "content": "לא הצלחתי לאמת את מצב המכשיר כרגע.",
                "usage": {},
                "model": "home-assistant-deterministic-read",
                "engine": "home_assistant",
                "tool_results": [
                    {
                        "tool_name": "ha_get_state",
                        "success": False,
                        "content": state_result.content,
                    }
                ],
                "turns": 1,
            }
        payload = self._parse_tool_payload(state_result.content)
        data = payload.get("data", payload)
        if not isinstance(data, dict):
            return None
        returned_entity_id = self._strict_payload_value(
            payload,
            ("entity_id", "verified_entity_id"),
        )
        if not returned_entity_id or returned_entity_id != entity_id:
            return {
                "content": f"לא התקבל מזהה ישות מאומת עבור {entity_id}.",
                "usage": {},
                "model": "home-assistant-deterministic-read",
                "engine": "home_assistant",
                "tool_results": [
                    {
                        "tool_name": "ha_get_state",
                        "success": False,
                        "content": state_result.content,
                    }
                ],
                "turns": 1,
            }
        state = self._strict_payload_value(
            payload,
            ("state", "verified_state"),
        )
        if not state:
            return {
                "content": "לא התקבל מצב מאומת מהמכשיר.",
                "usage": {},
                "model": "home-assistant-deterministic-read",
                "engine": "home_assistant",
                "tool_results": [
                    {
                        "tool_name": "ha_get_state",
                        "success": False,
                        "content": state_result.content,
                    }
                ],
                "turns": 1,
            }
        normalized_state = str(state).strip().lower()
        if (
            not str(state).strip()
            or str(state).strip() != str(state)
            or str(state) != str(state).lower()
        ):
            return {
                "content": "לא התקבל מצב מאומת מהמכשיר.",
                "usage": {},
                "model": "home-assistant-deterministic-read",
                "engine": "home_assistant",
                "tool_results": [
                    {
                        "tool_name": "ha_get_state",
                        "success": False,
                        "content": state_result.content,
                    }
                ],
                "turns": 1,
            }
        entity_domain = str(entity_id or "").split(".", 1)[0].strip().lower()
        expected_states = {
            "lock": {"locked", "unlocked", "jammed", "locking", "unlocking"},
            "light": {"on", "off"},
            "switch": {"on", "off"},
            "fan": {"on", "off"},
            "climate": {
                "off",
                "heat",
                "cool",
                "heat_cool",
                "auto",
                "dry",
                "fan_only",
            },
            "media_player": {
                "off",
                "on",
                "idle",
                "playing",
                "paused",
                "standby",
            },
            "automation": {"on", "off"},
            "script": {"on", "off"},
            "cover": {"open", "closed", "opening", "closing"},
            "alarm_control_panel": {
                "disarmed",
                "armed_home",
                "armed_away",
                "armed_night",
                "armed_vacation",
                "arming",
                "disarming",
                "pending",
                "triggered",
            },
        }
        allowed_states = expected_states.get(entity_domain)
        if allowed_states is not None and normalized_state not in allowed_states:
            return {
                "content": f"לא התקבל מצב מאומת חוקי עבור {entity_id}.",
                "usage": {},
                "model": "home-assistant-deterministic-read",
                "engine": "home_assistant",
                "tool_results": [
                    {
                        "tool_name": "ha_get_state",
                        "success": False,
                        "content": state_result.content,
                    }
                ],
                "turns": 1,
            }
        friendly_name = str(
            data.get("friendly_name") or data.get("entity_id") or entity_id
        )
        if is_temperature_query(current_query) and entity_domain == "climate":
            return {
                "content": format_climate_temperature_summary(
                    [
                        {
                            "entity_id": entity_id,
                            "friendly_name": friendly_name,
                            "domain": "climate",
                            "state": normalized_state,
                        }
                    ],
                    {entity_id: state_result.content},
                    hebrew=bool(re.search(r"[א-ת]", current_query)),
                ),
                "usage": {},
                "model": "home-assistant-deterministic-read",
                "engine": "home_assistant",
                "tool_results": [
                    {
                        "tool_name": "ha_get_state",
                        "success": True,
                        "content": state_result.content,
                    }
                ],
                "turns": 1,
            }
        return {
            "content": f"המצב הנוכחי של **{friendly_name}** הוא **{state}**.",
            "usage": {},
            "model": "home-assistant-deterministic-read",
            "engine": "home_assistant",
            "tool_results": [
                {
                    "tool_name": "ha_get_state",
                    "success": True,
                    "content": state_result.content,
                }
            ],
            "turns": 1,
        }

    def ask(
        self,
        query: str,
        *,
        context: bool = True,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        timeout: Optional[float] = None,
        requester_id: str = "",
        chat_id: str = "",
        correlation_id: str = "",
        owner_id: str = "",
        agent: Optional[str] = None,
        tools: Optional[List[str]] = None,
        system_prompt: Optional[str] = None,
        operator_id: Optional[str] = None,
        prior_messages: Optional[List[Message]] = None,
    ) -> Dict[str, Any]:
        """Execute a query through the system and return a result dict."""
        s = self._system
        from openjarvis.tools.request_context import (
            get_execution_deadline,
            request_context,
        )

        requester_id = str(requester_id or "").strip()
        if not requester_id:
            requester_id = "rest:local"
        chat_id = str(chat_id or "").strip()
        if not chat_id:
            chat_id = f"rest:{requester_id}"
        correlation_id = str(correlation_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        is_shared = requester_id.startswith("rest:key:")
        try:
            from openjarvis.server.explicit_memory import (
                get_explicit_memory_action,
                get_explicit_memory_fact,
                is_explicit_memory_write_command,
            )

            explicit_memory_action = get_explicit_memory_action(query)
            explicit_memory_fact = get_explicit_memory_fact(query)
            explicit_memory_write = not is_shared and is_explicit_memory_write_command(
                query
            )
        except Exception:
            explicit_memory_write = False
            explicit_memory_action = ""
            explicit_memory_fact = ""

        with request_context(
            requester_id=requester_id,
            chat_id=chat_id,
            correlation_id=correlation_id,
            owner_id=owner_id,
            deadline_timeout=timeout,
            explicit_memory_write=explicit_memory_write,
            explicit_memory_action=explicit_memory_action,
            explicit_memory_fact=explicit_memory_fact,
        ):
            if temperature is None:
                temperature = s.config.intelligence.temperature
            if max_tokens is None:
                max_tokens = s.config.intelligence.max_tokens

            deadline = get_execution_deadline()
            timeout_override = (
                max(0.0, float(deadline) - time.monotonic())
                if deadline is not None
                else None
            )
            ha_read = self._try_home_assistant_read(
                query,
                prior_messages=prior_messages,
                timeout_override=timeout_override,
            )
            if ha_read is not None:
                return ha_read

            messages = [Message(role=Role.USER, content=query)]

            if context and s.config.agent.context_from_memory:
                try:
                    from openjarvis.memory import load_configured_facts
                    from openjarvis.tools.storage.context import (
                        ContextConfig,
                        inject_context,
                    )

                    ctx_cfg = ContextConfig(
                        top_k=s.config.memory.context_top_k,
                        min_score=s.config.memory.context_min_score,
                        max_context_tokens=s.config.memory.context_max_tokens,
                    )
                    facts = (
                        load_configured_facts(
                            s.config,
                            namespace=requester_id,
                        )
                        if requester_id and not is_shared
                        else []
                    )
                    messages = inject_context(
                        query,
                        messages,
                        s.memory_backend,
                        config=ctx_cfg,
                        facts=facts,
                        namespace=requester_id,
                    )
                except Exception as exc:
                    logger.warning("Failed to inject memory context: %s", exc)

            use_agent = agent or s.agent_name
            if not agent and use_agent != "none":
                detected = self._detect_agent_intent(query)
                if detected:
                    use_agent = detected
            if use_agent and use_agent != "none":
                return self._run_agent(
                    query,
                    messages,
                    use_agent,
                    tools,
                    temperature,
                    max_tokens,
                    system_prompt=system_prompt,
                    operator_id=operator_id,
                    prior_messages=prior_messages,
                    timeout=timeout,
                    requester_id=requester_id,
                    chat_id=chat_id,
                    correlation_id=correlation_id,
                    owner_id=owner_id,
                )

            direct_messages = list(prior_messages or [])
            system_messages = [
                message for message in messages if message.role == Role.SYSTEM
            ]
            regular_messages = [
                message for message in messages if message.role != Role.SYSTEM
            ]
            direct_messages = [
                *system_messages,
                *direct_messages,
                *regular_messages,
            ]
            direct_deadline = get_execution_deadline()
            if timeout is not None:
                try:
                    local_deadline = time.monotonic() + float(timeout)
                except (TypeError, ValueError):
                    local_deadline = None
                direct_deadline = (
                    local_deadline
                    if direct_deadline is None
                    else (
                        min(direct_deadline, local_deadline)
                        if local_deadline is not None
                        else direct_deadline
                    )
                )
            direct_remaining = (
                max(0.001, direct_deadline - time.monotonic())
                if direct_deadline is not None
                else timeout
            )
            result = s.engine.generate(
                direct_messages,
                model=s.model,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout=direct_remaining,
                top_p=getattr(s.config.intelligence, "top_p", None),
                top_k=getattr(s.config.intelligence, "top_k", None),
                repetition_penalty=getattr(
                    s.config.intelligence,
                    "repetition_penalty",
                    None,
                ),
            )
            content = str(result.get("content", "") or "")
            finish_reason = str(result.get("finish_reason") or "").lower()
            if finish_reason == "length":
                continued_messages = list(direct_messages)
                for _ in range(2):
                    continued_messages.append(
                        Message(role=Role.ASSISTANT, content=content)
                    )
                    continued_messages.append(
                        Message(
                            role=Role.USER,
                            content="Continue from where you left off.",
                        )
                    )
                    continuation = s.engine.generate(
                        continued_messages,
                        model=s.model,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        timeout=(
                            max(
                                0.001,
                                direct_deadline - time.monotonic(),
                            )
                            if direct_deadline is not None
                            else timeout
                        ),
                        top_p=getattr(s.config.intelligence, "top_p", None),
                        top_k=getattr(s.config.intelligence, "top_k", None),
                        repetition_penalty=getattr(
                            s.config.intelligence,
                            "repetition_penalty",
                            None,
                        ),
                    )
                    content += str(continuation.get("content", "") or "")
                    finish_reason = str(continuation.get("finish_reason") or "").lower()
                    if finish_reason != "length":
                        break
            return {
                "content": content,
                "usage": result.get("usage", {}),
                "model": s.model,
                "engine": s.engine_key,
            }

    def _detect_agent_intent(self, query: str) -> Optional[str]:
        """Detect if a query should be routed to a specific agent."""
        import re

        from openjarvis.core.registry import AgentRegistry

        if re.search(
            r"\b(good\s+morning|morning\s+digest|daily\s+briefing|morning\s+briefing)\b",
            query,
            re.IGNORECASE,
        ):
            if AgentRegistry.contains("morning_digest"):
                return "morning_digest"

        return None

    def _run_agent(
        self,
        query,
        messages,
        agent_name,
        tool_names,
        temperature,
        max_tokens,
        *,
        system_prompt=None,
        operator_id=None,
        prior_messages=None,
        timeout=None,
        requester_id=None,
        chat_id=None,
        correlation_id=None,
        owner_id=None,
    ) -> Dict[str, Any]:
        """Run through an agent."""
        from openjarvis.agents._stubs import AgentContext
        from openjarvis.core.events import EventType
        from openjarvis.core.registry import AgentRegistry

        s = self._system

        try:
            agent_cls = AgentRegistry.get(agent_name)
        except KeyError:
            return {"content": f"Unknown agent: {agent_name}", "error": True}

        agent_tools = s.tools
        if tool_names:
            agent_tools = self._build_tools(tool_names)

        ctx = AgentContext()
        ctx.metadata.update(
            {
                "requester_id": requester_id or "",
                "chat_id": chat_id or "",
                "correlation_id": correlation_id or "",
                "owner_id": owner_id or requester_id or "",
            }
        )

        if prior_messages:
            for msg in prior_messages:
                ctx.conversation.add(msg)

        if messages and len(messages) > 1:
            for msg in messages[:-1]:
                ctx.conversation.add(msg)

        agent_kwargs: Dict[str, Any] = {
            "bus": s.bus,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if getattr(agent_cls, "accepts_tools", False):
            agent_kwargs["tools"] = agent_tools
            agent_kwargs["max_turns"] = s.config.agent.max_turns
            agent_kwargs["agent_id"] = agent_name
            if s.capability_policy is not None:
                agent_kwargs["capability_policy"] = s.capability_policy
            if getattr(s, "rate_limiter", None) is not None:
                agent_kwargs["rate_limiter"] = s.rate_limiter
            if getattr(s, "before_tool_call", None) is not None:
                agent_kwargs["before_tool_call"] = s.before_tool_call
            examples = getattr(s, "_skill_few_shot_examples", None)
            if examples:
                agent_kwargs["skill_few_shot_examples"] = examples
        from openjarvis.security.runtime import agent_security_kwargs

        agent_kwargs.update(
            agent_security_kwargs(
                agent_cls,
                capability_policy=s.capability_policy,
                rate_limiter=getattr(s, "rate_limiter", None),
                agent_id=agent_name,
            )
        )
        if system_prompt is None:
            _cfg_prompt = getattr(s.config.agent, "system_prompt", "") or ""
            if _cfg_prompt.strip():
                system_prompt = _cfg_prompt
        if system_prompt is not None:
            agent_kwargs["system_prompt"] = system_prompt
        if operator_id is not None:
            agent_kwargs["operator_id"] = operator_id
            agent_kwargs["session_store"] = s.session_store
            agent_kwargs["memory_backend"] = s.memory_backend

        if agent_name == "morning_digest" and hasattr(s.config, "digest"):
            dc = s.config.digest
            section_sources = {}
            for sec in dc.sections:
                sc = getattr(dc, sec, None)
                if sc and hasattr(sc, "sources"):
                    section_sources[sec] = sc.sources
            agent_kwargs.update(
                {
                    "persona": dc.persona,
                    "sections": dc.sections,
                    "section_sources": section_sources,
                    "timezone": dc.timezone,
                    "voice_id": dc.voice_id,
                    "voice_speed": dc.voice_speed,
                    "tts_backend": dc.tts_backend,
                    "honorific": dc.honorific,
                }
            )
            from openjarvis.tools.digest_collect import DigestCollectTool
            from openjarvis.tools.text_to_speech import TextToSpeechTool

            digest_tools = [DigestCollectTool(), TextToSpeechTool()]
            existing = agent_kwargs.get("tools", [])
            agent_kwargs["tools"] = digest_tools + list(existing)

        # Wire the SystemPromptBuilder so SOUL.md / MEMORY.md / USER.md reach the
        # model on channel turns too, like cli/serve.py and sdk.py. Skipped when
        # the caller passed its own system_prompt, which the builder would
        # replace; agents whose __init__ lacks the kwarg opt out.
        import inspect

        if (
            system_prompt is None
            and "prompt_builder" in inspect.signature(agent_cls.__init__).parameters
        ):
            from openjarvis.prompt.builder import SystemPromptBuilder

            agent_kwargs["prompt_builder"] = SystemPromptBuilder(
                agent_template=s.config.agent.default_system_prompt or "",
                memory_files_config=s.config.memory_files,
                system_prompt_config=s.config.system_prompt,
                include_private_persona=False,
                requester_id=requester_id,
                owner_id=owner_id,
                lane="interactive",
            )

        try:
            ag = agent_cls(s.engine, s.model, **agent_kwargs)
        except TypeError:
            try:
                ag = agent_cls(s.engine, s.model)
            except TypeError:
                ag = agent_cls()

        from openjarvis.security.runtime import wire_agent_security

        wire_agent_security(
            ag,
            bus=s.bus,
            capability_policy=s.capability_policy,
            rate_limiter=getattr(s, "rate_limiter", None),
            agent_id=agent_name,
        )

        telemetry_events: List[Dict[str, Any]] = []

        def _on_inference_end(event: Any) -> None:
            telemetry_events.append(event.data if hasattr(event, "data") else event)

        s.bus.subscribe(EventType.INFERENCE_END, _on_inference_end)

        # Check trace_store (set at build time) instead of config.traces.enabled
        # because the shared config singleton can be mutated by other SystemBuilder
        # instances (e.g. the judge backend).
        try:
            if s.trace_store is not None:
                from openjarvis.traces.collector import TraceCollector

                collector = TraceCollector(
                    ag,
                    store=s.trace_store,
                    bus=s.bus,
                )
                result = collector.run(query, context=ctx, timeout=timeout)
                s.trace_collector = collector
            else:
                result = ag.run(query, context=ctx, timeout=timeout)
        finally:
            s.bus.unsubscribe(EventType.INFERENCE_END, _on_inference_end)

        _telemetry: Dict[str, Any] = {}
        if telemetry_events:
            total_energy = sum(e.get("energy_joules", 0.0) for e in telemetry_events)
            total_latency = sum(e.get("latency", 0.0) for e in telemetry_events)
            power_vals = [
                e.get("power_watts", 0.0)
                for e in telemetry_events
                if e.get("power_watts", 0.0) > 0
            ]
            util_vals = [
                e.get("gpu_utilization_pct", 0.0)
                for e in telemetry_events
                if e.get("gpu_utilization_pct", 0.0) > 0
            ]
            throughput_vals = [
                e.get("throughput_tok_per_sec", 0.0)
                for e in telemetry_events
                if e.get("throughput_tok_per_sec", 0.0) > 0
            ]
            _telemetry = {
                "ttft": telemetry_events[0].get("ttft", 0.0),
                "energy_joules": total_energy,
                "power_watts": (
                    sum(power_vals) / len(power_vals) if power_vals else 0.0
                ),
                "gpu_utilization_pct": (
                    sum(util_vals) / len(util_vals) if util_vals else 0.0
                ),
                "throughput_tok_per_sec": (
                    sum(throughput_vals) / len(throughput_vals)
                    if throughput_vals
                    else 0.0
                ),
                "gpu_memory_used_gb": max(
                    (e.get("gpu_memory_used_gb", 0.0) for e in telemetry_events),
                    default=0.0,
                ),
                "gpu_temperature_c": max(
                    (e.get("gpu_temperature_c", 0.0) for e in telemetry_events),
                    default=0.0,
                ),
                "inference_calls": len(telemetry_events),
                "total_inference_latency": total_latency,
            }

        return {
            "content": result.content,
            "usage": getattr(result, "usage", {}),
            "tool_results": [
                {
                    "tool_name": tr.tool_name,
                    "content": tr.content,
                    "success": tr.success,
                    "arguments": tr.metadata.get("arguments", {}),
                    **(
                        {
                            "approval": {
                                "action_id": tr.metadata.get("action_id", ""),
                                "expires_at": tr.metadata.get("expires_at", ""),
                                "tier": tr.metadata.get("approval_tier", ""),
                            }
                        }
                        if tr.metadata.get("approval_pending")
                        else {}
                    ),
                }
                for tr in getattr(result, "tool_results", [])
            ],
            "turns": getattr(result, "turns", 1),
            "metadata": getattr(result, "metadata", {}),
            "model": s.model,
            "engine": s.engine_key,
            "_telemetry": _telemetry,
        }

    def _build_tools(self, tool_names: List[str]) -> List[BaseTool]:
        """Build tool instances from tool names."""
        from openjarvis.core.registry import ToolRegistry

        s = self._system
        tools: List[BaseTool] = []
        for name in tool_names:
            try:
                if name == "retrieval" and s.memory_backend:
                    from openjarvis.tools.retrieval import RetrievalTool

                    tools.append(RetrievalTool(s.memory_backend))
                elif name == "llm":
                    from openjarvis.tools.llm_tool import LLMTool

                    tools.append(LLMTool(s.engine, model=s.model))
                elif name in {
                    "file_read",
                    "file_write",
                    "apply_patch",
                    "browser_screenshot",
                } and ToolRegistry.contains(name):
                    from openjarvis.tools._paths import file_tool_kwargs

                    tools.append(
                        ToolRegistry.create(name, **file_tool_kwargs(name, s.config))
                    )
                elif ToolRegistry.contains(name):
                    tools.append(ToolRegistry.create(name))
            except Exception as exc:
                logger.warning("Failed to build tool %r: %s", name, exc)
        return tools
