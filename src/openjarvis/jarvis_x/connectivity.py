"""Small connectivity state helper; it does not perform network requests."""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Connectivity(StrEnum):
    ONLINE = "online"
    OFFLINE = "offline"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ConnectivityState:
    status: Connectivity
    checked_at: float | None = None
    detail: str = ""


def classify_connectivity(
    *,
    probe_succeeded: bool | None,
    checked_at: float | None = None,
) -> ConnectivityState:
    """Classify the result of an injected, bounded connectivity probe."""
    if probe_succeeded is None:
        return ConnectivityState(Connectivity.UNKNOWN, checked_at, "No connectivity check has run.")
    if probe_succeeded:
        return ConnectivityState(Connectivity.ONLINE, checked_at, "Connectivity probe succeeded.")
    return ConnectivityState(Connectivity.OFFLINE, checked_at, "Connectivity probe failed.")
