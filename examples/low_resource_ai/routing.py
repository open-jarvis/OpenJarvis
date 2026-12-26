"""Privacy-first routing for weak-device OpenJarvis assistants.

The policy is intentionally deterministic: it never sends a prompt to a remote
engine unless the caller explicitly enabled cloud use.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol


RouteName = Literal["local", "cloud"]
RequestedRoute = Literal["auto", "local", "cloud"]


class RoutingContextLike(Protocol):
    complexity_score: float
    has_code: bool
    has_math: bool
    has_reasoning: bool
    query_length: int


@dataclass(frozen=True)
class RouteDecision:
    route: RouteName
    reason: str
    complexity_score: float


def choose_route(
    context: RoutingContextLike,
    *,
    requested_route: RequestedRoute = "auto",
    allow_cloud: bool = False,
) -> RouteDecision:
    """Choose an engine without making a network call or leaking prompt text."""
    score = float(context.complexity_score)

    if requested_route == "local":
        return RouteDecision("local", "Local-only mode was explicitly selected.", score)

    if requested_route == "cloud" and not allow_cloud:
        raise PermissionError(
            "Cloud routing requires explicit consent. Re-run with --allow-cloud."
        )

    if requested_route == "cloud":
        return RouteDecision("cloud", "Cloud mode was explicitly selected.", score)

    # Auto mode is local-first. The remote engine is considered only when
    # the caller explicitly opted in and the query appears demanding.
    if not allow_cloud:
        return RouteDecision(
            "local",
            "Cloud use is disabled; the prompt stays on the configured local engine.",
            score,
        )

    if score <= 0.20 and not context.has_code:
        return RouteDecision(
            "local", "Low-complexity request; use the lightweight local model.", score
        )

    needs_more_capability = (
        context.has_code
        or (context.has_math and score > 0.20)
        or context.has_reasoning
        or score >= 0.55
        or context.query_length >= 2_000
    )
    if needs_more_capability:
        signals = []
        if context.has_code:
            signals.append("code")
        if context.has_math:
            signals.append("math")
        if context.has_reasoning:
            signals.append("reasoning")
        if score >= 0.55:
            signals.append("high complexity")
        if context.query_length >= 2_000:
            signals.append("long prompt")
        return RouteDecision(
            "cloud",
            "Complex request (" + ", ".join(signals or ["complexity score"]) + ").",
            score,
        )

    return RouteDecision(
        "local",
        "Moderate request; conserve remote usage and use the local model.",
        score,
    )
