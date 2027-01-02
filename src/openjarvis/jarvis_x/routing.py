"""Deterministic local/cloud routing primitives for JARVIS X.

This module does not call providers itself. It produces an explainable routing
decision for the existing OpenJarvis inference layer to execute.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class TaskKind(StrEnum):
    CHAT = "chat"
    REASONING = "reasoning"
    CODING = "coding"
    WEB_RESEARCH = "web_research"
    LOCAL_FILE = "local_file"
    COMPUTER_CONTROL = "computer_control"


@dataclass(frozen=True, slots=True)
class RouteDecision:
    provider: str
    reason: str
    requires_internet: bool = False


class ModelRouter:
    """Choose a route without silently assuming that cloud access is available."""

    def __init__(
        self,
        *,
        local_available: bool = True,
        cloud_available: bool = False,
        prefer_local: bool = True,
    ) -> None:
        self.local_available = local_available
        self.cloud_available = cloud_available
        self.prefer_local = prefer_local

    def decide(self, task: TaskKind, *, online: bool) -> RouteDecision:
        if task is TaskKind.WEB_RESEARCH:
            if not online:
                if self.local_available:
                    return RouteDecision(
                        "local",
                        "Internet research is unavailable offline; local assistance can still prepare or analyse supplied material.",
                        requires_internet=True,
                    )
                return RouteDecision("unavailable", "Web research needs an internet connection.", True)
            if self.cloud_available:
                return RouteDecision("cloud", "Online research requested and a cloud provider is available.", True)
            if self.local_available:
                return RouteDecision("local", "No cloud provider is configured; use local assistance.", True)
            return RouteDecision("unavailable", "No usable model provider is configured.", True)

        if not online or self.prefer_local:
            if self.local_available:
                return RouteDecision("local", "Use the local model for privacy and offline resilience.")
            if online and self.cloud_available:
                return RouteDecision("cloud", "Local model unavailable; use the configured cloud provider.")
            return RouteDecision("unavailable", "No usable model provider is available.")

        if self.cloud_available:
            return RouteDecision("cloud", "Online mode selected and cloud provider is available.")
        if self.local_available:
            return RouteDecision("local", "Cloud provider unavailable; falling back to the local model.")
        return RouteDecision("unavailable", "No usable model provider is available.")
