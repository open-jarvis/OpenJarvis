"""Harness² PPC value types (score-blind run views and parallel stage labels)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True)
class RunView:
    """Shadow or probe run snapshot for contrastive selection (no grader score)."""

    label: str
    run_dir: Path
    delivered: bool
    artifact_text: str = ""
    trajectory_path: Path | None = None


def _indexed(prefix: str, k: int) -> list[str]:
    return [f"{prefix}{i}" for i in range(1, k + 1)]


def parallel_stage_labels(k: int) -> list[str]:
    """Parallel improver stages: k INV propose + k DOM propose + k compose."""
    return _indexed("inv", k) + _indexed("dom", k) + _indexed("agg", k)


def parallel_rollout_labels(k: int) -> list[str]:
    """Parallel rollouts: k base + 2k candidates (INV+DOM) + k composed finals."""
    return _indexed("base", k) + _indexed("inv", k) + _indexed("dom", k) + _indexed("agg", k)