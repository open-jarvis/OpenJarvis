"""Bridge JARVIS X routing decisions to existing OpenJarvis engines.

The bridge deliberately reuses the project's InferenceEngine implementations.
It does not create clients, download models, or execute tool actions.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from openjarvis.engine._stubs import InferenceEngine
from openjarvis.jarvis_x.routing import ModelRouter, RouteDecision, TaskKind


@dataclass(frozen=True, slots=True)
class EngineSelection:
    """A routing decision paired with a usable existing engine."""

    decision: RouteDecision
    engine_key: str | None
    engine: InferenceEngine | None


class EngineBridge:
    """Select an already-constructed local or cloud inference engine.

    Engine availability is determined from each engine's health() result.
    Keys are explicit so callers can identify local/cloud backends without
    relying on provider-specific model-name heuristics.
    """

    def __init__(
        self,
        engines: Mapping[str, InferenceEngine],
        *,
        prefer_local: bool = True,
    ) -> None:
        self._engines = dict(engines)
        self._prefer_local = prefer_local

    def select(self, task: TaskKind, *, online: bool) -> EngineSelection:
        local = self._healthy("local")
        cloud = self._healthy("cloud")
        decision = ModelRouter(
            local_available=local is not None,
            cloud_available=cloud is not None,
            prefer_local=self._prefer_local,
        ).decide(task, online=online)

        if decision.provider == "local":
            return EngineSelection(decision, "local", local)
        if decision.provider == "cloud":
            return EngineSelection(decision, "cloud", cloud)
        return EngineSelection(decision, None, None)

    def _healthy(self, key: str) -> InferenceEngine | None:
        engine = self._engines.get(key)
        if engine is None:
            return None
        try:
            return engine if engine.health() else None
        except Exception:
            # A broken or unreachable backend is unavailable, not fatal to routing.
            return None


__all__ = ["EngineBridge", "EngineSelection"]
