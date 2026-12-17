"""TraceCollector — wraps any BaseAgent to record interaction traces."""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from openjarvis.agents._stubs import AgentContext, AgentResult, BaseAgent
from openjarvis.core.events import EventBus, EventType
from openjarvis.core.types import StepType, Trace, TraceStep
from openjarvis.traces.store import TraceStore


class TraceCollector:
    """Wraps a ``BaseAgent`` and records a :class:`Trace` for every ``run()``.

    The collector subscribes to the ``EventBus`` to capture inference, tool,
    and memory events emitted during agent execution, converting them into
    ``TraceStep`` objects.  When the agent finishes, the complete ``Trace``
    is persisted to the ``TraceStore`` and published on the bus.

    Enhanced to capture full model response content, tool call arguments and
    results, and the complete conversation message history.

    Usage::

        agent = OrchestratorAgent(engine, model, tools=tools, bus=bus)
        collector = TraceCollector(agent, store=trace_store, bus=bus)
        result = collector.run("What is 2+2?")
        trace = collector.last_trace  # Rich trace with steps + messages
    """

    def __init__(
        self,
        agent: BaseAgent,
        *,
        store: Optional[TraceStore] = None,
        bus: Optional[EventBus] = None,
    ) -> None:
        self._agent = agent
        self._store = store
        self._bus = bus
        self._current_steps: list[TraceStep] = []
        self._current_model: str = ""
        self._current_engine: str = ""
        self._last_trace: Optional[Trace] = None

    def run(
        self,
        input: str,
        context: Optional[AgentContext] = None,
        **kwargs: Any,
    ) -> AgentResult:
        """Execute the wrapped agent and record a trace."""
        self._current_steps = []
        self._current_model = ""
        self._current_engine = ""

        # Subscribe to events for trace collection
        unsubs = self._subscribe()

        started_at = time.time()
        try:
            result = self._agent.run(input, context=context, **kwargs)
        finally:
            self._unsubscribe(unsubs)

        ended_at = time.time()

        # Add final respond step
        self._current_steps.append(
            TraceStep(
                step_type=StepType.RESPOND,
                timestamp=ended_at,
                duration_seconds=0.0,
                output={"content": result.content, "turns": result.turns},
            )
        )

        # Extract messages from agent result metadata
        messages: List[Dict[str, Any]] = result.metadata.get("messages", [])
        context_requester_id = ""
        context_owner_id = ""
        if context is not None:
            context_requester_id = str(
                getattr(context, "requester_id", "") or ""
            ).strip()
            context_owner_id = str(getattr(context, "owner_id", "") or "").strip()
            if not context_requester_id and isinstance(context.metadata, dict):
                context_requester_id = str(
                    context.metadata.get("requester_id", "") or ""
                ).strip()
            if not context_owner_id and isinstance(context.metadata, dict):
                context_owner_id = str(
                    context.metadata.get("owner_id", "") or ""
                ).strip()
        if context_requester_id and not context_owner_id:
            context_owner_id = context_requester_id
        if context_owner_id and not context_requester_id:
            context_requester_id = context_owner_id

        shared_or_synthetic = False
        try:
            from openjarvis.tools.request_context import (
                is_shared_personal_principal,
                is_synthetic_principal,
            )

            shared_or_synthetic = (
                is_shared_personal_principal(context_requester_id)
                or is_shared_personal_principal(context_owner_id)
                or is_synthetic_principal(context_requester_id)
                or is_synthetic_principal(context_owner_id)
            )
        except Exception:
            shared_or_synthetic = any(
                str(value or "")
                .strip()
                .startswith(
                    ("rest:key:", "synthetic:", "process:", "daemon:", "worker:")
                )
                or str(value or "").strip() == "household:shared"
                for value in (context_requester_id, context_owner_id)
            )

        # Build and persist the trace
        trace = Trace(
            query=input,
            agent=getattr(self._agent, "agent_id", "unknown"),
            model=self._current_model,
            engine=self._current_engine,
            steps=list(self._current_steps),
            result=result.content,
            messages=messages,
            started_at=started_at,
            ended_at=ended_at,
            owner_id=context_owner_id,
            requester_id=context_requester_id,
        )
        # Recompute totals from steps
        for step in trace.steps:
            trace.total_latency_seconds += step.duration_seconds
            trace.total_tokens += step.output.get("tokens", 0)

        self._last_trace = trace

        if self._store is not None and not shared_or_synthetic:
            self._store.save(trace)

        if self._bus is not None and not shared_or_synthetic:
            self._bus.publish(EventType.TRACE_COMPLETE, {"trace": trace})

        return result

    @property
    def last_trace(self) -> Optional[Trace]:
        """Return the trace from the most recent ``run()``."""
        return self._last_trace

    # -- event handlers --------------------------------------------------------

    def _subscribe(self) -> list[tuple]:
        if self._bus is None:
            return []
        handlers = [
            (EventType.INFERENCE_START, self._on_inference_start),
            (EventType.INFERENCE_END, self._on_inference_end),
            (EventType.TOOL_CALL_START, self._on_tool_start),
            (EventType.TOOL_CALL_END, self._on_tool_end),
            (EventType.MEMORY_RETRIEVE, self._on_memory_retrieve),
        ]
        for evt_type, handler in handlers:
            self._bus.subscribe(evt_type, handler)
        return handlers

    def _unsubscribe(self, handlers: list[tuple]) -> None:
        if self._bus is None:
            return
        for evt_type, handler in handlers:
            self._bus.unsubscribe(evt_type, handler)

    def _on_inference_start(self, event: Any) -> None:
        self._current_model = event.data.get("model", self._current_model)
        self._current_engine = event.data.get("engine", self._current_engine)
        self._inference_start_time = event.timestamp

    def _on_inference_end(self, event: Any) -> None:
        start = getattr(self, "_inference_start_time", event.timestamp)
        data = event.data
        usage = data.get("usage", {})
        self._current_steps.append(
            TraceStep(
                step_type=StepType.GENERATE,
                timestamp=start,
                duration_seconds=event.timestamp - start,
                input={"model": self._current_model},
                output={
                    "prompt_tokens": usage.get("prompt_tokens", 0),
                    "completion_tokens": usage.get("completion_tokens", 0),
                    "total_tokens": usage.get("total_tokens", 0),
                    "tokens": usage.get(
                        "total_tokens",
                        data.get("total_tokens", 0),
                    ),
                    "content": data.get("content", ""),
                    "tool_calls": data.get("tool_calls", []),
                    "tool_results": data.get("tool_results", []),
                    "content_blocks": data.get("content_blocks", []),
                    "finish_reason": data.get("finish_reason", ""),
                },
                metadata={
                    "engine": self._current_engine,
                    "ttft": data.get("ttft", 0.0),
                    "energy_joules": data.get("energy_joules", 0.0),
                    "power_watts": data.get("power_watts", 0.0),
                    "gpu_utilization_pct": data.get(
                        "gpu_utilization_pct",
                        0.0,
                    ),
                    "throughput_tok_per_sec": data.get(
                        "throughput_tok_per_sec",
                        0.0,
                    ),
                },
            )
        )

    def _on_tool_start(self, event: Any) -> None:
        self._tool_start_time = event.timestamp
        self._tool_start_data = event.data

    def _on_tool_end(self, event: Any) -> None:
        start = getattr(self, "_tool_start_time", event.timestamp)
        start_data = getattr(self, "_tool_start_data", {})
        # Pull through any metadata the tool attached to its ToolResult
        # (e.g. SkillTool's skill/skill_source/skill_kind tags) so the
        # SkillOptimizer can bucket traces by skill name.
        result_metadata = event.data.get("metadata") or {}
        self._current_steps.append(
            TraceStep(
                step_type=StepType.TOOL_CALL,
                timestamp=start,
                duration_seconds=event.data.get(
                    "latency",
                    event.timestamp - start,
                ),
                input={
                    "tool": event.data.get("tool", ""),
                    "arguments": start_data.get("arguments", {}),
                },
                output={
                    "success": event.data.get("success", False),
                    "result": event.data.get("result", ""),
                },
                metadata=dict(result_metadata),
            )
        )

    def _on_memory_retrieve(self, event: Any) -> None:
        self._current_steps.append(
            TraceStep(
                step_type=StepType.RETRIEVE,
                timestamp=event.timestamp,
                duration_seconds=event.data.get("latency", 0.0),
                input={"query": event.data.get("query", "")},
                output={
                    "num_results": event.data.get("num_results", 0),
                },
            )
        )


def record_response_trace(
    store: Optional[TraceStore],
    *,
    query: str,
    result: str,
    model: str = "",
    engine: str = "",
    agent: str = "server",
    started_at: float,
    ended_at: float,
    requester_id: str = "",
    owner_id: str = "",
) -> Optional[Trace]:
    """Persist a minimal single-step ``Trace`` for a non-agent response.

    The streaming SSE and WebSocket chat paths stream straight from the
    engine, bypassing the agent (and therefore ``TraceCollector``). They call
    this so those interactions still land in ``traces.db`` — otherwise streamed
    chats, which are the desktop GUI's main path, would never produce traces.

    Best-effort: returns the saved ``Trace`` or ``None`` (when *store* is
    ``None`` or persistence raised), and never propagates an exception into the
    caller's response path.
    """
    if store is None:
        return None
    try:
        from openjarvis.tools.request_context import (
            is_shared_personal_principal,
            is_synthetic_principal,
        )

        if (
            is_shared_personal_principal(requester_id)
            or is_shared_personal_principal(owner_id)
            or is_synthetic_principal(requester_id)
            or is_synthetic_principal(owner_id)
        ):
            return None
    except Exception:
        if any(
            str(value or "")
            .strip()
            .startswith(("rest:key:", "synthetic:", "process:", "daemon:", "worker:"))
            or str(value or "").strip() == "household:shared"
            for value in (requester_id, owner_id)
        ):
            return None
    try:
        duration = max(0.0, ended_at - started_at)
        trace = Trace(
            query=query,
            agent=agent,
            model=model,
            engine=engine,
            result=result,
            started_at=started_at,
            ended_at=ended_at,
            requester_id=requester_id,
            owner_id=owner_id,
            steps=[
                TraceStep(
                    step_type=StepType.RESPOND,
                    timestamp=ended_at,
                    duration_seconds=duration,
                    output={"content": result},
                )
            ],
        )
        trace.total_latency_seconds = duration
        store.save(trace)
        return trace
    except Exception:
        import logging

        logging.getLogger("openjarvis.traces").debug(
            "record_response_trace failed", exc_info=True
        )
        return None


__all__ = ["TraceCollector", "record_response_trace"]
