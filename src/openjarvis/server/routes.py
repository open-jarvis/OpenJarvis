"""Route handlers for the OpenAI-compatible API server."""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import threading
import uuid
import weakref
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from openjarvis.core.paths import get_config_dir
from openjarvis.core.types import Message, Role, ToolCall
from openjarvis.server.model_capabilities import is_embed_only_model
from openjarvis.server.models import (
    ChatCompletionChunk,
    ChatCompletionRequest,
    ChatCompletionResponse,
    Choice,
    ChoiceMessage,
    ComplexityInfo,
    DeltaMessage,
    ModelListResponse,
    ModelObject,
    StreamChoice,
    UsageInfo,
)

router = APIRouter()

_transit_feed = None


def _inference_http_error(exc: Exception) -> HTTPException:
    """Map engine transport failures to honest REST error statuses."""
    detail = str(exc or "").strip().lower()
    if "timed out" in detail or "timeout" in detail:
        return HTTPException(
            status_code=504,
            detail="Inference engine request timed out",
        )
    return HTTPException(
        status_code=502,
        detail="Inference engine unavailable",
    )


_AGENT_TOOL_INTENT_RE = re.compile(
    r"\b(?:run|execute|search|browse|send|notify|write|delete|upload|download|"
    r"open|close|turn|switch|light|lamp|climate|temperature|thermostat|lock|"
    r"read|what|which|active|running|working|device|devices|on|off|state|status|"
    r"door|sensor|alarm|security|camera|email|mail|calendar|file|folder|"
    r"weather|news|meeting|telegram|whatsapp|slack|tool|memory|remember|"
    r"my|favorite|prefer|preferred|personal|color)\b|"
    r"(?:פתח|סגור|הדלק|תדליק|כבה|הפעל|עצור|שלח|שליחה|התראה|חפש|חיפוש|"
    r"נורה|אור|מזגן|דלת|חיישן|אזעקה|מצלמה|דוא.?ל|יומן|קובץ|תיקייה|"
    r"כתוב|מחק|הורד|העלה|מזג.?אויר|חדשות|פגישה|טלגרם|וואטסאפ|סלאק|"
    r"זכור|זיכרון|מצב|סטטוס|מי אני|מה שמי|העדפ|האישי|"
    r"דולק|דולקים|פועל|פועלים|עובד|עובדים|מכשיר|מכשירים)",
    re.IGNORECASE,
)

_AGENT_IDENTITY_INTENT_RE = re.compile(
    r"\b(?:who are you|what is your name|your name|identity)\b|"
    r"(?:מי אתה|מי את|מה שמך|מה השם שלך|הזהות שלך|מי זה)",
    re.IGNORECASE,
)


def _should_bypass_server_agent(
    query: str,
    complexity_info: Any,
    agent: Any = None,
    allow_bypass: bool = True,
    prior_messages: Any = None,
) -> bool:
    """Use the direct engine for low-risk simple chat, retain agent routing."""
    if not allow_bypass:
        return False
    if agent is not None:
        try:
            from openjarvis.agents._stubs import BaseAgent

            if not isinstance(agent, BaseAgent):
                return False
        except Exception:
            return False
    if not str(query or "").strip():
        return False
    if complexity_info is None:
        return False
    if getattr(complexity_info, "tier", "") not in {"trivial", "simple"}:
        return False
    if len(str(query)) > 240:
        return False
    try:
        from openjarvis.smart_home.policy import (
            looks_like_homeassistant_follow_up,
            looks_like_homeassistant_read,
        )

        if looks_like_homeassistant_read(str(query)):
            return False
        if looks_like_homeassistant_follow_up(str(query), prior_messages):
            return False
    except Exception:
        pass
    if _AGENT_TOOL_INTENT_RE.search(str(query)):
        return False
    if _AGENT_IDENTITY_INTENT_RE.search(str(query)):
        return False
    return True


def _to_messages(
    chat_messages,
    *,
    requester_id: str = "",
    chat_id: str = "",
    correlation_id: str = "",
    owner_id: str = "",
) -> list[Message]:
    """Convert Pydantic ChatMessage objects to core Message objects."""
    messages = []
    for m in chat_messages:
        role = Role(m.role) if m.role in {r.value for r in Role} else Role.USER
        messages.append(
            Message(
                role=role,
                content=m.content or "",
                name=m.name,
                tool_calls=[
                    ToolCall(
                        id=tool_call.get("id", ""),
                        name=tool_call.get("function", {}).get("name", ""),
                        arguments=tool_call.get("function", {}).get("arguments", "{}"),
                        requester_id=requester_id,
                        chat_id=chat_id,
                        correlation_id=correlation_id,
                        owner_id=owner_id,
                    )
                    for tool_call in (m.tool_calls or [])
                ]
                or None,
                tool_call_id=m.tool_call_id,
            )
        )
    return messages


def _ensure_identity_prompt(messages: list[Message], app_config) -> list[Message]:
    """Return one leading system message, adding identity when needed.

    The desktop UI's chat backend posts only user/assistant turns to
    ``/v1/chat/completions`` (see ``frontend/.../Chat/InputArea.tsx``), so
    nothing grounds the model's identity. Without a system prompt the model
    answers from its training identity (e.g. "I'm Claude", "I am Qwen"),
    which is what #540 reported. The CLI paths inject this via
    ``SystemPromptBuilder`` / ``BaseAgent``; the engine-direct server paths
    did not. This mirrors the agent fallback in ``agents/_stubs.py``.

    If any caller-supplied message already carries a system role, the caller
    has supplied their own grounding and we do not add the server identity.
    All system messages are still folded into one leading entry because some
    chat templates reject multiple or mid-history system roles. Internally
    tagged memory context does not count as caller grounding.

    Resolution of the identity text: the config comes from ``app.state`` when
    wired, otherwise ``load_config()``; the prompt itself is assembled by
    ``SystemPromptBuilder`` from ``agent.default_system_prompt`` plus the
    persona files (SOUL.md/MEMORY.md/USER.md), matching
    ``_build_managed_system_prompt`` in ``agent_manager_routes.py``. Config
    resolution is wrapped so a broken/missing config degrades to "no
    injection" rather than crashing the endpoint, but the failure is logged
    (per REVIEW.md — never silently swallow).
    """

    def _is_caller_system_prompt(m: Message) -> bool:
        return m.role == Role.SYSTEM and not m.metadata.get("memory_context")

    system_messages = [message for message in messages if message.role == Role.SYSTEM]
    caller_supplied_system = any(
        _is_caller_system_prompt(message) for message in system_messages
    )
    identity_already_applied = any(
        message.metadata.get("openjarvis_identity_prompt")
        for message in system_messages
    )

    prompt = ""
    if not caller_supplied_system and not identity_already_applied:
        try:
            cfg = app_config
            if cfg is None:
                from openjarvis.core.config import load_config

                cfg = load_config()

            from openjarvis.prompt.builder import SystemPromptBuilder

            builder = SystemPromptBuilder(
                agent_template=cfg.agent.default_system_prompt or "",
                memory_files_config=getattr(cfg, "memory_files", None),
                system_prompt_config=getattr(cfg, "system_prompt", None),
                include_private_persona=False,
            )
            prompt = builder.build()
        except Exception:
            logging.getLogger("openjarvis.server").debug(
                "Identity system prompt resolution failed; "
                "serving request without identity grounding",
                exc_info=True,
            )

    system_parts = []
    if prompt:
        system_parts.append(prompt)
    system_parts.extend(message.text for message in system_messages if message.text)
    non_system_messages = [
        message for message in messages if message.role != Role.SYSTEM
    ]

    if not system_parts:
        return non_system_messages

    if system_messages:
        first_system = system_messages[0]
        metadata = dict(first_system.metadata)
        if prompt:
            # Preserve the first system message's metadata while tagging the
            # server-built identity so BaseAgent does not build it a second
            # time if this normalized conversation later reaches agent code.
            metadata["openjarvis_identity_prompt"] = True
        combined_system = replace(
            first_system,
            content="\n\n".join(system_parts),
            metadata=metadata,
        )
    else:
        combined_system = Message(
            role=Role.SYSTEM,
            content=prompt,
            metadata={"openjarvis_identity_prompt": True},
        )

    return [combined_system, *non_system_messages]


@router.post("/v1/chat/completions")
async def chat_completions(request_body: ChatCompletionRequest, request: Request):
    """Handle chat completion requests (streaming and non-streaming)."""
    engine = request.app.state.engine
    agent = getattr(request.app.state, "agent", None)
    model = request_body.model
    requester_id = str(
        getattr(getattr(request, "state", None), "requester_id", "") or ""
    ).strip()
    if not requester_id:
        api_key = str(
            getattr(getattr(request.app, "state", None), "api_key", "") or ""
        ).strip()
        if api_key:
            raise HTTPException(
                status_code=403,
                detail="Authenticated requester identity is required",
            )
        requester_id = "rest:local"
    try:
        from openjarvis.tools.request_context import (
            is_shared_personal_principal,
            is_synthetic_principal,
        )

        if is_shared_personal_principal(requester_id) or is_synthetic_principal(
            requester_id
        ):
            raise HTTPException(
                status_code=403,
                detail="Shared and synthetic principals cannot access personal chat",
            )
    except HTTPException:
        raise
    except Exception:
        pass
    correlation_id = str(
        getattr(getattr(request, "state", None), "correlation_id", "") or ""
    ).strip()
    chat_id = str(
        getattr(getattr(request, "state", None), "chat_id", "")
        or f"rest:{requester_id}"
    ).strip()
    if not correlation_id:
        correlation_id = uuid.uuid4().hex
    owner_id = str(
        getattr(getattr(request, "state", None), "owner_id", "") or requester_id
    ).strip()
    use_server_agent = (
        agent is not None
        and not request_body.tools
        and (not request_body.stream or bool(getattr(agent, "_tools", None)))
    )

    # Inject memory context into messages before dispatching
    config = getattr(request.app.state, "config", None)
    memory_backend = getattr(request.app.state, "memory_backend", None)
    if (
        config is not None
        and config.agent.context_from_memory
        and request_body.messages
    ):
        try:
            from openjarvis.tools.request_context import is_shared_api_principal
            from openjarvis.tools.storage.context import ContextConfig, inject_context

            memory_service = getattr(request.app.state, "memory_service", None)
            facts = []
            shared_principal = is_shared_api_principal(requester_id)
            if shared_principal:
                memory_backend = None
            if memory_service is not None and not shared_principal:
                list_facts = getattr(memory_service, "list_facts", None)
                if callable(list_facts):
                    try:
                        facts = list_facts(requester_id)
                    except TypeError:
                        facts = list_facts()

            # Extract query from the last user message
            query_text = ""
            for m in reversed(request_body.messages):
                if m.role == "user" and m.content:
                    query_text = m.content
                    break

            if query_text:
                messages = _to_messages(
                    request_body.messages,
                    requester_id=requester_id,
                    chat_id=chat_id,
                    correlation_id=correlation_id,
                    owner_id=owner_id,
                )
                # Direct engine paths need the server identity folded into
                # memory here so adapters receive one leading system message.
                # Agent paths build that same identity in BaseAgent; injecting
                # it at both layers duplicates the prompt around memory.
                if not use_server_agent:
                    messages = _ensure_identity_prompt(messages, config)
                ctx_cfg = ContextConfig(
                    top_k=config.memory.context_top_k,
                    min_score=config.memory.context_min_score,
                    max_context_tokens=config.memory.context_max_tokens,
                )
                enriched = inject_context(
                    query_text,
                    messages,
                    memory_backend,
                    config=ctx_cfg,
                    facts=facts,
                    namespace=requester_id,
                )
                # Rebuild after identity/context merging so downstream engine
                # adapters always receive exactly one system message.
                from openjarvis.server.models import ChatMessage

                new_msgs = []
                for msg in enriched:
                    new_msgs.append(
                        ChatMessage(
                            role=msg.role.value,
                            content=msg.content,
                            name=msg.name,
                            tool_calls=[
                                {
                                    "id": tool_call.id,
                                    "type": "function",
                                    "function": {
                                        "name": tool_call.name,
                                        "arguments": tool_call.arguments,
                                    },
                                }
                                for tool_call in (msg.tool_calls or [])
                            ]
                            or None,
                            tool_call_id=getattr(msg, "tool_call_id", None),
                        )
                    )
                request_body.messages = new_msgs
        except Exception:
            logging.getLogger("openjarvis.server").debug(
                "Memory context injection failed",
                exc_info=True,
            )

    # Run complexity analysis on the last user message
    complexity_info = None
    query_text_for_complexity = ""
    for m in reversed(request_body.messages):
        if m.role == "user" and m.content:
            query_text_for_complexity = m.content
            break
    if query_text_for_complexity:
        try:
            from openjarvis.learning.routing.complexity import (
                adjust_tokens_for_model,
                score_complexity,
            )

            cr = score_complexity(query_text_for_complexity)
            suggested = adjust_tokens_for_model(
                cr.suggested_max_tokens,
                model,
            )
            complexity_info = ComplexityInfo(
                score=cr.score,
                tier=cr.tier,
                suggested_max_tokens=suggested,
            )
            # Bump max_tokens when complexity suggests more than what
            # the client requested — never reduce below the request value.
            if suggested > request_body.max_tokens:
                request_body.max_tokens = suggested
        except Exception:
            logging.getLogger("openjarvis.server").debug(
                "Complexity analysis failed",
                exc_info=True,
            )

    request_timeout = 300.0

    if use_server_agent and _should_bypass_server_agent(
        query_text_for_complexity,
        complexity_info,
        agent,
        allow_bypass=len(request_body.messages) <= 1,
        prior_messages=request_body.messages[:-1],
    ):
        use_server_agent = False

    if request_body.stream:
        # When the client passes `tools`, stream the model's raw
        # OpenAI-compat function-calling decision directly from the engine
        # (bypassing the agent) — the streaming mirror of the non-streaming
        # #454 fix. Routing client-supplied tools through a server-side agent
        # would execute the agent's different tool set and drop the raw tool
        # call the caller expects (#414).
        #
        # Without client-supplied tools, keep streaming requests on the
        # configured server agent so its server-side tool loop is available
        # to the desktop UI and other stream:true clients (#735). Fall back to
        # direct token streaming when no tool-bearing agent is configured.
        if request_body.tools:
            return await _handle_stream_tools(
                engine,
                model,
                request_body,
                complexity_info,
                app_config=config,
                bus=getattr(request.app.state, "bus", None),
                memory_service=getattr(request.app.state, "memory_service", None),
                requester_id=requester_id,
                chat_id=chat_id,
                correlation_id=correlation_id,
                owner_id=owner_id,
            )
        if use_server_agent:
            return await _handle_agent_stream(
                agent,
                model,
                request_body,
                complexity_info,
                trace_store=getattr(request.app.state, "trace_store", None),
                bus=getattr(request.app.state, "bus", None),
                memory_service=getattr(request.app.state, "memory_service", None),
                requester_id=requester_id,
                chat_id=chat_id,
                correlation_id=correlation_id,
                owner_id=owner_id or requester_id,
                request_timeout=request_timeout,
            )
        return await _handle_stream(
            engine,
            model,
            request_body,
            complexity_info,
            trace_store=getattr(request.app.state, "trace_store", None),
            app_config=config,
            bus=getattr(request.app.state, "bus", None),
            memory_service=getattr(request.app.state, "memory_service", None),
            requester_id=requester_id,
            chat_id=chat_id,
            correlation_id=correlation_id,
            owner_id=owner_id,
        )

    # Non-streaming: use agent if available, otherwise direct engine call.
    #
    # EXCEPTION: when the client explicitly passed `tools`, they're asking
    # for raw OpenAI-compat function-calling — return the model's
    # tool_call decision verbatim. Routing through `_handle_agent` would
    # call `agent.run(input_text)`, which IGNORES `request_body.tools`,
    # runs the agent's own internal tool loop with its own (different)
    # tool spec, and returns only `result.content` — so the model's
    # tool_calls vanish and the user sees a generic acknowledgement
    # (e.g. "Understood. If you have another request...") that the
    # agent's re-prompted LLM produced. See #414.
    #
    # If a future caller needs agent orchestration WITH client-supplied
    # tools (e.g. injecting MCP tools through this endpoint and wanting
    # the agent to execute them), add an explicit opt-in header rather
    # than removing this guard — silent re-routing is what produced #414.
    # ``_handle_agent`` (sync ``agent.run()``) and ``_handle_direct`` (sync
    # ``engine.generate()``) both make blocking upstream calls; run them in a
    # worker thread so a slow/wedged non-streaming request can't stall the
    # event loop and every other concurrent request with it.
    if use_server_agent:
        try:
            response = await asyncio.to_thread(
                _handle_agent,
                agent,
                model,
                request_body,
                complexity_info,
                trace_store=getattr(request.app.state, "trace_store", None),
                bus=getattr(request.app.state, "bus", None),
                requester_id=requester_id,
                chat_id=chat_id,
                correlation_id=correlation_id,
                owner_id=owner_id,
                request_timeout=300.0,
            )
        except Exception as exc:
            raise _inference_http_error(exc) from exc
    else:
        bus = getattr(request.app.state, "bus", None)
        try:
            response = await asyncio.to_thread(
                _handle_direct,
                engine,
                model,
                request_body,
                bus=bus,
                complexity_info=complexity_info,
                app_config=config,
                requester_id=requester_id,
                chat_id=chat_id,
                correlation_id=correlation_id,
                owner_id=owner_id,
            )
        except Exception as exc:
            raise _inference_http_error(exc) from exc

    # Hand the completed exchange to the background memory service.
    _remember_exchange(
        getattr(request.app.state, "memory_service", None),
        query_text_for_complexity,
        response,
        bus=getattr(request.app.state, "bus", None),
        source="server.chat",
        namespace=requester_id,
    )
    return response


def _response_content(response) -> str:
    """Extract assistant text from an OpenAI-compatible response object."""
    content = ""
    choices = getattr(response, "choices", None)
    if choices:
        content = getattr(choices[0].message, "content", "") or ""
    return content


def _record_completed_exchange(
    memory_service,
    user_text: str,
    assistant_text: str,
    *,
    bus=None,
    source: str = "server.chat",
    namespace: str = "legacy",
) -> None:
    """Publish or submit a completed exchange without blocking a reply."""
    if not user_text:
        return
    try:
        from openjarvis.tools.request_context import (
            is_shared_personal_principal,
            is_synthetic_principal,
        )

        if is_shared_personal_principal(namespace) or is_synthetic_principal(namespace):
            return
    except Exception:
        pass
    try:
        if bus is not None:
            from openjarvis.memory import publish_completed_exchange

            publish_completed_exchange(
                bus,
                user_text,
                assistant_text,
                source=source,
                namespace=namespace,
            )
        elif memory_service is not None:
            submit = getattr(memory_service, "submit", None)
            if callable(submit):
                try:
                    submit(
                        user_text,
                        assistant_text,
                        namespace=namespace,
                    )
                except TypeError:
                    submit(user_text, assistant_text)
    except Exception:  # noqa: BLE001 — memory is best-effort, never fail a reply
        logging.getLogger("openjarvis.server").debug(
            "Memory submit failed",
            exc_info=True,
        )


def _remember_exchange(
    memory_service,
    user_text: str,
    response,
    *,
    bus=None,
    source: str = "server.chat",
    namespace: str = "legacy",
) -> None:
    """Record a completed non-streaming exchange."""
    _record_completed_exchange(
        memory_service,
        user_text,
        _response_content(response),
        bus=bus,
        source=source,
        namespace=namespace,
    )


def _ollama_model_host(engine: Any, *, model_name: str | None = None) -> str | None:
    """Resolve the configured Ollama host, respecting known ownership on delete."""
    from openjarvis.engine.multi import MultiEngine
    from openjarvis.security.guardrails import GuardrailsEngine
    from openjarvis.telemetry.instrumented_engine import InstrumentedEngine

    visited: set[int] = set()

    def _walk(current: Any) -> Iterator[str]:
        if current is None or id(current) in visited:
            return
        visited.add(id(current))

        if isinstance(current, InstrumentedEngine):
            yield from _walk(current._inner)
        elif isinstance(current, GuardrailsEngine):
            yield from _walk(current._engine)
        elif isinstance(current, MultiEngine):
            if model_name is not None:
                # Use the same ownership as inference without refreshing
                # other engines on the async model-management route.
                owner = current._model_map.get(model_name)
                if owner is not None:
                    yield from _walk(owner)
                    return
            for _, sub_engine in current._engines:
                yield from _walk(sub_engine)
        elif getattr(current, "engine_id", "") == "ollama":
            host = getattr(current, "_host", None)
            if isinstance(host, str) and host.strip():
                yield host

    hosts = _walk(engine)
    host = next(hosts, None)
    # Pulls still use the first configured Ollama. A delete without a
    # cached owner must never guess between distinct Ollama hosts.
    if model_name is not None and any(other != host for other in hosts):
        return None
    return host


def _engine_key_for_model(engine: Any, model: str) -> str | None:
    """Resolve the engine that advertised *model* through wrapper layers."""
    from openjarvis.engine.multi import MultiEngine
    from openjarvis.security.guardrails import GuardrailsEngine
    from openjarvis.telemetry.instrumented_engine import InstrumentedEngine

    current = engine
    while current is not None:
        if isinstance(current, MultiEngine):
            return current.engine_key_for(model)
        if isinstance(current, InstrumentedEngine):
            current = current._inner
            continue
        if isinstance(current, GuardrailsEngine):
            current = current._engine
            continue
        engine_id = getattr(current, "engine_id", None)
        return engine_id if isinstance(engine_id, str) else None
    return None


def _local_engine_advertises(
    engine: Any, model: str, *, known_models: set[str] | None = None
) -> bool:
    """Whether a non-cloud engine behind *engine* lists *model* verbatim.

    Local OpenAI-compatible servers such as LM Studio advertise
    ``publisher/model`` IDs (e.g. ``qwen/qwen3-4b-2507``) that look like
    OpenRouter IDs to :func:`~openjarvis.server.cloud_router.is_cloud_model`.
    When a local engine lists the exact ID, it owns the model.
    """
    from openjarvis.engine.multi import MultiEngine
    from openjarvis.security.guardrails import GuardrailsEngine
    from openjarvis.telemetry.instrumented_engine import InstrumentedEngine

    current = engine
    mapped_owner = False
    while True:
        if isinstance(current, InstrumentedEngine):
            current = current._inner
        elif isinstance(current, GuardrailsEngine):
            current = current._engine
        elif isinstance(current, MultiEngine):
            key = current.engine_key_for(model)
            current = next((eng for k, eng in current._engines if k == key), None)
            if current is None:
                return False
            mapped_owner = True
        else:
            break
    if getattr(current, "is_cloud", False) is True:
        return False
    if mapped_owner:
        return True
    if known_models is not None:
        return model in known_models
    try:
        return model in current.list_models()
    except Exception:
        logging.getLogger("openjarvis.server").debug(
            "Local model discovery failed; keeping ambiguous provider IDs local"
        )
        return "/" in model


def _uses_direct_cloud_router(engine: Any, model: str) -> bool:
    """Whether *model* should bypass the configured engine for direct cloud."""
    from openjarvis.server.cloud_router import get_provider, is_cloud_model

    if not is_cloud_model(model):
        return False
    engine_key = _engine_key_for_model(engine, model)
    if engine_key == "litellm":
        return False
    if engine_key == "nim":
        # Bare org/model IDs belong to the configured NIM backend. Explicit
        # cloud-provider namespaces and native cloud IDs retain their route.
        # Do not make a blocking model-list HTTP request on every chat turn.
        provider = get_provider(model)
        return "/" not in model or model.startswith(f"{provider}/")
    provider = get_provider(model)
    if model.startswith(f"{provider}/"):
        return True
    return not _local_engine_advertises(engine, model)


def _handle_direct(
    engine,
    model: str,
    req: ChatCompletionRequest,
    bus=None,
    complexity_info=None,
    app_config=None,
    requester_id: str = "",
    chat_id: str = "",
    correlation_id: str = "",
    owner_id: str = "",
) -> ChatCompletionResponse:
    """Direct engine call without agent."""
    owner_id = owner_id or requester_id
    messages = _to_messages(
        req.messages,
        requester_id=requester_id,
        chat_id=chat_id,
        correlation_id=correlation_id,
        owner_id=owner_id,
    )
    messages = _ensure_identity_prompt(messages, app_config)
    kwargs: dict[str, Any] = {}
    if req.tools:
        kwargs["tools"] = req.tools
    kwargs["timeout"] = 300.0
    from openjarvis.tools.request_context import request_context

    with request_context(
        requester_id=requester_id,
        chat_id=chat_id,
        correlation_id=correlation_id,
        owner_id=owner_id,
        deadline_timeout=300.0,
    ):
        if bus:
            from openjarvis.telemetry.instrumented_engine import InstrumentedEngine
            from openjarvis.telemetry.wrapper import instrumented_generate

            # `app.state.engine` may already be an InstrumentedEngine (the
            # common case when telemetry is wired in). If we then wrap it
            # with `instrumented_generate`, BOTH layers fire a
            # TELEMETRY_RECORD per call:
            #
            #   - InstrumentedEngine.generate() publishes a FULL record
            #     (energy_joules, GPU stats, token_counting_version, ...).
            #   - instrumented_generate() publishes a BARE record (timing +
            #     tokens only; no energy meter, no version stamp).
            #
            # The doubled count was the dominant driver of the bimodal
            # Wh/token distribution on the public leaderboard.
            #
            # The fix below is NOT "unwrap and call instrumented_generate":
            # that would have replaced "doubled records" with "every
            # request emits only a bare record with no energy / no version",
            # which the leaderboard's `current_methodology_only=True` filter
            # would then drop entirely. Instead, when the engine is already
            # an InstrumentedEngine, skip the wrapper and call `generate`
            # directly — InstrumentedEngine publishes the full per-record
            # event itself with energy + version intact. Only fall back to
            # the lightweight wrapper for engines that aren't already
            # instrumented.
            if isinstance(engine, InstrumentedEngine):
                result = engine.generate(
                    messages,
                    model=model,
                    temperature=req.temperature,
                    max_tokens=req.max_tokens,
                    **kwargs,
                )
            else:
                result = instrumented_generate(
                    engine,
                    messages,
                    model=model,
                    bus=bus,
                    temperature=req.temperature,
                    max_tokens=req.max_tokens,
                    **kwargs,
                )
        else:
            result = engine.generate(
                messages,
                model=model,
                temperature=req.temperature,
                max_tokens=req.max_tokens,
                **kwargs,
            )
    content = result.get("content", "")
    usage = result.get("usage", {})
    tool_calls = result.get("tool_calls")
    if not str(content or "").strip() and not tool_calls:
        from openjarvis.engine._base import EngineConnectionError

        raise EngineConnectionError("Inference engine returned an empty response")

    choice_msg = ChoiceMessage(role="assistant", content=content)
    # Include tool calls if present
    if tool_calls:
        choice_msg.tool_calls = [
            {
                "id": tc.get("id", ""),
                "type": "function",
                "function": {
                    "name": tc.get("name", ""),
                    "arguments": tc.get("arguments", "{}"),
                },
            }
            for tc in tool_calls
        ]

    return ChatCompletionResponse(
        model=model,
        choices=[
            Choice(
                message=choice_msg,
                finish_reason=result.get("finish_reason", "stop"),
            )
        ],
        usage=UsageInfo(
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            total_tokens=usage.get("total_tokens", 0),
        ),
        complexity=complexity_info,
    )


# _handle_agent runs on a worker thread (via asyncio.to_thread) for both
# the streaming and non-streaming routes, so concurrent requests against
# the same shared agent execute on real OS threads and can genuinely
# interleave. A lock per agent *instance* serializes the
# override-run-restore critical section below so one request's temporary
# `model` override can never be read as another's "original" value (#759).
# Key by object identity rather than by the agent itself: custom agents may be
# unhashable or may not support weak references.  The values are weak so this
# registry retains neither the agent nor an idle lock.  A caller keeps the lock
# alive from lookup through the full override/run/restore critical section.
_agent_model_locks: "weakref.WeakValueDictionary[int, threading.Lock]" = (
    weakref.WeakValueDictionary()
)
_agent_model_locks_guard = threading.Lock()


def _get_agent_model_lock(agent: Any) -> threading.Lock:
    """Return the lock serializing model overrides for *agent*, creating it
    on first use. One lock per agent instance, not global, so unrelated
    agents don't serialize against each other."""
    agent_id = id(agent)
    with _agent_model_locks_guard:
        lock = _agent_model_locks.get(agent_id)
        if lock is None:
            lock = threading.Lock()
            _agent_model_locks[agent_id] = lock
        return lock


def _agent_accepts_timeout(agent: Any) -> bool:
    """Check custom-agent run signatures before forwarding timeout kwargs."""
    import inspect

    run = getattr(agent, "run", None)
    if not callable(run):
        return False
    try:
        parameters = inspect.signature(run).parameters
    except (TypeError, ValueError):
        return False
    if "timeout" in parameters:
        return True
    return any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )


def _handle_agent(
    agent,
    model: str,
    req: ChatCompletionRequest,
    complexity_info=None,
    *,
    trace_store=None,
    bus=None,
    requester_id: str = "",
    chat_id: str = "",
    correlation_id: str = "",
    owner_id: str = "",
    request_timeout: float = 300.0,
) -> ChatCompletionResponse:
    """Run through agent.

    When *trace_store* is set, the agent run is wrapped in a
    ``TraceCollector`` (mirroring ``system/orchestrator.py``) so every
    completion records a ``Trace`` to ``traces.db``. Previously this endpoint
    called ``agent.run()`` raw, so the server never produced traces:
    ``traces.db`` stayed empty and spec_search's cold-start gate
    (``check_readiness``, min 20 traces) could never open.
    """
    from openjarvis.agents._stubs import AgentContext

    # Build context from prior messages
    ctx = AgentContext(
        requester_id=requester_id,
        chat_id=chat_id,
        correlation_id=correlation_id,
        owner_id=owner_id or requester_id,
    )
    if len(req.messages) > 1:
        owner_id = owner_id or requester_id
        prior = _to_messages(
            req.messages[:-1],
            requester_id=requester_id,
            chat_id=chat_id,
            correlation_id=correlation_id,
            owner_id=owner_id,
        )
        for m in prior:
            ctx.conversation.add(m)

    # Last message is the input
    input_text = req.messages[-1].content if req.messages else ""
    ctx.metadata.update(
        {
            "requester_id": str(requester_id or "").strip(),
            "chat_id": str(chat_id or "").strip(),
            "correlation_id": str(correlation_id or "").strip(),
            "owner_id": str(owner_id or requester_id or "").strip(),
        }
    )

    # Override agent model for this request if the caller specified one.
    # Locked for the full override-run-restore cycle (#759): only the
    # override/restore lines racing wouldn't be enough, since agent.run()
    # itself reads self._model throughout the call.
    with _get_agent_model_lock(agent):
        original_model = agent._model
        if model:
            agent._model = model
        try:
            from openjarvis.tools.request_context import request_context

            with request_context(
                requester_id=requester_id,
                chat_id=chat_id,
                correlation_id=correlation_id,
                owner_id=owner_id or requester_id,
                deadline_timeout=300.0,
            ):
                run_kwargs: dict[str, Any] = {"context": ctx}
                if _agent_accepts_timeout(agent):
                    run_kwargs["timeout"] = request_timeout
                if trace_store is not None:
                    from openjarvis.traces.collector import TraceCollector

                    collector = TraceCollector(agent, store=trace_store, bus=bus)
                    result = collector.run(
                        input_text,
                        **run_kwargs,
                    )
                else:
                    result = agent.run(
                        input_text,
                        **run_kwargs,
                    )
        finally:
            agent._model = original_model

    if not str(getattr(result, "content", "") or "").strip():
        from openjarvis.engine._base import EngineConnectionError

        raise EngineConnectionError("Inference engine returned an empty response")

    usage = UsageInfo(
        prompt_tokens=result.metadata.get("prompt_tokens", 0),
        completion_tokens=result.metadata.get("completion_tokens", 0),
        total_tokens=result.metadata.get("total_tokens", 0),
    )

    # Include audio metadata if the agent produced audio (e.g. morning digest)
    audio_meta = None
    audio_path = result.metadata.get("audio_path", "")
    if audio_path:
        from pathlib import Path

        from openjarvis.server.models import AudioMeta

        if Path(audio_path).exists():
            audio_meta = AudioMeta(url="/api/digest/audio")

    return ChatCompletionResponse(
        model=model,
        choices=[
            Choice(
                message=ChoiceMessage(
                    role="assistant",
                    content=result.content,
                    audio=audio_meta,
                ),
                finish_reason="stop",
            )
        ],
        usage=usage,
        complexity=complexity_info,
    )


async def _handle_agent_stream(
    agent,
    model: str,
    req: ChatCompletionRequest,
    complexity_info=None,
    *,
    trace_store=None,
    bus=None,
    memory_service=None,
    requester_id: str = "",
    chat_id: str = "",
    correlation_id: str = "",
    owner_id: str = "",
    request_timeout: float = 300.0,
):
    """Run the configured agent and return its result as an SSE response.

    Agents own the tool-execution loop, which is synchronous today.  Run that
    loop in a worker thread and stream its final answer once complete.  This
    keeps ``stream:true`` clients (including the desktop UI) on the same agent
    and configured toolkit as non-streaming requests instead of bypassing the
    agent and silently dropping server-side tools.

    Requests that explicitly supply OpenAI ``tools`` continue to use
    ``_handle_stream_tools`` so their raw tool-call deltas are preserved.
    """
    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
    query_text = ""
    for message in reversed(req.messages):
        if message.role == "user" and message.content:
            query_text = message.content
            break

    async def generate():
        first_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(role="assistant"))],
        )
        yield f"data: {first_chunk.model_dump_json()}\n\n"

        try:
            response = await asyncio.to_thread(
                _handle_agent,
                agent,
                model,
                req,
                complexity_info,
                trace_store=trace_store,
                bus=bus,
                requester_id=requester_id,
                chat_id=chat_id,
                correlation_id=correlation_id,
                owner_id=owner_id,
                request_timeout=request_timeout,
            )
        except Exception as exc:
            logging.getLogger("openjarvis.server").error(
                "Agent stream error: %s",
                exc,
                exc_info=True,
            )
            mapped = _inference_http_error(exc)
            error_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=model,
                choices=[
                    StreamChoice(
                        delta=DeltaMessage(
                            content=f"\n\nError: {mapped.detail}",
                        ),
                        finish_reason="error",
                    )
                ],
            )
            yield f"data: {error_chunk.model_dump_json()}\n\n"
            yield "data: [DONE]\n\n"
            return

        content = _response_content(response)
        if content:
            content_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=model,
                choices=[StreamChoice(delta=DeltaMessage(content=content))],
            )
            yield f"data: {content_chunk.model_dump_json()}\n\n"

        import json as _json

        finish_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[
                StreamChoice(delta=DeltaMessage(), finish_reason="stop"),
            ],
        )
        finish_data = _json.loads(finish_chunk.model_dump_json())
        finish_data["usage"] = response.usage.model_dump()
        if complexity_info is not None:
            finish_data["complexity"] = complexity_info.model_dump()
        # ``_handle_agent`` already decided whether THIS run produced audio.
        # Streaming used to drop that, leaving clients no way to tell a digest
        # reply from any other, so the desktop UI asked /api/digest instead --
        # a global question that says a digest exists, not that this answer is
        # one. Carry the per-response answer here, like usage and complexity.
        audio_meta = response.choices[0].message.audio if response.choices else None
        if audio_meta is not None:
            finish_data["audio"] = audio_meta.model_dump()
        yield f"data: {_json.dumps(finish_data)}\n\n"

        _record_completed_exchange(
            memory_service,
            query_text,
            content,
            bus=bus,
            source="server.chat.stream",
            namespace=requester_id,
        )
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


async def _handle_stream_tools(
    engine,
    model: str,
    req: ChatCompletionRequest,
    complexity_info=None,
    *,
    app_config=None,
    bus=None,
    memory_service=None,
    requester_id: str = "legacy",
    chat_id: str = "",
    correlation_id: str = "",
    owner_id: str = "",
):
    """Stream a raw OpenAI-compat function-calling response via SSE.

    Used when the client passes `tools` together with `stream:true`.  Sources
    tool_calls from ``engine.stream_full()`` (which forwards the tools to the
    backend and parses tool_calls out of the streamed response) and emits them
    as SSE deltas, bypassing the agent entirely.  This is the streaming mirror
    of the non-streaming ``_handle_direct`` tool path.

    Engines without a tool-aware ``stream_full`` override fall back to the
    base-class default (content tokens + a ``stop`` finish_reason, no
    tool_calls) — identical to the prior plain-stream behaviour, so this never
    regresses non-tool-capable engines.
    """
    owner_id = owner_id or requester_id
    messages = _to_messages(
        req.messages,
        requester_id=requester_id,
        chat_id=chat_id,
        correlation_id=correlation_id,
        owner_id=owner_id,
    )
    messages = _ensure_identity_prompt(messages, app_config)
    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
    use_cloud = await asyncio.to_thread(_uses_direct_cloud_router, engine, model)
    telemetry_engine = (
        "cloud" if use_cloud else (_engine_key_for_model(engine, model) or "ollama")
    )
    query_text = ""
    for _m in reversed(req.messages):
        if _m.role == "user" and _m.content:
            query_text = _m.content
            break

    async def generate():
        full_content = ""
        tool_calls_seen = False
        # Send the role chunk first (OpenAI convention).
        first_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(role="assistant"))],
        )
        yield f"data: {first_chunk.model_dump_json()}\n\n"

        finish_reason = "stop"
        try:
            from openjarvis.tools.request_context import request_context

            with request_context(
                requester_id=requester_id,
                chat_id=chat_id,
                correlation_id=correlation_id,
                owner_id=owner_id or requester_id,
            ):
                async for sc in engine.stream_full(
                    messages,
                    model=model,
                    temperature=req.temperature,
                    max_tokens=req.max_tokens,
                    tools=req.tools,
                    timeout=300.0,
                ):
                    if sc.content:
                        full_content += sc.content
                        content_chunk = ChatCompletionChunk(
                            id=chunk_id,
                            model=model,
                            choices=[
                                StreamChoice(delta=DeltaMessage(content=sc.content))
                            ],
                        )
                        yield f"data: {content_chunk.model_dump_json()}\n\n"
                    if sc.tool_calls:
                        tool_calls_seen = True
                        tc_chunk = ChatCompletionChunk(
                            id=chunk_id,
                            model=model,
                            choices=[
                                StreamChoice(
                                    delta=DeltaMessage(tool_calls=sc.tool_calls)
                                )
                            ],
                        )
                        yield f"data: {tc_chunk.model_dump_json()}\n\n"
                    if sc.finish_reason:
                        finish_reason = sc.finish_reason
        except Exception as exc:
            import logging

            logging.getLogger("openjarvis.server").error(
                "Tool stream error: %s",
                exc,
                exc_info=True,
            )
            mapped = _inference_http_error(exc)
            error_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=model,
                choices=[
                    StreamChoice(
                        delta=DeltaMessage(
                            content=f"\n\nError: {mapped.detail}",
                        ),
                        finish_reason="error",
                    )
                ],
            )
            yield f"data: {error_chunk.model_dump_json()}\n\n"
            yield "data: [DONE]\n\n"
            return

        if not full_content and not tool_calls_seen:
            error_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=model,
                choices=[
                    StreamChoice(
                        delta=DeltaMessage(
                            content="\n\nError: Inference engine returned no content"
                        ),
                        finish_reason="error",
                    )
                ],
            )
            yield f"data: {error_chunk.model_dump_json()}\n\n"
            yield "data: [DONE]\n\n"
            return

        import json as _json

        finish_data = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[StreamChoice(delta=DeltaMessage(), finish_reason=finish_reason)],
        )
        finish_dict = _json.loads(finish_data.model_dump_json())
        # Tag the finish chunk with the engine label, matching _handle_stream
        # so UI/telemetry consumers see the same field on the tools path.
        finish_dict.setdefault("telemetry", {})
        finish_dict["telemetry"]["engine"] = telemetry_engine
        if complexity_info is not None:
            finish_dict["complexity"] = complexity_info.model_dump()
        yield f"data: {_json.dumps(finish_dict)}\n\n"
        if full_content:
            _record_completed_exchange(
                memory_service,
                query_text,
                full_content,
                bus=bus,
                source="server.chat.stream",
                namespace=requester_id,
            )
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


async def _handle_stream(
    engine,
    model: str,
    req: ChatCompletionRequest,
    complexity_info=None,
    *,
    trace_store=None,
    app_config=None,
    bus=None,
    memory_service=None,
    requester_id: str = "legacy",
    chat_id: str = "",
    correlation_id: str = "",
    owner_id: str = "",
):
    """Stream response using SSE format.

    This no-agent fallback streams straight from the engine, bypassing the
    ``TraceCollector``. When *trace_store* is set we accumulate the streamed
    tokens and record a minimal ``Trace`` once the stream completes
    successfully.
    """
    import time

    from openjarvis.server.cloud_router import stream_cloud, stream_local

    owner_id = owner_id or requester_id
    messages = _to_messages(
        req.messages,
        requester_id=requester_id,
        chat_id=chat_id,
        correlation_id=correlation_id,
        owner_id=owner_id,
    )
    messages = _ensure_identity_prompt(messages, app_config)
    chunk_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"

    # Last user message — recorded as the trace query.
    query_text = ""
    for _m in reversed(req.messages):
        if _m.role == "user" and _m.content:
            query_text = _m.content
            break

    # Route directly to the right backend — bypasses engine routing entirely
    # so broken MultiEngine state can never misdirect requests.
    use_cloud = await asyncio.to_thread(_uses_direct_cloud_router, engine, model)
    telemetry_engine = (
        "cloud" if use_cloud else (_engine_key_for_model(engine, model) or "ollama")
    )

    async def generate():
        started_at = time.time()
        full_content = ""
        # Start with the configured route, then correct it below if the
        # MultiEngine safety path deliberately bypasses that route.
        actual_telemetry_engine = telemetry_engine
        # Send role chunk first
        first_chunk = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[
                StreamChoice(
                    delta=DeltaMessage(role="assistant"),
                )
            ],
        )
        yield f"data: {first_chunk.model_dump_json()}\n\n"

        try:
            # Cloud models → direct cloud API (reads keys from disk).
            # Local models → engine.stream() first so mock engines work in
            # tests.  Fall back to stream_local() only when the engine would
            # mis-route the request to a cloud backend (MultiEngine routing
            # confusion), which is detected by checking the routed engine's
            # is_cloud attribute.
            if use_cloud:
                token_iter = stream_cloud(
                    model,
                    messages,
                    req.temperature,
                    req.max_tokens,
                    timeout_seconds=300.0,
                )
            else:
                # Use engine.stream() by default (preserves mock-engine
                # compatibility in tests).  Only fall back to stream_local()
                # when a real MultiEngine would mis-route the local model to a
                # cloud backend — detected via isinstance so mocks are not
                # accidentally matched.
                _use_local_fallback = False
                try:
                    from openjarvis.engine.multi import MultiEngine

                    _inner = getattr(engine, "_inner", engine)
                    if isinstance(_inner, MultiEngine):
                        _routed = _inner._engine_for(model)
                        if _routed is not None and getattr(_routed, "is_cloud", False):
                            _use_local_fallback = True
                except Exception:
                    pass
                if _use_local_fallback:
                    actual_telemetry_engine = "ollama"
                    token_iter = stream_local(
                        model,
                        messages,
                        req.temperature,
                        req.max_tokens,
                    )
                else:
                    token_iter = engine.stream(
                        messages,
                        model=model,
                        temperature=req.temperature,
                        max_tokens=req.max_tokens,
                        timeout=300.0,
                    )
            from openjarvis.tools.request_context import request_context

            with request_context(
                requester_id=requester_id,
                chat_id=chat_id,
                correlation_id=correlation_id,
                owner_id=owner_id,
            ):
                async for token in token_iter:
                    full_content += token
                    chunk = ChatCompletionChunk(
                        id=chunk_id,
                        model=model,
                        choices=[
                            StreamChoice(
                                delta=DeltaMessage(content=token),
                            )
                        ],
                    )
                    yield f"data: {chunk.model_dump_json()}\n\n"
        except Exception as exc:
            # Surface errors as a content chunk so the frontend can
            # display them instead of silently failing.
            import logging

            logging.getLogger("openjarvis.server").error(
                "Stream error: %s",
                exc,
                exc_info=True,
            )
            mapped = _inference_http_error(exc)
            error_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=model,
                choices=[
                    StreamChoice(
                        delta=DeltaMessage(
                            content=f"\n\nError: {mapped.detail}",
                        ),
                        finish_reason="error",
                    )
                ],
            )
            yield f"data: {error_chunk.model_dump_json()}\n\n"
            yield "data: [DONE]\n\n"
            return

        if not full_content:
            error_chunk = ChatCompletionChunk(
                id=chunk_id,
                model=model,
                choices=[
                    StreamChoice(
                        delta=DeltaMessage(
                            content="\n\nError: Inference engine returned no content"
                        ),
                        finish_reason="error",
                    )
                ],
            )
            yield f"data: {error_chunk.model_dump_json()}\n\n"
            yield "data: [DONE]\n\n"
            return

        # Record a trace for the completed stream (best-effort; never breaks
        # the response). Mirrors the agent path so streamed chats also
        # populate traces.db.
        if trace_store is not None and full_content:
            from openjarvis.traces.collector import record_response_trace

            record_response_trace(
                trace_store,
                query=query_text,
                result=full_content,
                model=model,
                engine=actual_telemetry_engine,
                started_at=started_at,
                ended_at=time.time(),
                requester_id=requester_id,
                owner_id=owner_id,
            )

        if full_content:
            _record_completed_exchange(
                memory_service,
                query_text,
                full_content,
                bus=bus,
                source="server.chat.stream",
                namespace=requester_id,
            )

        # Send finish chunk with usage data if available
        import json as _json

        finish_data = ChatCompletionChunk(
            id=chunk_id,
            model=model,
            choices=[
                StreamChoice(
                    delta=DeltaMessage(),
                    finish_reason="stop",
                )
            ],
        )
        finish_dict = _json.loads(finish_data.model_dump_json())

        # Tag the finish chunk with the backend that actually yielded tokens,
        # including the explicit local fallback around a stale MultiEngine map.
        finish_dict.setdefault("telemetry", {})
        finish_dict["telemetry"]["engine"] = actual_telemetry_engine

        if complexity_info is not None:
            finish_dict["complexity"] = complexity_info.model_dump()

        yield f"data: {_json.dumps(finish_dict)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


@router.get("/v1/models")
async def list_models(request: Request) -> ModelListResponse:
    """List selectable engine models for the installed-model picker.

    Direct cloud models live in the Cloud Models tab. Models advertised by a
    configured LiteLLM engine remain here because LiteLLM owns their routing
    and may use provider-qualified IDs that resemble OpenRouter IDs.
    """
    from openjarvis.server.cloud_router import is_cloud_model, list_local_models

    # Prefer engine.list_models() so mock engines work in tests.
    # Filter out direct-cloud model IDs that may appear via MultiEngine, but
    # retain provider-qualified IDs owned by configured engines like LiteLLM or NIM.
    # Fall back to direct Ollama query only when the engine returns nothing.
    engine = request.app.state.engine
    all_ids = await asyncio.to_thread(engine.list_models)
    known_models = set(all_ids)
    model_ids = [
        m
        for m in all_ids
        if not is_cloud_model(m)
        or _engine_key_for_model(engine, m) in ("litellm", "nim")
        or _local_engine_advertises(engine, m, known_models=known_models)
    ]
    if not model_ids:
        model_ids = await list_local_models()

    # Keep embed-only models out of the chat model picker. They still work for
    # memory/retrieval via the embedder path; putting them in /v1/models made
    # the UI auto-select nomic-embed-text and fail every generation with 400.
    model_ids = [m for m in model_ids if not is_embed_only_model(m)]

    # Put the server's configured model first. The web UI auto-selects
    # chatModels[0] when it has no stored preference, so without this the
    # picker lands on whatever the engine happens to list first (e.g. a 1B
    # model) instead of [intelligence] default_model.
    active_model = getattr(request.app.state, "model", "")
    if active_model and active_model in model_ids:
        model_ids = [active_model] + [m for m in model_ids if m != active_model]

    return ModelListResponse(
        data=[
            ModelObject(
                id=mid,
                owned_by=(
                    _engine_key_for_model(engine, mid)
                    if _engine_key_for_model(engine, mid) in ("litellm", "nim")
                    else "openjarvis"
                ),
            )
            for mid in model_ids
        ],
    )


@router.post("/v1/models/pull")
async def pull_model(request: Request):
    """Pull / download a model from the Ollama registry."""
    body = await request.json()
    state_requester_id = str(
        getattr(getattr(request, "state", None), "requester_id", "") or ""
    ).strip()
    app_state = getattr(getattr(request, "app", None), "state", None)
    api_key = str(getattr(app_state, "api_key", "") or "").strip()
    if api_key and not state_requester_id:
        raise HTTPException(
            status_code=403,
            detail="Authenticated requester identity is required",
        )
    requester_id = state_requester_id or "rest:local"
    owner_id = str(
        getattr(getattr(request, "state", None), "owner_id", "") or requester_id
    ).strip()
    body_requester_id = str(body.get("requester_id") or "").strip()
    if body_requester_id and body_requester_id != requester_id:
        raise HTTPException(
            status_code=403,
            detail="Requester identity conflicts with authenticated context",
        )
    body_owner_id = str(body.get("owner_id") or "").strip()
    if body_owner_id and body_owner_id != owner_id:
        raise HTTPException(
            status_code=403,
            detail="Owner identity conflicts with authenticated context",
        )
    body_correlation_id = str(body.get("correlation_id") or "").strip()
    if body_correlation_id:
        state_correlation_id = str(
            getattr(getattr(request, "state", None), "correlation_id", "") or ""
        ).strip()
        if state_correlation_id and body_correlation_id != state_correlation_id:
            raise HTTPException(
                status_code=400,
                detail="Correlation identity conflicts with authenticated context",
            )
    model_name = body.get("model", "").strip()
    if not model_name:
        raise HTTPException(status_code=400, detail="'model' field is required")

    host = _ollama_model_host(request.app.state.engine)
    if host is None:
        raise HTTPException(
            status_code=501,
            detail="Model pulling is only supported with the Ollama engine",
        )

    import httpx as _httpx

    try:
        async with _httpx.AsyncClient(base_url=host, timeout=600.0) as client:
            resp = await client.post(
                "/api/pull",
                json={"name": model_name, "stream": False},
            )
        resp.raise_for_status()
    except (_httpx.ConnectError, _httpx.TimeoutException) as exc:
        raise HTTPException(status_code=502, detail=f"Ollama unreachable: {exc}")
    except _httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Ollama error: {exc.response.text[:300]}",
        )

    return {"status": "ok", "model": model_name}


@router.delete("/v1/models/{model_name:path}")
async def delete_model(model_name: str, request: Request):
    """Delete a model from Ollama."""
    host = _ollama_model_host(request.app.state.engine, model_name=model_name)
    if host is None:
        raise HTTPException(
            status_code=501,
            detail="Model deletion requires an unambiguous Ollama host",
        )

    import httpx as _httpx

    try:
        async with _httpx.AsyncClient(base_url=host, timeout=30.0) as client:
            resp = await client.request(
                "DELETE",
                "/api/delete",
                json={"name": model_name},
            )
        resp.raise_for_status()
    except (_httpx.ConnectError, _httpx.TimeoutException) as exc:
        raise HTTPException(status_code=502, detail=f"Ollama unreachable: {exc}")
    except _httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=exc.response.status_code,
            detail=f"Ollama error: {exc.response.text[:300]}",
        )

    return {"status": "deleted", "model": model_name}


@router.post("/v1/cloud/reload")
async def reload_cloud_engine(request: Request):
    """Hot-reload cloud API keys and (re-)initialize the cloud engine.

    Called by the desktop app immediately after the user saves a cloud API
    key so that cloud models become available without a full app restart.
    """
    import os

    submitted_keys: dict[str, str] | None = None
    try:
        body = await request.json()
        raw_keys = body.get("keys") if isinstance(body, dict) else None
        if isinstance(raw_keys, dict):
            submitted_keys = {
                str(k): str(v)
                for k, v in raw_keys.items()
                if str(k).endswith("_API_KEY")
            }
    except Exception:
        submitted_keys = None

    if submitted_keys is not None:
        for key, value in submitted_keys.items():
            if value:
                os.environ[key] = value
            else:
                os.environ.pop(key, None)
    else:
        # Compatibility fallback for non-desktop/manual configurations.
        keys_path = get_config_dir() / "cloud-keys.env"
        if keys_path.exists():
            for raw_line in keys_path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    val = v.strip()
                    if (val.startswith('"') and val.endswith('"')) or (
                        val.startswith("'") and val.endswith("'")
                    ):
                        if len(val) >= 2:
                            val = val[1:-1]
                    os.environ[k.strip()] = val

    # Try to build a fresh CloudEngine.
    try:
        from openjarvis.engine.cloud import CloudEngine
        from openjarvis.engine.multi import MultiEngine

        cloud = CloudEngine()
        if not cloud.health():
            return {
                "status": "no_cloud",
                "message": "No cloud models available (check API keys)",
            }
    except Exception as exc:
        return {"status": "error", "message": str(exc)}

    # Locate the innermost engine, working through InstrumentedEngine layers.
    outer = request.app.state.engine
    inner = getattr(outer, "_inner", outer)

    if isinstance(inner, MultiEngine):
        # Replace or insert the cloud entry in the existing MultiEngine.
        new_engines = [(k, e) for k, e in inner._engines if k != "cloud"]
        new_engines.append(("cloud", cloud))
        inner._engines = new_engines
        inner._refresh_map()
    else:
        # Wrap the existing engine (which may be security-wrapped) with a new
        # MultiEngine that includes the cloud engine.
        engine_name = getattr(request.app.state, "engine_name", "local")
        new_multi = MultiEngine([(engine_name, inner), ("cloud", cloud)])
        if hasattr(outer, "_inner"):
            outer._inner = new_multi
        else:
            request.app.state.engine = new_multi
        request.app.state.engine_name = "multi"

    return {"status": "ok", "message": "Cloud engine reloaded"}


@router.get("/v1/savings")
async def savings(request: Request):
    """Return savings summary compared to cloud providers.

    Only includes telemetry from the current server session so that
    counters start at zero each time a new model + agent is launched.
    """
    from openjarvis.core.config import DEFAULT_CONFIG_DIR
    from openjarvis.server.savings import compute_savings, savings_to_dict
    from openjarvis.telemetry.aggregator import TelemetryAggregator

    db_path = DEFAULT_CONFIG_DIR / "telemetry.db"
    if not db_path.exists():
        empty = compute_savings(0, 0, 0)
        return savings_to_dict(empty)

    session_start = getattr(request.app.state, "session_start", None)

    agg = TelemetryAggregator(db_path)
    try:
        # current_methodology_only excludes pre-fix legacy rows from
        # the leaderboard's per-token efficiency numerator/denominator
        # — see the comment on _time_filter for the bimodal-Wh/token
        # background.
        summary = agg.summary(since=session_start, current_methodology_only=True)
        # Exclude cloud model tokens from savings — only local
        # inference counts toward cost savings.
        _cloud_prefixes = (
            "gpt-",
            "o1-",
            "o3-",
            "o4-",
            "claude-",
            "gemini-",
            "openrouter/",
        )
        local_models = [
            m
            for m in summary.per_model
            if not any(m.model_id.startswith(p) for p in _cloud_prefixes)
        ]
        result = compute_savings(
            prompt_tokens=sum(m.prompt_tokens for m in local_models),
            completion_tokens=sum(m.completion_tokens for m in local_models),
            total_calls=sum(m.call_count for m in local_models),
            session_start=session_start if session_start else 0.0,
            prompt_tokens_evaluated=sum(
                m.prompt_tokens_evaluated for m in local_models
            ),
        )
        return savings_to_dict(result)
    finally:
        agg.close()


@router.post("/v1/telemetry/reset")
async def reset_telemetry():
    """Clear all stored telemetry records.

    Useful after updating token-counting methodology — clears
    historical records that were computed under the old rules so
    that the savings dashboard and leaderboard submissions start
    fresh with corrected values.
    """
    from openjarvis.core.config import DEFAULT_CONFIG_DIR
    from openjarvis.telemetry.aggregator import TelemetryAggregator

    db_path = DEFAULT_CONFIG_DIR / "telemetry.db"
    if not db_path.exists():
        return {"status": "ok", "records_cleared": 0}

    agg = TelemetryAggregator(db_path)
    try:
        count = agg.clear()
    finally:
        agg.close()
    return {"status": "ok", "records_cleared": count}


@router.get("/v1/info")
async def server_info(request: Request):
    """Return server configuration: model, agent, engine."""
    agent = getattr(request.app.state, "agent", None)
    agent_id = getattr(agent, "agent_id", None) if agent else None
    # Fall back to configured agent name if agent didn't instantiate
    if agent_id is None:
        agent_id = getattr(request.app.state, "agent_name", None)
    return {
        "model": getattr(request.app.state, "model", ""),
        "agent": agent_id,
        "engine": getattr(request.app.state, "engine_name", ""),
    }


@router.get("/health")
async def health(request: Request):
    """Process liveness check; dependency health belongs to readiness endpoints."""
    del request
    return {"status": "ok"}


async def _bounded_sync_or_async_call(
    callable_value: Any,
    *,
    timeout: float = 1.0,
) -> Any:
    if inspect.iscoroutinefunction(callable_value):
        return await asyncio.wait_for(callable_value(), timeout)
    return await asyncio.wait_for(asyncio.to_thread(callable_value), timeout)


@router.get("/ready")
@router.get("/v1/ready")
async def readiness(request: Request):
    """Dependency-aware readiness report for local and authenticated probes."""
    app_state = request.app.state

    engine = getattr(app_state, "engine", None)
    engine_status = "ok"
    engine_ready = True
    if engine is None:
        engine_status = "missing"
        engine_ready = False
    else:
        health_probe = getattr(engine, "health", None)
        if callable(health_probe):
            try:
                healthy = await _bounded_sync_or_async_call(health_probe)
                if not bool(healthy):
                    engine_status = "unhealthy"
                    engine_ready = False
            except asyncio.TimeoutError:
                engine_status = "timeout"
                engine_ready = False
            except Exception:
                engine_status = "error"
                engine_ready = False

    memory_backend = getattr(app_state, "memory_backend", None)
    memory_service = getattr(app_state, "memory_service", None)
    persistence_status = "disabled"
    persistence_ready = True
    if memory_service is not None:
        running_probe = getattr(memory_service, "is_running", None)
        if isinstance(running_probe, bool):
            persistence_ready = running_probe
        elif callable(running_probe):
            try:
                persistence_ready = bool(running_probe())
            except Exception:
                persistence_ready = False
        else:
            thread = getattr(memory_service, "_thread", None)
            if thread is not None:
                try:
                    persistence_ready = bool(thread.is_alive())
                except Exception:
                    persistence_ready = False
        persistence_status = "ok" if persistence_ready else "stopped"
    elif memory_backend is not None:
        persistence_status = "ok"

    scheduler = getattr(app_state, "agent_scheduler", None)
    scheduler_status = "disabled"
    scheduler_ready = True
    if scheduler is not None:
        running_probe = getattr(scheduler, "is_running", None)
        if callable(running_probe):
            try:
                scheduler_ready = bool(running_probe())
            except Exception:
                scheduler_ready = False
        elif isinstance(running_probe, bool):
            scheduler_ready = running_probe
        else:
            scheduler_thread = getattr(scheduler, "_thread", None)
            if scheduler_thread is not None:
                try:
                    scheduler_ready = bool(
                        getattr(scheduler_thread, "is_alive", lambda: False)()
                    )
                except Exception:
                    scheduler_ready = False
            else:
                scheduler_ready = False
        scheduler_status = "ok" if scheduler_ready else "stopped"

    mcp_clients = getattr(app_state, "_mcp_clients", None)
    mcp_status = "disabled"
    mcp_ready = True
    if mcp_clients:
        mcp_ready = True
        for client in mcp_clients:
            closed = getattr(client, "_closed", None)
            transport_closed = getattr(client, "_transport_closed", None)
            if closed is not None and callable(getattr(closed, "is_set", None)):
                if closed.is_set():
                    mcp_ready = False
                    break
            if (
                transport_closed is not None
                and callable(getattr(transport_closed, "is_set", None))
                and transport_closed.is_set()
            ):
                mcp_ready = False
                break
        mcp_status = "ok" if mcp_ready else "closed"

    channel_bridge = getattr(app_state, "channel_bridge", None)
    channel_status = "disabled"
    channel_ready = True
    if channel_bridge is not None:
        channels = getattr(channel_bridge, "_channels", None)
        if isinstance(channels, dict) and channels:
            channel_ready = True
            for channel in channels.values():
                status_probe = getattr(channel, "status", None)
                status_value = None
                if callable(status_probe):
                    try:
                        status_value = status_probe()
                    except Exception:
                        channel_ready = False
                        break
                if status_value is None:
                    status_value = getattr(channel, "_status", None)
                status_text = (
                    str(getattr(status_value, "value", status_value or ""))
                    .strip()
                    .lower()
                )
                if "connected" not in status_text:
                    channel_ready = False
                    break
            channel_status = "connected" if channel_ready else "disconnected"
        else:
            channel_status = "disconnected"
            channel_ready = False

    components = {
        "engine": {"status": engine_status, "ready": engine_ready},
        "persistence": {
            "status": persistence_status,
            "ready": persistence_ready,
        },
        "scheduler": {"status": scheduler_status, "ready": scheduler_ready},
        "mcp": {"status": mcp_status, "ready": mcp_ready},
        "channels": {"status": channel_status, "ready": channel_ready},
    }
    ready = all(component["ready"] for component in components.values())
    payload = {
        "status": "ready" if ready else "degraded",
        "ready": ready,
        "engine": components["engine"],
        "persistence": components["persistence"],
        "scheduler": components["scheduler"],
        "mcp": components["mcp"],
        "channels": components["channels"],
        "components": components,
    }
    if not ready:
        return JSONResponse(payload, status_code=503)
    return payload


def _get_transit_feed():
    global _transit_feed
    if _transit_feed is None:
        from openjarvis.mcp.israel_transport import IsraelTransitFeed

        _transit_feed = IsraelTransitFeed()
    return _transit_feed


def _extract_service_date(query: str) -> str:
    match = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", query)
    if match:
        try:
            datetime.strptime(match.group(1), "%Y-%m-%d")
            return match.group(1)
        except ValueError:
            pass
    return datetime.now(ZoneInfo("Asia/Jerusalem")).strftime("%Y-%m-%d")


def _extract_time_after(query: str) -> str:
    match = re.search(r"\b(\d{1,2}:\d{2})(?::\d{2})?\b", query)
    if match:
        hour_minute = match.group(1)
        hour, minute = (int(part) for part in hour_minute.split(":"))
        return f"{hour:02d}:{minute:02d}:00"
    return datetime.now(ZoneInfo("Asia/Jerusalem")).strftime("%H:%M:00")


def _format_gtfs_clock(value: str | None) -> str:
    if not value:
        return "שעה לא ידועה"
    seconds = 0
    try:
        parts = value.strip().split(":")
        if len(parts) != 3:
            return value
        hours, minutes, seconds_part = (int(part) for part in parts)
        seconds = hours * 3600 + minutes * 60 + seconds_part
    except ValueError:
        return value
    if seconds >= 24 * 3600:
        hours = (seconds // 3600) - 24
        minutes = (seconds % 3600) // 60
        return f"{hours:02d}:{minutes:02d} (למחרת)"
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    return f"{hours:02d}:{minutes:02d}"


def _extract_stop_name(query: str) -> str:
    cleaned = re.sub(r"[0-9]+:\d{2}(?::\d{2})?", " ", query)
    cleaned = re.sub(r"\d{4}-\d{2}-\d{2}", " ", cleaned)
    cleaned = re.sub(r"[^\w\sא-ת''\"'-]", " ", cleaned)
    noise = {
        "מה",
        "מתי",
        "אילו",
        "איזה",
        "אוטובוס",
        "אוטובוסים",
        "הרכבת",
        "רכבת",
        "תחנת",
        "תחנה",
        "יציאות",
        "יציאה",
        "היציאות",
        "נסיעה",
        "נסיעות",
        "תחבורה",
        "היום",
        "עכשיו",
        "לוח",
        "זמנים",
        "מתוכננים",
        "בשעה",
        "אחרי",
        "מ",
        "ל",
        "ב",
        "את",
        "של",
        "יש",
        "קווים",
        "קו",
        "לקו",
        "הבא",
        "האוטובוס",
        "משרד",
        "התחבורה",
    }
    words = []
    for word in cleaned.split():
        normalized = word.strip("'\"-").casefold()
        if not normalized or normalized in noise:
            continue
        if normalized.startswith("מתל"):
            normalized = normalized[1:]
        elif normalized.startswith(("ב", "ל", "מ")) and len(normalized) > 3:
            normalized = normalized[1:]
        if normalized in noise:
            continue
        words.append(normalized)
    return " ".join(words).strip()


def _format_departures(answer: dict[str, Any]) -> str:
    matched = answer.get("matched_stop") or {}
    stop_name = matched.get("stop_name") or answer.get("stop_name") or "התחנה"
    departures = answer.get("departures") or []
    if not departures:
        return (
            f"לא נמצאו יציאות מתוכננות בתחנה {stop_name} "
            f"לתאריך {answer.get('service_date') or 'היום'}."
        )
    lines = [
        f"יציאות מתוכננות מתחנת {stop_name}"
        f" ({answer.get('service_date') or 'תאריך היום'}):"
    ]
    for departure in departures[:5]:
        route = departure.get("route_short_name")
        time = departure.get("departure_time") or departure.get("arrival_time")
        headsign = departure.get("trip_headsign")
        parts = [f"{time}" if time else "שעה לא ידועה"]
        if route:
            parts.append(f"קו {route}")
        if headsign:
            parts.append(str(headsign))
        lines.append("- " + " · ".join(parts))
    lines.append("המידע הוא לוח זמנים GTFS רשמי מתוכנן, ולא תחזית זמן אמת.")
    return "\n".join(lines)


def _handle_transit_query(query: str) -> dict[str, Any]:
    from openjarvis.mcp.israel_transport import FeedUnavailable

    feed = _get_transit_feed()
    service_date = _extract_service_date(query)
    time_after = _extract_time_after(query)

    requested_pair_lines = re.findall(r"(47|48|89)", query)
    has_university = "אוניברסיטה" in query
    has_afeka = "אפקה" in query or "אפקה" in query or "מכללת" in query
    if has_university and has_afeka:
        route_lines = list(dict.fromkeys(requested_pair_lines)) or ["47", "48", "89"]
        pair_results = []
        for line in route_lines:
            outbound = feed.get_named_pair_departures(
                route_short_name=line,
                origin_stop_name="רכבת האוניברסיטה",
                destination_stop_name="מכללת אפקה",
                service_date=service_date,
                time_after=time_after,
                max_results=5,
            )
            reverse = feed.get_named_pair_departures(
                route_short_name=line,
                origin_stop_name="מכללת אפקה",
                destination_stop_name="רכבת האוניברסיטה",
                service_date=service_date,
                time_after=time_after,
                max_results=5,
            )
            pair_results.append(
                {
                    "line": line,
                    "outbound": outbound,
                    "reverse": reverse,
                }
            )
        answer_lines = [
            f"קוים 47,48,89 בין תחנת הרכבת האוניברסיטה למכללת אפקה "
            f"לתאריך {service_date}:"
        ]
        found = False
        for pair in pair_results:
            line = pair["line"]
            outbound = pair["outbound"].get("direct_trips") or []
            reverse = pair["reverse"].get("direct_trips") or []
            if outbound:
                found = True
                answer_lines.append(f"קו {line} לכיוון מכללת אפקה:")
                for trip in outbound[:5]:
                    origin_time = _format_gtfs_clock(trip["origin"]["departure_time"])
                    destination_time = _format_gtfs_clock(
                        trip["destination"]["arrival_time"]
                    )
                    answer_lines.append(f"- {origin_time} -> {destination_time}")
            if reverse:
                found = True
                answer_lines.append(f"קו {line} לכיוון תחנת הרכבת האוניברסיטה:")
                for trip in reverse[:5]:
                    origin_time = _format_gtfs_clock(trip["origin"]["departure_time"])
                    destination_time = _format_gtfs_clock(
                        trip["destination"]["arrival_time"]
                    )
                    answer_lines.append(f"- {origin_time} -> {destination_time}")
        if not found:
            answer_lines = [
                f"לא נמצאו יציאות מתוכננות ישירות בקווים המבוקשים "
                f"בין תחנת הרכבת האוניברסיטה למכללת אפקה בתאריך {service_date} "
                f"אחרי {time_after}."
            ]
        answer_lines.append("המידע הוא לוח זמנים GTFS רשמי מתוכנן, ולא תחזית זמן אמת.")
        return {
            "mode": "static_gtfs",
            "answer": "\n".join(answer_lines),
            "data": pair_results,
        }

    route_match = re.search(
        r"(?:קו|line)\s*([0-9]+[א-תA-Za-z]*)",
        query,
        flags=re.IGNORECASE,
    )
    agency_matches = {
        "דן": "דן",
        "אגד": "אגד",
        "אפיקים": "אפיקים",
        "קווים": "קווים",
        "מטרופולין": "מטרופולין",
        "נתיב אקספרס": "נתיב אקספרס",
        "רכבת ישראל": "רכבת ישראל",
    }
    agency = next(
        (agency_name for agency_name in agency_matches if agency_name in query),
        None,
    )

    try:
        if route_match:
            route_type = "2" if "רכבת" in query else "3"
            routes = feed.search_routes(
                query=route_match.group(1),
                route_type=route_type,
                max_results=50,
            )
            route_rows = routes.get("routes") or []
            if not route_rows:
                return {
                    "mode": "static_gtfs",
                    "answer": f"לא נמצא קו {route_match.group(1)} בפיד הרשמי.",
                    "data": routes,
                }
            location_query = _extract_stop_name(query)
            location_filtered = []
            if location_query:
                location_tokens = location_query.casefold().split()
                for route in route_rows:
                    route_text = " ".join(
                        str(route.get(key) or "")
                        for key in ("route_long_name", "route_desc", "agency_name")
                    ).casefold()
                    if all(token in route_text for token in location_tokens):
                        location_filtered.append(route)
            candidates = location_filtered or route_rows
            candidate = candidates[0]
            route_departures = feed.get_route_departures(
                route_id=candidate["route_id"],
                location_query=location_query or None,
                service_date=service_date,
                time_after=time_after,
                max_results=5,
            )
            departures = route_departures.get("departures") or []
            if departures:
                route_name = candidate.get("route_short_name") or route_match.group(1)
                lines = [
                    f"יציאות מתוכננות לקו {route_name}"
                    f"{(' באזור ' + location_query) if location_query else ''}"
                    f" לתאריך {service_date}:"
                ]
                for departure in departures:
                    stop_name = departure.get("stop_name") or "תחנה"
                    time = departure.get("departure_time") or departure.get(
                        "arrival_time"
                    )
                    headsign = departure.get("trip_headsign")
                    parts = [time or "שעה לא ידועה", f"תחנה: {stop_name}"]
                    if headsign:
                        parts.append(str(headsign))
                    lines.append("- " + " · ".join(parts))
                lines.append("המידע הוא לוח זמנים GTFS רשמי מתוכנן, ולא תחזית זמן אמת.")
                return {
                    "mode": "static_gtfs",
                    "answer": "\n".join(lines),
                    "data": route_departures,
                }
            lines = [f"נמצאו קווים {route_match.group(1)} בפיד הרשמי:"]
            for route in route_rows[:5]:
                lines.append(
                    "- "
                    + " · ".join(
                        value
                        for value in (
                            route.get("agency_name"),
                            route.get("route_short_name"),
                            route.get("route_long_name"),
                        )
                        if value
                    )
                )
            lines.append("המידע הוא לוח זמנים מתוכנן, לא תחזית זמן אמת.")
            return {
                "mode": "static_gtfs",
                "answer": "\n".join(lines),
                "data": routes,
            }

        if agency:
            route_type = "2" if agency == "רכבת ישראל" else "3"
            routes = feed.search_routes(
                query=agency,
                route_type=route_type,
                max_results=10,
            )
            route_rows = routes.get("routes") or []
            if route_rows:
                lines = [f"קווים של {agency} שנמצאו בפיד הרשמי:"]
                for route in route_rows[:5]:
                    lines.append(
                        "- "
                        + " · ".join(
                            value
                            for value in (
                                route.get("route_short_name"),
                                route.get("route_long_name"),
                            )
                            if value
                        )
                    )
                lines.append("המידע הוא לוח זמנים מתוכנן, לא תחזית זמן אמת.")
                return {
                    "mode": "static_gtfs",
                    "answer": "\n".join(lines),
                    "data": routes,
                }

        stop_name = _extract_stop_name(query)
        if not stop_name:
            return {
                "mode": "static_gtfs",
                "answer": "לא צוינה תחנה ברורה מספיק לשאילתה.",
                "data": {},
            }

        departures = feed.get_departures_by_name(
            stop_name=stop_name,
            service_date=service_date,
            time_after=time_after,
            max_results=5,
        )
        return {
            "mode": "static_gtfs",
            "answer": _format_departures(departures),
            "data": departures,
        }
    except (FeedUnavailable, OSError, ValueError) as exc:
        return {
            "mode": "unavailable",
            "answer": f"לא הצלחתי לקבל נתוני תחבורה כרגע: {exc}",
            "data": {},
        }


@router.post("/v1/transit/query")
async def transit_query(request: Request):
    body = await request.json()
    query = body.get("query", "")
    if not isinstance(query, str) or not query.strip():
        raise HTTPException(status_code=400, detail="'query' field is required")
    result = await asyncio.to_thread(_handle_transit_query, query.strip())
    return result


# ---------------------------------------------------------------------------
# Channel endpoints
# ---------------------------------------------------------------------------


@router.get("/v1/channels")
async def list_channels(request: Request):
    """List available messaging channels."""
    bridge = getattr(request.app.state, "channel_bridge", None)
    if bridge is None:
        return {"channels": [], "message": "Channel bridge not configured"}
    channels = bridge.list_channels()
    return {"channels": channels, "status": bridge.status().value}


@router.get("/v1/channels/telegram/activity")
async def telegram_activity(request: Request):
    """List recent Telegram conversation activity for the trusted local UI."""
    requester_id = str(
        getattr(getattr(request, "state", None), "requester_id", "") or ""
    ).strip()
    if not requester_id:
        api_key = str(
            getattr(getattr(request.app, "state", None), "api_key", "") or ""
        ).strip()
        if api_key:
            raise HTTPException(
                status_code=403,
                detail="Authenticated requester identity is required",
            )
        requester_id = "rest:local"
    try:
        from openjarvis.tools.request_context import (
            is_shared_personal_principal,
        )

        if is_shared_personal_principal(requester_id):
            raise HTTPException(
                status_code=403,
                detail="Shared and synthetic principals cannot access channel activity",
            )
    except HTTPException:
        raise
    except Exception:
        if requester_id.startswith("rest:key:"):
            raise HTTPException(
                status_code=403,
                detail="Shared principals cannot access channel activity",
            )

    bridge = getattr(request.app.state, "channel_bridge", None)
    store = getattr(bridge, "session_store", None) if bridge is not None else None
    if store is None and bridge is not None:
        store = getattr(bridge, "_session_store", None)
    if store is None:
        raise HTTPException(
            status_code=503,
            detail="Channel session store not configured",
        )
    list_sessions = getattr(store, "list_channel_sessions", None)
    if not callable(list_sessions):
        raise HTTPException(
            status_code=503,
            detail="Channel activity not supported",
        )
    try:
        limit = int(request.query_params.get("limit", "50"))
    except (TypeError, ValueError):
        limit = 50
    return {
        "sessions": list_sessions("telegram", limit=limit),
        "channel": "telegram",
    }


@router.post("/v1/channels/send")
async def channel_send(request: Request):
    """Send a message to a channel."""
    bridge = getattr(request.app.state, "channel_bridge", None)
    if bridge is None:
        raise HTTPException(status_code=503, detail="Channel bridge not configured")

    requester_id = str(
        getattr(getattr(request, "state", None), "requester_id", "") or ""
    ).strip()
    if not requester_id:
        api_key = str(
            getattr(getattr(request.app, "state", None), "api_key", "") or ""
        ).strip()
        if api_key:
            raise HTTPException(
                status_code=403,
                detail="Authenticated requester identity is required",
            )
        requester_id = "rest:local"
    correlation_id = str(
        getattr(getattr(request, "state", None), "correlation_id", "") or ""
    ).strip()
    if not correlation_id:
        correlation_id = uuid.uuid4().hex
    owner_id = str(
        getattr(getattr(request, "state", None), "owner_id", "") or requester_id
    ).strip()
    try:
        from openjarvis.tools.request_context import (
            is_shared_personal_principal,
        )

        requester_is_shared = is_shared_personal_principal(requester_id)
        owner_is_shared = bool(owner_id) and is_shared_personal_principal(owner_id)
    except Exception:
        requester_is_shared = requester_id.startswith("rest:key:")
        owner_is_shared = owner_id.startswith("rest:key:")
    if requester_is_shared or owner_is_shared:
        raise HTTPException(
            status_code=403,
            detail="Shared or synthetic principals cannot send personal channels",
        )

    body = await request.json()
    channel_name = body.get("channel", "")
    content = body.get("content", "")
    conversation_id = body.get("conversation_id", "")
    recipient = (
        body.get("recipient") or body.get("chat_id") or body.get("destination") or ""
    )
    chat_id = str(
        body.get("chat_id")
        or body.get("destination")
        or recipient
        or f"rest:{requester_id}"
    ).strip()

    if not channel_name or not content:
        raise HTTPException(
            status_code=400,
            detail="'channel' and 'content' are required",
        )
    if not recipient:
        raise HTTPException(
            status_code=400,
            detail="'recipient', 'chat_id', or 'destination' is required",
        )
    if recipient != chat_id:
        raise HTTPException(
            status_code=400,
            detail="Recipient and chat identity must agree",
        )

    if str(channel_name).strip().lower() == "telegram":
        recipient_checker = getattr(
            bridge,
            "is_telegram_recipient_allowed",
            None,
        )
        allowed_chat_ids = getattr(
            bridge,
            "_allowed_chat_ids",
            None,
        )
        allowed_user_ids = getattr(
            bridge,
            "_allowed_user_ids",
            None,
        )
        allowed_senders = getattr(
            bridge,
            "_allowed_senders",
            None,
        )

        from openjarvis.channels.telegram import (
            is_telegram_recipient_allowed,
        )

        recipient_authorized = False
        shared_api_principal = requester_id.startswith("rest:key:")
        if not shared_api_principal and (
            isinstance(allowed_chat_ids, dict)
            or isinstance(allowed_user_ids, dict)
            or isinstance(allowed_senders, dict)
        ):
            static_chat_ids = (
                allowed_chat_ids.get("telegram", "")
                if isinstance(allowed_chat_ids, dict)
                else ""
            )
            static_user_ids = (
                allowed_user_ids.get("telegram", "")
                if isinstance(allowed_user_ids, dict)
                else ""
            )
            static_senders = (
                allowed_senders.get("telegram", "")
                if isinstance(allowed_senders, dict)
                else ""
            )
            recipient_authorized = is_telegram_recipient_allowed(
                recipient,
                allowed_chat_ids=static_chat_ids,
                allowed_user_ids=static_user_ids,
                allowed_senders=static_senders,
            )

            # The real bridge can additionally authorize an explicitly
            # configured session that is not part of the static allowlists.
            bound_to_bridge = getattr(recipient_checker, "__self__", None) is bridge
            if not recipient_authorized and bound_to_bridge:
                try:
                    recipient_authorized = bool(
                        await asyncio.to_thread(
                            recipient_checker,
                            recipient,
                            requester_id=requester_id,
                            chat_id=recipient,
                            owner_id=owner_id,
                        )
                    )
                except Exception:
                    recipient_authorized = False
        elif callable(recipient_checker):
            try:
                recipient_authorized = bool(
                    await asyncio.to_thread(
                        recipient_checker,
                        recipient,
                        requester_id=requester_id,
                        chat_id=recipient,
                        owner_id=owner_id,
                    )
                )
            except Exception:
                recipient_authorized = False
        if not recipient_authorized:
            raise HTTPException(
                status_code=502,
                detail="Telegram recipient is not authorized",
            )

    send_to = getattr(bridge, "send_to", None)
    if callable(send_to):
        send_kwargs = {
            "conversation_id": conversation_id,
            "requester_id": requester_id,
            "chat_id": chat_id,
            "correlation_id": correlation_id,
            "owner_id": owner_id,
        }
        ok = await asyncio.to_thread(
            send_to,
            channel_name,
            recipient,
            content,
            **send_kwargs,
        )
    else:
        ok = await asyncio.to_thread(
            bridge.send,
            recipient,
            content,
            conversation_id=conversation_id,
            metadata={
                "requester_id": requester_id,
                "chat_id": chat_id,
                "correlation_id": correlation_id,
                "owner_id": owner_id,
            },
        )
    if not ok:
        raise HTTPException(status_code=502, detail="Failed to send message")
    return {"status": "sent", "channel": channel_name}


@router.get("/v1/channels/status")
async def channel_status(request: Request):
    """Return channel bridge connection status."""
    bridge = getattr(request.app.state, "channel_bridge", None)
    if bridge is None:
        return {"status": "not_configured"}
    payload: dict[str, Any] = {"status": bridge.status().value}
    diagnostics = getattr(bridge, "delivery_diagnostics", None)
    if callable(diagnostics):
        try:
            # SQLite under a lock: keep it off the event loop.
            snapshot = await asyncio.to_thread(diagnostics)
        except Exception:
            logging.getLogger("openjarvis.server").debug(
                "Delivery diagnostics unavailable", exc_info=True
            )
            snapshot = None
        # Counts and polling health only: no tokens, chat ids or message text.
        if isinstance(snapshot, dict):
            payload["delivery"] = snapshot
    return payload


# ---------------------------------------------------------------------------
# Security scan endpoint
# ---------------------------------------------------------------------------


@router.get("/v1/security/scan")
async def security_scan():
    """Run a read-only security environment audit and return findings."""
    from openjarvis.cli.scan_cmd import PrivacyScanner

    scanner = PrivacyScanner()
    results = await asyncio.to_thread(scanner.run_all)
    return {
        "has_warnings": any(r.status == "warn" for r in results),
        "has_failures": any(r.status == "fail" for r in results),
        "findings": [
            {
                "name": r.name,
                "status": r.status,
                "message": r.message,
                "platform": r.platform,
            }
            for r in results
        ],
    }


__all__ = ["router"]
