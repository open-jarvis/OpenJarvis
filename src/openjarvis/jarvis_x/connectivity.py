"""Bounded online-connectivity checks for JARVIS X.

The default probe makes a small HTTPS request to Google's connectivity endpoint.
Callers may provide another trusted HTTPS endpoint for managed environments.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit

import httpx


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


def probe_connectivity(
    *,
    url: str = "https://www.google.com/generate_204",
    timeout: float = 2.5,
) -> ConnectivityState:
    """Check internet reachability with a short timeout.

    This only checks whether the configured endpoint can be reached; it does
    not guarantee that every website or cloud provider is available.
    """
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("Connectivity probe URL must be a valid HTTPS URL.")
    if not 0 < timeout <= 10:
        raise ValueError("Connectivity probe timeout must be greater than 0 and at most 10 seconds.")

    checked_at = time.time()
    try:
        response = httpx.get(url, timeout=timeout, follow_redirects=False)
        succeeded = response.status_code < 500
    except httpx.HTTPError:
        succeeded = False

    state = classify_connectivity(probe_succeeded=succeeded, checked_at=checked_at)
    if not succeeded:
        return ConnectivityState(state.status, checked_at, "Connectivity endpoint could not be reached.")
    return state


__all__ = ["Connectivity", "ConnectivityState", "classify_connectivity", "probe_connectivity"]
