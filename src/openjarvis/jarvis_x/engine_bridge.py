"""Bridge JARVIS X routing decisions to existing OpenJarvis engines."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from openjarvis.core.config import JarvisConfig
from openjarvis.engine._discovery import discover_engines
from openjarvis.engine._stubs import InferenceEngine
from openjarvis.jarvis_x.routing import ModelRouter, RouteDecision, TaskKind


@dataclass(frozen=True, slots=True)
class EngineSelection:
    """A routing decision paired with a usable existing engine."""

    decision: RouteDecision
    engine_key: str | None
    engine: InferenceEngine | None


class EngineBridge:
    """Select an existing engine using native OpenJarvis registry keys.

    Cloud engines are identified by their is_cloud attribute, with the
    conventional "cloud" key retained as a compatibility fallback. Other
    engines (for example "ollama" or "llamacpp") are treated as local.
    """

    def __init__(self, engines: Mapping[str, InferenceEngine], *, prefer_local: bool = True) -> None:
        self._engines = dict(engines)
        self._prefer_local = prefer_local

    @classmethod
    def from_config(cls, config: JarvisConfig, *, prefer_local: bool = True) -> "EngineBridge":
        """Discover healthy configured engines using OpenJarvis native discovery."""
        return cls(dict(discover_engines(config)), prefer_local=prefer_local)

    def select(self, task: TaskKind, *, online: bool) -> EngineSelection:
        local_key, local = self._first_healthy(cloud=False)
        cloud_key, cloud = self._first_healthy(cloud=True)
        decision = ModelRouter(
            local_available=local is not None,
            cloud_available=cloud is not None,
            prefer_local=self._prefer_local,
        ).decide(task, online=online)
        if decision.provider == "local":
            return EngineSelection(decision, local_key, local)
        if decision.provider == "cloud":
            return EngineSelection(decision, cloud_key, cloud)
        return EngineSelection(decision, None, None)

    def _first_healthy(self, *, cloud: bool) -> tuple[str | None, InferenceEngine | None]:
        for key, engine in self._engines.items():
            is_cloud = bool(getattr(engine, "is_cloud", False)) or key == "cloud"
            if is_cloud != cloud:
                continue
            try:
                if engine.health():
                    return key, engine
            except Exception:
                continue
        return None, None


__all__ = ["EngineBridge", "EngineSelection"]
