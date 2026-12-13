import copy
from pathlib import Path

import pytest

from openjarvis.learning.harness2.improver import FakeImprover
from openjarvis.learning.harness2.ledger import assert_parallel_identity
from openjarvis.learning.harness2.recursion import run_parallel_ppc
from openjarvis.learning.harness2.types import parallel_rollout_labels, parallel_stage_labels


def _minimal_tree() -> dict:
    return {
        "system.md": "sys",
        "guardrails.md": "base rules",
        "memory.md": "",
        "tools.md": "tools base",
        "skills": {},
        "scripts": {},
        "subagents": {},
        "plugins": {},
    }


def _stub_solver(_messages: list[dict[str, str]]) -> str:
    return "Morning briefing from shadow."


def test_run_parallel_ppc_k1_fake_improver(tmp_path: Path) -> None:
    collect = "CALENDAR: standup at nine"
    base = _minimal_tree()
    result = run_parallel_ppc(
        k=1,
        base_tree=base,
        collect_payload=collect,
        work_dir=tmp_path / "ppc",
        improver=FakeImprover(),
        solver=_stub_solver,
    )
    assert result.stages == parallel_stage_labels(1)
    assert result.rollouts == parallel_rollout_labels(1)
    assert_parallel_identity(1, result.stages, result.rollouts)
    assert result.finals == [("agg1", "Morning briefing from shadow.")]
    assert collect in result.adopted_tree["tools.md"]
    assert collect in result.adopted_tree["guardrails.md"]
    assert (tmp_path / "ppc" / "rollouts" / "base1" / "artifact.txt").is_file()


def test_validation_failure_after_retry_fell_back_to_base(tmp_path: Path) -> None:
    collect = "data"
    base = _minimal_tree()
    attempts = {"inv": 0}

    class _InvInvalidImprover(FakeImprover):
        def propose(self, dimension, evidence_dir, base_tree):  # type: ignore[override]
            if dimension == "inv":
                attempts["inv"] += 1
                bad = copy.deepcopy(base_tree)
                bad["bogus_key"] = "x"
                return bad
            return super().propose(dimension, evidence_dir, base_tree)

    result = run_parallel_ppc(
        k=1,
        base_tree=base,
        collect_payload=collect,
        work_dir=tmp_path / "ppc",
        improver=_InvInvalidImprover(),
        solver=_stub_solver,
    )
    assert attempts["inv"] == 2
    assert result.adopted_tree["tools.md"] == base["tools.md"]
    assert collect in result.adopted_tree["guardrails.md"]


def test_run_parallel_ppc_copies_library_when_present(tmp_path: Path) -> None:
    lib = tmp_path / "library" / "morning_digest"
    lib.mkdir(parents=True)
    (lib / "INDEX.md").write_text("# Index\n", encoding="utf-8")
    collect = "CALENDAR: item"
    run_parallel_ppc(
        k=1,
        base_tree=_minimal_tree(),
        collect_payload=collect,
        work_dir=tmp_path / "ppc",
        improver=FakeImprover(),
        solver=_stub_solver,
        reference_artifact_text="Yesterday digest.",
        library_dir=lib,
    )
    evidence = tmp_path / "ppc" / "evidence"
    assert (evidence / "context" / "library" / "INDEX.md").is_file()
    assert (evidence / "context" / "reference_artifact.md").read_text(
        encoding="utf-8",
    ) == "Yesterday digest."
    task = (evidence / "context" / "task.md").read_text(encoding="utf-8")
    assert "Yesterday digest." in task


def test_run_parallel_ppc_rejects_k_zero(tmp_path: Path) -> None:
    with pytest.raises(AssertionError):
        run_parallel_ppc(
            k=0,
            base_tree=_minimal_tree(),
            collect_payload="x",
            work_dir=tmp_path,
            improver=FakeImprover(),
            solver=_stub_solver,
        )