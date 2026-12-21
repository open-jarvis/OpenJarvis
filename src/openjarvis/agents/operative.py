"""OperativeAgent — persistent, scheduled agent for autonomous operation.

Extends ToolUsingAgent with built-in session persistence and state recall.
Designed for Operators: autonomous agents that run on a schedule with
automatic state management between ticks.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, List, Optional

from openjarvis.agents._stubs import AgentContext, AgentResult, ToolUsingAgent
from openjarvis.core.events import EventBus
from openjarvis.core.registry import AgentRegistry
from openjarvis.core.types import Message, Role, ToolCall, ToolResult
from openjarvis.engine._stubs import InferenceEngine
from openjarvis.tools._stubs import BaseTool

logger = logging.getLogger(__name__)


@AgentRegistry.register("operative")
class OperativeAgent(ToolUsingAgent):
    """Persistent autonomous agent with built-in state management.

    The Operative agent extends the standard tool-calling loop with:

    1. **Session loading** — restores conversation history from previous ticks.
    2. **State recall** — retrieves previous state JSON from memory backend.
    3. **System prompt** — injects the operator's protocol instructions.
    4. **Tool loop** — standard function-calling loop (same as Orchestrator).
    5. **Session save** — persists the tick's prompt and response.
    6. **State persistence** — auto-persists state if the agent didn't do it
       explicitly via memory_store tool.
    """

    agent_id = "operative"
    accepts_tools = True
    _default_temperature = 0.3
    _default_max_tokens = 2048
    _default_max_turns = 20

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
        system_prompt: Optional[str] = None,
        operator_id: Optional[str] = None,
        session_store: Optional[Any] = None,
        memory_backend: Optional[Any] = None,
        interactive: bool = False,
        confirm_callback=None,
        prompt_builder: Optional[Any] = None,
        **kwargs: Any,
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
            **kwargs,
        )
        self._system_prompt = system_prompt or ""
        self._operator_id = operator_id
        self._session_store = session_store
        self._memory_backend = memory_backend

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
            return self._run_impl(input, context, **request_kwargs)

    def _run_impl(
        self,
        input: str,
        context: Optional[AgentContext] = None,
        **kwargs: Any,
    ) -> AgentResult:
        """Execute a single operator tick."""
        self._emit_turn_start(input)

        # 1. Build system prompt with state context
        sys_parts: list[str] = []
        if self._system_prompt:
            sys_parts.append(self._system_prompt)

        # 2. State recall from memory backend
        previous_state = self._recall_state()
        if previous_state:
            sys_parts.append(f"\n## Previous State\n{previous_state}")

        system_prompt = "\n\n".join(sys_parts) if sys_parts else None
        # Append authorized SOUL persona content. Private MEMORY/USER content
        # remains gated by the prompt builder's requester/lane policy.
        system_prompt = self._apply_persona(system_prompt)

        # 3. Load session history
        session_messages = self._load_session()

        # 4. Build messages
        messages = self._build_operative_messages(
            input,
            context,
            system_prompt=system_prompt,
            session_messages=session_messages,
        )
        self._begin_tool_session_from_messages(messages)

        # 5. Run function-calling tool loop
        openai_tools = self._executor.get_openai_tools() if self._tools else []
        all_tool_results: list[ToolResult] = []
        turns = 0
        content = ""
        state_stored_by_tool = False
        total_usage: dict[str, int] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        deadline = kwargs.get("_execution_deadline")
        overall_timeout = kwargs.get("timeout")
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

        def _timeout_result() -> AgentResult:
            return AgentResult(
                content=(
                    f"I couldn't finish within {timeout_seconds:.0f} seconds."
                    if timeout_seconds > 0
                    else "I couldn't finish before the shared request deadline."
                ),
                tool_results=all_tool_results,
                turns=turns,
                metadata={
                    "timed_out": True,
                    "timeout_seconds": timeout_seconds,
                },
            )

        for _turn in range(self._max_turns):
            turns += 1
            if _deadline_reached():
                return _timeout_result()

            if self._loop_guard:
                messages = self._loop_guard.compress_context(messages)

            gen_kwargs: dict[str, Any] = {}
            if openai_tools:
                gen_kwargs["tools"] = openai_tools
            if deadline is not None:
                remaining = _remaining_timeout()
                if remaining <= 0:
                    return _timeout_result()
                gen_kwargs["timeout"] = remaining
            else:
                request_timeout = kwargs.get("timeout")
                if request_timeout is not None:
                    gen_kwargs["timeout"] = request_timeout

            try:
                result = self._generate(messages, **gen_kwargs)
            except Exception as exc:
                from openjarvis.agents._utility_commands import is_timeout_error

                if deadline is not None and is_timeout_error(exc):
                    return _timeout_result()
                raise
            usage = result.get("usage", {})
            for k in total_usage:
                total_usage[k] += usage.get(k, 0)
            content = result.get("content", "")
            raw_tool_calls = result.get("tool_calls", [])

            if not raw_tool_calls:
                content = self._check_continuation(
                    result,
                    messages,
                    **gen_kwargs,
                )
                if result.get("_continuation_timed_out"):
                    return _timeout_result()
                raw_tool_calls = result.get("tool_calls", [])
                if not raw_tool_calls:
                    break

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

            messages.append(
                Message(
                    role=Role.ASSISTANT,
                    content=content,
                    tool_calls=tool_calls,
                )
            )

            for tc in tool_calls:
                # Loop guard check
                if self._loop_guard:
                    verdict = self._loop_guard.check_call(tc.name, tc.arguments)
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
                    return _timeout_result()
                tool_result = self._executor.execute(
                    tc,
                    timeout_override=remaining if deadline is not None else None,
                )
                all_tool_results.append(tool_result)

                # Track if agent stored state via memory_store
                if tc.name == "memory_store" and self._operator_id:
                    try:
                        args = json.loads(tc.arguments)
                        state_key = f"operator:{self._operator_id}:state"
                        if args.get("key", "") == state_key:
                            state_stored_by_tool = True
                    except (json.JSONDecodeError, TypeError):
                        pass

                messages.append(
                    Message(
                        role=Role.TOOL,
                        content=tool_result.content,
                        tool_call_id=tc.id,
                        name=tc.name,
                    )
                )
        else:
            # Max turns exceeded
            self._save_session(input, content)
            meta = dict(total_usage)
            meta["max_turns_exceeded"] = True
            return AgentResult(
                content=content or "Maximum turns reached without a final answer.",
                tool_results=all_tool_results,
                turns=turns,
                metadata=meta,
            )

        # 6. Save session
        self._save_session(input, content)

        # 7. Auto-persist state if agent didn't do it explicitly
        if not state_stored_by_tool:
            self._auto_persist_state(content)

        self._emit_turn_end(turns=turns, content_length=len(content))
        return AgentResult(
            content=content,
            tool_results=all_tool_results,
            turns=turns,
            metadata=total_usage,
        )

    def _build_operative_messages(
        self,
        input: str,
        context: Optional[AgentContext],
        *,
        system_prompt: Optional[str] = None,
        session_messages: Optional[list[Message]] = None,
    ) -> list[Message]:
        """Build message list with system prompt, session history, and input."""
        messages: list[Message] = []
        if system_prompt:
            messages.append(Message(role=Role.SYSTEM, content=system_prompt))
        # Inject session history (recent messages from previous ticks)
        if session_messages:
            messages.extend(session_messages)
        # Context conversation (e.g. memory injection)
        if context and context.conversation.messages:
            messages.extend(context.conversation.messages)
        messages.append(Message(role=Role.USER, content=input))
        return messages

    def _recall_state(self) -> str:
        """Retrieve previous operator state from memory backend."""
        if not self._memory_backend or not self._operator_id:
            return ""
        state_key = f"operator:{self._operator_id}:state"
        try:
            from openjarvis.tools.request_context import get_requester_id

            namespace = get_requester_id() or "rest:local"
            if namespace.startswith("rest:key:"):
                return ""
            result = self._memory_backend.retrieve(
                state_key,
                namespace=namespace,
            )
            if result:
                return result if isinstance(result, str) else str(result)
        except Exception:
            logger.debug("No previous state for operator %s", self._operator_id)
        return ""

    def _load_session(self) -> list[Message]:
        """Load recent session history for this operator."""
        if not self._session_store or not self._operator_id:
            return []
        session_id = f"operator:{self._operator_id}"
        try:
            session = self._session_store.get_or_create(session_id)
            if hasattr(session, "messages") and session.messages:
                # Return last 10 messages to avoid context overflow
                recent = session.messages[-10:]
                return [
                    Message(
                        role=Role(m.get("role", "user")),
                        content=m.get("content", ""),
                    )
                    for m in recent
                    if isinstance(m, dict)
                ]
        except Exception:
            logger.debug("Could not load session for operator %s", self._operator_id)
        return []

    def _save_session(self, input_text: str, response: str) -> None:
        """Save the tick's prompt and response to the session store."""
        if not self._session_store or not self._operator_id:
            return
        session_id = f"operator:{self._operator_id}"
        try:
            self._session_store.save_message(
                session_id,
                {"role": "user", "content": input_text},
            )
            self._session_store.save_message(
                session_id,
                {"role": "assistant", "content": response},
            )
        except Exception:
            logger.debug("Could not save session for operator %s", self._operator_id)

    def _auto_persist_state(self, content: str) -> None:
        """Auto-persist a state summary if the agent didn't store state explicitly."""
        if not self._memory_backend or not self._operator_id:
            return
        if not content or not content.strip():
            return
        state_key = f"operator:{self._operator_id}:state"
        try:
            from openjarvis.tools.request_context import (
                get_requester_id,
                is_explicit_memory_write,
                is_scheduled_lane,
                is_shared_personal_principal,
            )

            if is_scheduled_lane():
                return
            if not is_explicit_memory_write():
                return
            # Store a summary of the agent's response as state
            summary = content[:1000]
            namespace = get_requester_id() or "rest:local"
            if is_shared_personal_principal(namespace):
                return
            self._memory_backend.store(
                state_key,
                summary,
                metadata={"_openjarvis_namespace": namespace},
            )
        except Exception:
            logger.debug(
                "Could not auto-persist state for operator %s",
                self._operator_id,
            )


__all__ = ["OperativeAgent"]
