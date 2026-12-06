from dataclasses import fields
from pathlib import Path

import pytest

from openjarvis.learning.harness2.ledger import assert_parallel_identity
from openjarvis.learning.harness2.types import RunView, parallel_rollout_labels, parallel_stage_labels


def test_run_view_has_no_score_field():
    names = {f.name for f in fields(RunView)}
    assert "score" not in names


def test_run_view_defaults():
    view = RunView(label="base1", run_dir=Path("/tmp/r"), delivered=False)
    assert view.artifact_text == ""
    assert view.trajectory_path is None


def test_parallel_stage_and_rollout_labels_k1():
    assert parallel_stage_labels(1) == ["inv1", "dom1", "agg1"]
    assert parallel_rollout_labels(1) == ["base1", "inv1", "dom1", "agg1"]


def test_parallel_k1_identity_ok():
    stages = ["inv1", "dom1", "agg1"]
    rollouts = ["base1", "inv1", "dom1", "agg1"]
    assert_parallel_identity(1, stages, rollouts)


def test_parallel_k2_identity_ok():
    assert_parallel_identity(2, parallel_stage_labels(2), parallel_rollout_labels(2))


def test_parallel_k1_identity_rejects_short():
    with pytest.raises(AssertionError):
        assert_parallel_identity(1, ["inv1"], ["base1"])