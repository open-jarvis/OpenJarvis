"""Safety of the spec-search appliers: TOML escaping, path names, rollback, tiers."""

from __future__ import annotations

from pathlib import Path

import pytest
import tomllib

from openjarvis.learning.spec_search.execute._snapshot import (
    restore_tracked,
    snapshot_tracked,
)
from openjarvis.learning.spec_search.execute.base import ApplyContext
from openjarvis.learning.spec_search.execute.loop import _build_registry
from openjarvis.learning.spec_search.models import (
    Edit,
    EditOp,
    EditPillar,
    EditRiskTier,
)
from openjarvis.learning.spec_search.plan.risk_tier import assign_tiers

BASE_CONFIG = '[agent.simple]\ntools = ["calculator"]\n'


def _edit(op: EditOp, payload: dict, pillar: EditPillar = EditPillar.TOOLS) -> Edit:
    return Edit(
        id="e1",
        pillar=pillar,
        op=op,
        target="agents.simple.x",
        payload=payload,
        rationale="r",
        expected_improvement="c1",
        risk_tier=EditRiskTier.AUTO,
    )


@pytest.fixture
def ctx(tmp_path: Path) -> ApplyContext:
    (tmp_path / "config.toml").write_text(BASE_CONFIG)
    return ApplyContext(openjarvis_home=tmp_path, session_id="s1")


def _apply(edit: Edit, ctx: ApplyContext):
    applier = _build_registry().get(edit.op)
    result = applier.validate(edit, ctx)
    if result.ok:
        applier.apply(edit, ctx)
    return result


INJECTED_NAME = 'x"]\n\n[server]\nhost = "0.0.0.0"\n#'


def test_add_tool_rejects_toml_injection(ctx: ApplyContext) -> None:
    res = _apply(
        _edit(
            EditOp.ADD_TOOL_TO_AGENT, {"agent": "simple", "tool_name": INJECTED_NAME}
        ),
        ctx,
    )
    assert not res.ok
    assert ctx.config_path.read_text() == BASE_CONFIG


def test_edit_description_escapes_value(ctx: ApplyContext) -> None:
    desc = 'ok"\n[injected]\nkey = "value'
    res = _apply(
        _edit(
            EditOp.EDIT_TOOL_DESCRIPTION,
            {"tool_name": "calculator", "new_description": desc},
        ),
        ctx,
    )
    assert res.ok
    parsed = tomllib.loads((ctx.tools_dir / "descriptions.toml").read_text())
    assert parsed == {"calculator": {"description": desc}}


def test_edit_description_rejects_bad_tool_name(ctx: ApplyContext) -> None:
    res = _apply(
        _edit(
            EditOp.EDIT_TOOL_DESCRIPTION,
            {"tool_name": "a]\n[b", "new_description": "d"},
        ),
        ctx,
    )
    assert not res.ok


def test_set_agent_class_escapes_value(ctx: ApplyContext) -> None:
    cls = 'Foo"\n[server]\nhost = "0.0.0.0'
    res = _apply(
        _edit(
            EditOp.SET_AGENT_CLASS,
            {"agent": "simple", "new_class": cls},
            EditPillar.AGENT,
        ),
        ctx,
    )
    assert res.ok
    parsed = tomllib.loads(ctx.config_path.read_text())
    assert parsed["agent"]["simple"]["class"] == cls
    assert "server" not in parsed


@pytest.mark.parametrize("value", ["1\n[server]\nhost = 1", "1 # x\n[y]", "[[t]]\na=1"])
def test_set_param_rejects_multi_line_values(ctx: ApplyContext, value: str) -> None:
    res = _apply(
        _edit(
            EditOp.SET_AGENT_PARAM,
            {"agent": "simple", "param": "max_turns", "value": value},
            EditPillar.AGENT,
        ),
        ctx,
    )
    assert not res.ok
    assert ctx.config_path.read_text() == BASE_CONFIG


@pytest.mark.parametrize("value", [5, 0.7, True, "0.5", '"fast"'])
def test_set_param_accepts_single_values(ctx: ApplyContext, value) -> None:
    res = _apply(
        _edit(
            EditOp.SET_AGENT_PARAM,
            {"agent": "simple", "param": "knob", "value": value},
            EditPillar.AGENT,
        ),
        ctx,
    )
    assert res.ok
    parsed = tomllib.loads(ctx.config_path.read_text())
    assert "knob" in parsed["agent"]["simple"]


def test_set_param_bool_is_valid_toml(ctx: ApplyContext) -> None:
    _apply(
        _edit(
            EditOp.SET_AGENT_PARAM,
            {"agent": "simple", "param": "flag", "value": True},
            EditPillar.AGENT,
        ),
        ctx,
    )
    assert tomllib.loads(ctx.config_path.read_text())["agent"]["simple"]["flag"] is True


def test_set_model_for_query_class_escapes_model(ctx: ApplyContext) -> None:
    model = 'm"\n[server]\nhost = "0.0.0.0'
    res = _apply(
        _edit(
            EditOp.SET_MODEL_FOR_QUERY_CLASS,
            {"query_class": "code", "model": model},
            EditPillar.INTELLIGENCE,
        ),
        ctx,
    )
    assert res.ok
    parsed = tomllib.loads(ctx.config_path.read_text())
    assert parsed["learning"]["routing"]["policy_map"]["code"] == model
    assert "server" not in parsed


@pytest.mark.parametrize("agent", ["../..", "../tools", "a/b", "a\nb", ""])
def test_agent_name_cannot_escape_directory(ctx: ApplyContext, agent: str) -> None:
    (ctx.agents_dir / "simple").mkdir(parents=True)
    res = _apply(
        _edit(
            EditOp.REPLACE_SYSTEM_PROMPT,
            {"agent": agent, "new_content": "pwned"},
            EditPillar.AGENT,
        ),
        ctx,
    )
    assert not res.ok
    assert not list(ctx.openjarvis_home.parent.glob("system_prompt.md"))


def test_normal_agent_prompt_replace_still_works(ctx: ApplyContext) -> None:
    (ctx.agents_dir / "simple").mkdir(parents=True)
    res = _apply(
        _edit(
            EditOp.REPLACE_SYSTEM_PROMPT,
            {"agent": "simple", "new_content": "hello"},
            EditPillar.AGENT,
        ),
        ctx,
    )
    assert res.ok
    assert (ctx.agents_dir / "simple" / "system_prompt.md").read_text() == "hello"


def test_snapshot_restore_undoes_noop_rollback(ctx: ApplyContext) -> None:
    (ctx.agents_dir / "simple").mkdir(parents=True)
    (ctx.agents_dir / "simple" / "system_prompt.md").write_text("orig")
    snap = snapshot_tracked(ctx.openjarvis_home)

    edit = _edit(EditOp.ADD_TOOL_TO_AGENT, {"agent": "simple", "tool_name": "think"})
    applier = _build_registry().get(edit.op)
    applier.apply(edit, ctx)
    (ctx.agents_dir / "simple" / "system_prompt.md").write_text("changed")
    (ctx.tools_dir).mkdir(exist_ok=True)
    (ctx.tools_dir / "descriptions.toml").write_text("[x]\ndescription = 'y'\n")
    applier.rollback(edit, ctx)  # no-op in the appliers
    assert "think" in ctx.config_path.read_text()

    restore_tracked(ctx.openjarvis_home, snap)
    assert ctx.config_path.read_text() == BASE_CONFIG
    assert (ctx.agents_dir / "simple" / "system_prompt.md").read_text() == "orig"
    assert not (ctx.tools_dir / "descriptions.toml").exists()


@pytest.mark.parametrize("tool", ["shell_exec", "file_write", "http_request"])
def test_privileged_tools_are_routed_to_review(tool: str) -> None:
    (edit,) = assign_tiers(
        [_edit(EditOp.ADD_TOOL_TO_AGENT, {"agent": "simple", "tool_name": tool})]
    )
    assert edit.risk_tier == EditRiskTier.REVIEW


def test_harmless_tool_stays_auto() -> None:
    (edit,) = assign_tiers(
        [_edit(EditOp.ADD_TOOL_TO_AGENT, {"agent": "simple", "tool_name": "think"})]
    )
    assert edit.risk_tier == EditRiskTier.AUTO


def test_missing_tool_name_is_routed_to_review() -> None:
    (edit,) = assign_tiers([_edit(EditOp.ADD_TOOL_TO_AGENT, {"agent": "simple"})])
    assert edit.risk_tier == EditRiskTier.REVIEW


def test_gate_rejected_edit_is_rolled_back_by_orchestrator(tmp_path: Path) -> None:
    """The appliers' rollback() is a no-op; the orchestrator must undo the edit."""
    import json
    from unittest.mock import MagicMock, patch

    from openjarvis.learning.spec_search.diagnose.runner import DiagnosisResult
    from openjarvis.learning.spec_search.models import (
        AutonomyMode,
        BenchmarkSnapshot,
        FailureCluster,
    )
    from openjarvis.learning.spec_search.orchestrator import SpecSearchOrchestrator
    from openjarvis.learning.spec_search.triggers import OnDemandTrigger

    def snap(score: float) -> BenchmarkSnapshot:
        return BenchmarkSnapshot(
            benchmark_version="personal_v1",
            overall_score=score,
            cluster_scores={"c1": score},
            task_count=10,
            elapsed_seconds=1.0,
        )

    scores = iter([0.8] + [0.5] * 10)  # "before" is good, every later run is worse
    engine = MagicMock()
    engine.generate.return_value = {
        "content": json.dumps(
            {
                "edits": [
                    {
                        "id": "edit-001",
                        "pillar": "intelligence",
                        "op": "set_model_for_query_class",
                        "target": "routing.math",
                        "payload": {"query_class": "math", "model": "big-model"},
                        "rationale": "r",
                        "expected_improvement": "c1",
                        "risk_tier": "auto",
                        "references": ["t1"],
                    }
                ]
            }
        ),
        "usage": {"total_tokens": 10},
        "cost_usd": 0.0,
        "finish_reason": "stop",
    }
    orch = SpecSearchOrchestrator(
        teacher_engine=engine,
        teacher_model="m",
        trace_store=MagicMock(count=MagicMock(return_value=30)),
        benchmark_samples=[],
        student_runner=MagicMock(),
        judge=MagicMock(),
        session_store=MagicMock(),
        checkpoint_store=MagicMock(current_sha=MagicMock(return_value="abc123")),
        openjarvis_home=tmp_path,
        autonomy_mode=AutonomyMode.AUTO,
        scorer=lambda **kw: snap(next(scores)),
    )
    diag = DiagnosisResult(
        diagnosis_md="d",
        clusters=[
            FailureCluster(
                id="c1",
                description="x",
                sample_trace_ids=["t1"],
                student_failure_rate=0.5,
                teacher_success_rate=0.9,
                skill_gap="g",
            )
        ],
        cost_usd=0.0,
        tool_call_records=[],
    )
    with patch(
        "openjarvis.learning.spec_search.orchestrator.DiagnosisRunner"
    ) as runner:
        runner.return_value.run.return_value = diag
        orch.run(OnDemandTrigger())

    assert not (tmp_path / "config.toml").exists()
