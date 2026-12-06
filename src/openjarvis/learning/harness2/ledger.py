"""Ledger identity checks before adopt (parallel PPC budget)."""

from __future__ import annotations

from openjarvis.learning.harness2.types import parallel_rollout_labels, parallel_stage_labels


def assert_parallel_identity(k: int, stages: list[str], rollouts: list[str]) -> None:
    """Raise AssertionError if stage/rollout labels do not match parallel budget k."""
    if k < 1:
        raise AssertionError(f"k must be >= 1, got {k}")
    expected_stages = parallel_stage_labels(k)
    expected_rollouts = parallel_rollout_labels(k)
    assert stages == expected_stages, (
        f"expected {len(expected_stages)} stages (2k propose + k compose) "
        f"{expected_stages!r}, got {stages!r}"
    )
    assert rollouts == expected_rollouts, (
        f"expected {len(expected_rollouts)} rollouts (k base + 2k candidate + k final) "
        f"{expected_rollouts!r}, got {rollouts!r}"
    )