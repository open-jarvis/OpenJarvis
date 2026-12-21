"""SimpleAgent — single-turn query-to-response agent (no tool calling)."""

from __future__ import annotations

from typing import Any, Optional

from openjarvis.agents._stubs import AgentContext, AgentResult, BaseAgent
from openjarvis.core.registry import AgentRegistry


@AgentRegistry.register("simple")
class SimpleAgent(BaseAgent):
    """Single-turn agent: query -> model -> response.  No tool calling."""

    agent_id = "simple"
    supports_managed_tool_fallback = True

    def run(
        self,
        input: str,
        context: Optional[AgentContext] = None,
        **kwargs: Any,
    ) -> AgentResult:
        """Single-turn: build messages, call engine, return result."""
        self._emit_turn_start(input)

        messages = self._build_messages(input, context)
        try:
            result = self._generate(messages, **kwargs)
        except Exception as exc:
            from openjarvis.agents._utility_commands import is_timeout_error

            if is_timeout_error(exc):
                self._emit_turn_end(turns=1, timed_out=True)
                return AgentResult(
                    content="I couldn't finish before the request deadline.",
                    turns=1,
                    metadata={"timed_out": True},
                )
            raise
        content = self._check_continuation(
            result,
            messages,
            **kwargs,
        )
        if result.get("_continuation_timed_out"):
            self._emit_turn_end(turns=1, timed_out=True)
            return AgentResult(
                content="I couldn't finish before the request deadline.",
                turns=1,
                metadata={"timed_out": True},
            )
        content = self._strip_think_tags(content)

        self._emit_turn_end(content_length=len(content))

        return AgentResult(content=content, turns=1)


__all__ = ["SimpleAgent"]
