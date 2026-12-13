"""Parallel Propose–Probe–Compose driver (Harness² budget k)."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from openjarvis.learning.harness2.config import Harness2LimitsConfig
from openjarvis.learning.harness2.evidence import build_evidence_dir
from openjarvis.learning.harness2.improver import ImproverClient
from openjarvis.learning.harness2.ledger import assert_parallel_identity
from openjarvis.learning.harness2.shadow import shadow_digest
from openjarvis.learning.harness2.tree import validate_tree
from openjarvis.learning.harness2.types import RunView, parallel_rollout_labels, parallel_stage_labels

_Solver = Callable[[list[dict[str, str]]], str]


@dataclass(slots=True)
class PPCResult:
    finals: list[tuple[str, str]]
    stages: list[str]
    rollouts: list[str]
    adopted_tree: dict[str, Any]
    selected_label: str


def run_parallel_ppc(
    *,
    k: int,
    base_tree: dict[str, Any],
    collect_payload: str,
    work_dir: Path,
    improver: ImproverClient,
    solver: _Solver,
    always_on_char_cap: int | None = None,
    reference_artifact_text: str | None = None,
    library_dir: Path | None = None,
) -> PPCResult:
    """Run parallel PPC for budget *k* (base → propose → probe → compose → select)."""
    if k < 1:
        raise AssertionError(f"k must be >= 1, got {k}")

    cap = (
        always_on_char_cap
        if always_on_char_cap is not None
        else Harness2LimitsConfig().always_on_char_cap
    )
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    rollouts_root = work_dir / "rollouts"
    rollouts_root.mkdir(parents=True, exist_ok=True)

    base_views: list[RunView] = []
    trees_by_label: dict[str, dict[str, Any]] = {}
    rollouts: list[str] = []

    for i in range(1, k + 1):
        label = f"base{i}"
        view = shadow_digest(
            tree=base_tree,
            collect_payload=collect_payload,
            run_dir=rollouts_root / label,
            solver=solver,
        )
        base_views.append(view)
        trees_by_label[label] = copy.deepcopy(base_tree)
        rollouts.append(label)

    evidence_dir = work_dir / "evidence"
    task_text = "morning_digest shadow"
    if reference_artifact_text:
        task_text = (
            f"{task_text}\n\nPrior live digest artifact for contrast:\n"
            f"{reference_artifact_text.strip()}"
        )
    resolved_library = library_dir if library_dir is not None and library_dir.is_dir() else None
    build_evidence_dir(
        evidence_dir,
        task_text=task_text,
        collect_payload=collect_payload,
        run_views=base_views,
        library_dir=resolved_library,
        reference_artifact_text=reference_artifact_text,
    )

    inv_trees: list[dict[str, Any]] = []
    dom_trees: list[dict[str, Any]] = []
    stages: list[str] = []

    for i in range(1, k + 1):
        inv_label = f"inv{i}"
        stages.append(inv_label)
        inv_tree = _stage_tree(
            lambda: improver.propose("inv", evidence_dir, base_tree),
            base_tree,
            cap=cap,
        )
        inv_trees.append(inv_tree)
        shadow_digest(
            tree=inv_tree,
            collect_payload=collect_payload,
            run_dir=rollouts_root / inv_label,
            solver=solver,
        )
        trees_by_label[inv_label] = copy.deepcopy(inv_tree)
        rollouts.append(inv_label)

        dom_label = f"dom{i}"
        stages.append(dom_label)
        dom_tree = _stage_tree(
            lambda: improver.propose("dom", evidence_dir, base_tree),
            base_tree,
            cap=cap,
        )
        dom_trees.append(dom_tree)
        shadow_digest(
            tree=dom_tree,
            collect_payload=collect_payload,
            run_dir=rollouts_root / dom_label,
            solver=solver,
        )
        trees_by_label[dom_label] = copy.deepcopy(dom_tree)
        rollouts.append(dom_label)

    finals: list[tuple[str, str]] = []
    for i in range(1, k + 1):
        agg_label = f"agg{i}"
        stages.append(agg_label)
        idx = i - 1
        agg_tree = _stage_tree(
            lambda idx=idx: improver.compose(
                evidence_dir,
                base_tree,
                inv_trees[idx],
                dom_trees[idx],
            ),
            base_tree,
            cap=cap,
        )
        view = shadow_digest(
            tree=agg_tree,
            collect_payload=collect_payload,
            run_dir=rollouts_root / agg_label,
            solver=solver,
        )
        trees_by_label[agg_label] = copy.deepcopy(agg_tree)
        rollouts.append(agg_label)
        finals.append((agg_label, view.artifact_text))

    selected = improver.select(finals)
    adopted_tree = copy.deepcopy(trees_by_label[selected])

    assert stages == parallel_stage_labels(k)
    assert rollouts == parallel_rollout_labels(k)
    assert_parallel_identity(k, stages, rollouts)

    return PPCResult(
        finals=finals,
        stages=stages,
        rollouts=rollouts,
        adopted_tree=adopted_tree,
        selected_label=selected,
    )


def _stage_tree(
    produce: Callable[[], dict[str, Any]],
    base_tree: dict[str, Any],
    *,
    cap: int,
) -> dict[str, Any]:
    """Validate improver output; retry produce once; else inherit base harness."""
    from openjarvis.learning.harness2.improver import ImproverValidationError

    for _ in range(2):
        try:
            candidate = produce()
        except ImproverValidationError:
            raise
        except (ValueError, TypeError):
            # Malformed model JSON mid-stage → retry / fall back to base.
            continue
        if not validate_tree(candidate, always_on_char_cap=cap):
            return candidate
    return copy.deepcopy(base_tree)