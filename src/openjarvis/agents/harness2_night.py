"""Harness² night job agent — runs the nightly PPC improver."""

from __future__ import annotations

from typing import Any, Optional

from openjarvis.agents._stubs import AgentContext, AgentResult, BaseAgent
from openjarvis.core.registry import AgentRegistry
from openjarvis.core.config import load_config
from openjarvis.learning.harness2.audit import append_audit
from openjarvis.learning.harness2.night import Harness2NightRunner, NightResult
from openjarvis.learning.harness2.paths import harness2_root


def _night_summary(result: NightResult) -> str:
    parts = [f"outcome={result.outcome}", f"detail={result.detail}"]
    if result.night_id:
        parts.append(f"night_id={result.night_id}")
    if result.after_fp:
        parts.append(f"after_fp={result.after_fp}")
    if result.dry_night:
        parts.append("dry_night=true")
    if result.adopted:
        parts.append("adopted=true")
    return "Harness² night: " + ", ".join(parts)


@AgentRegistry.register("harness2_night")
class Harness2NightAgent(BaseAgent):
    """Scheduled or manual Harness² night runner."""

    agent_id = "harness2_night"

    def run(
        self,
        input: str,
        context: Optional[AgentContext] = None,
        **kwargs: Any,
    ) -> AgentResult:
        dry_night = bool(kwargs.get("dry_night", False))
        force = bool(kwargs.get("force", False))
        self._emit_turn_start(input)
        cfg = load_config().learning.harness2
        if not cfg.enabled and not force:
            append_audit({"op": "skipped", "reason": "disabled"}, harness2_root())
            night = NightResult(
                outcome="skipped",
                detail="skipped:disabled",
                dry_night=dry_night,
            )
        else:
            night = Harness2NightRunner().run_night(dry_night=dry_night, force=force)
        summary = _night_summary(night)
        self._emit_turn_end(outcome=night.outcome)
        return AgentResult(
            content=summary,
            turns=1,
            metadata={
                "outcome": night.outcome,
                "detail": night.detail,
                "adopted": night.adopted,
                "dry_night": night.dry_night,
                "night_id": night.night_id,
                "after_fp": night.after_fp,
            },
        )


__all__ = ["Harness2NightAgent"]