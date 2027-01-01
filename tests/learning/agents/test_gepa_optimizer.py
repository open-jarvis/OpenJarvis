"""Tests for the GEPA agent optimizer (mocked -- no gepa dependency required)."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


def _make_trace(
    query: str = "What is 2+2?",
    result: str = "4",
    feedback: float = 0.9,
    tool: str = "calculator",
):
    from openjarvis.core.types import StepType, Trace, TraceStep

    now = time.time()
    steps = [
        TraceStep(
            step_type=StepType.GENERATE,
            timestamp=now,
            duration_seconds=0.5,
        )
    ]
    if tool:
        steps.append(
            TraceStep(
                step_type=StepType.TOOL_CALL,
                timestamp=now + 0.1,
                duration_seconds=0.2,
                input={"tool": tool},
                output={"result": result},
            )
        )
    return Trace(
        query=query,
        agent="native_react",
        model="qwen3:8b",
        result=result,
        outcome="success",
        feedback=feedback,
        started_at=now,
        ended_at=now + 1,
        total_tokens=100,
        total_latency_seconds=1.0,
        steps=steps,
    )


class TestGEPAOptimizerConfig:
    def test_default_config(self) -> None:
        from openjarvis.core.config import GEPAOptimizerConfig

        cfg = GEPAOptimizerConfig()
        assert cfg.max_metric_calls == 150
        assert cfg.population_size == 10
        assert cfg.min_traces == 20

    def test_optimizer_init(self) -> None:
        from openjarvis.core.config import GEPAOptimizerConfig
        from openjarvis.learning.agents.gepa_optimizer import GEPAAgentOptimizer

        cfg = GEPAOptimizerConfig()
        optimizer = GEPAAgentOptimizer(cfg)
        assert optimizer.config is cfg


class TestGEPAOptimizerOptimize:
    def test_too_few_traces_skipped(self) -> None:
        from openjarvis.core.config import GEPAOptimizerConfig
        from openjarvis.learning.agents.gepa_optimizer import GEPAAgentOptimizer

        optimizer = GEPAAgentOptimizer(GEPAOptimizerConfig(min_traces=10))
        mock_store = MagicMock()
        mock_store.list_traces.return_value = []

        result = optimizer.optimize(mock_store)
        assert result["status"] == "skipped"

    def test_no_gepa_reports_error(self) -> None:
        from openjarvis.core.config import GEPAOptimizerConfig
        from openjarvis.learning.agents.gepa_optimizer import GEPAAgentOptimizer

        cfg = GEPAOptimizerConfig(min_traces=1)
        optimizer = GEPAAgentOptimizer(cfg)

        mock_store = MagicMock()
        mock_store.list_traces.return_value = [
            _make_trace(query="test", result="result")
        ]

        # Ensure gepa is not available
        with patch.dict("sys.modules", {"gepa": None}):
            with patch(
                "openjarvis.learning.agents.gepa_optimizer.HAS_GEPA",
                False,
            ):
                result = optimizer.optimize(mock_store)
                assert result["status"] == "error"
                assert "gepa" in result["reason"].lower()

    def test_missing_eval_fn_reports_error(self, monkeypatch) -> None:
        import openjarvis.learning.agents.gepa_optimizer as mod
        from openjarvis.core.config import GEPAOptimizerConfig

        monkeypatch.setattr(mod, "HAS_GEPA", True)
        optimizer = mod.GEPAAgentOptimizer(
            GEPAOptimizerConfig(min_traces=1, reflection_lm="fake-lm")
        )
        store = SimpleNamespace(list_traces=lambda **kw: [_make_trace()])

        result = optimizer.optimize(store)
        assert result["status"] == "error"
        assert "eval_fn" in result["reason"]

    def test_missing_reflection_lm_reports_error(self, monkeypatch) -> None:
        import openjarvis.learning.agents.gepa_optimizer as mod
        from openjarvis.core.config import GEPAOptimizerConfig

        monkeypatch.setattr(mod, "HAS_GEPA", True)
        monkeypatch.setattr(mod, "gepa", SimpleNamespace(optimize=MagicMock()))
        optimizer = mod.GEPAAgentOptimizer(
            GEPAOptimizerConfig(min_traces=1),
            eval_fn=lambda cand, q: ("ok", 1.0),
        )
        store = SimpleNamespace(list_traces=lambda **kw: [_make_trace()])

        result = optimizer.optimize(store)
        assert result["status"] == "error"
        assert "reflection_lm" in result["reason"]

    def test_calls_gepa_optimize_api_and_parses_typed_updates(
        self, monkeypatch
    ) -> None:
        """Calls gepa.optimize (not GEPAOptimizer) and parses string outputs."""
        import openjarvis.learning.agents.gepa_optimizer as mod
        from openjarvis.core.config import GEPAOptimizerConfig

        captured: dict = {}

        def fake_optimize(**kwargs):
            captured.update(kwargs)
            adapter = kwargs["adapter"]
            seed = kwargs["seed_candidate"]
            # Verify adapter.evaluate differentiates candidates
            seed_eval = adapter.evaluate(kwargs["trainset"], seed, capture_traces=True)
            improved = {
                "system_prompt": "Always verify arithmetic.",
                "tools": json.dumps(["calculator", "python"]),
                "max_turns": "8",
                "temperature": "0.15",
            }
            improved_eval = adapter.evaluate(
                kwargs["trainset"], improved, capture_traces=True
            )
            assert improved_eval.scores[0] > seed_eval.scores[0]

            reflective = adapter.make_reflective_dataset(
                seed, seed_eval, ["system_prompt", "tools"]
            )
            assert set(reflective.keys()) == {"system_prompt", "tools"}
            assert reflective["system_prompt"][0]["Inputs"]["query"] == "What is 2+2?"

            return SimpleNamespace(best_candidate=improved)

        fake_gepa = SimpleNamespace(optimize=fake_optimize)
        monkeypatch.setattr(mod, "HAS_GEPA", True)
        monkeypatch.setattr(mod, "gepa", fake_gepa)

        def eval_fn(candidate, query):
            if "verify arithmetic" in candidate.get("system_prompt", ""):
                return ("4", 0.95, {"feedback": "exact match"})
            return ("5", 0.1, {"feedback": "wrong answer"})

        traces = [
            _make_trace(query="What is 2+2?", result="4", tool="calculator"),
            _make_trace(query="What is 3+3?", result="6", tool="calculator"),
            _make_trace(query="What is 4+4?", result="8", tool="calculator"),
        ]
        store = SimpleNamespace(list_traces=lambda **kw: traces)
        cfg = GEPAOptimizerConfig(
            min_traces=1,
            reflection_lm="openai/gpt-4o-mini",
            max_metric_calls=40,
            assessment_batch_size=2,
        )
        optimizer = mod.GEPAAgentOptimizer(cfg, eval_fn=eval_fn)

        result = optimizer.optimize(store)

        assert result["status"] == "completed"
        assert captured["reflection_lm"] == "openai/gpt-4o-mini"
        assert captured["max_metric_calls"] == 40
        assert captured["reflection_minibatch_size"] == 2
        assert all(isinstance(v, str) for v in captured["seed_candidate"].values())
        assert captured["trainset"] == ["What is 2+2?", "What is 3+3?"]
        assert captured["valset"] == ["What is 4+4?"]

        updates = result["config_updates"]
        assert updates["system_prompt"] == "Always verify arithmetic."
        assert updates["tools"] == ["calculator", "python"]
        assert updates["max_turns"] == 8
        assert updates["temperature"] == pytest.approx(0.15)


class TestOpenJarvisGEPAAdapter:
    def test_adapter_init(self) -> None:
        from openjarvis.core.config import GEPAOptimizerConfig
        from openjarvis.learning.agents.gepa_optimizer import (
            OpenJarvisGEPAAdapter,
        )

        mock_store = MagicMock()
        adapter = OpenJarvisGEPAAdapter(
            mock_store,
            "native_react",
            GEPAOptimizerConfig(),
        )
        assert adapter.agent_name == "native_react"
        # GEPA's ReflectiveMutationProposer accesses adapter.propose_new_texts directly.
        assert hasattr(adapter, "propose_new_texts")
        assert adapter.propose_new_texts is None

    def test_evaluate_requires_eval_fn(self) -> None:
        from openjarvis.core.config import GEPAOptimizerConfig
        from openjarvis.learning.agents.gepa_optimizer import OpenJarvisGEPAAdapter

        store = SimpleNamespace(list_traces=lambda **kw: [_make_trace()])
        adapter = OpenJarvisGEPAAdapter(store, "native_react", GEPAOptimizerConfig())
        adapter.load_traces()

        with pytest.raises(ValueError, match="eval_fn"):
            adapter.evaluate(["What is 2+2?"], {"system_prompt": "Be accurate."})

    def test_evaluate_scores_different_candidates_differently(self) -> None:
        """Distinct candidates must be scored by eval_fn, not static trace feedback."""
        from openjarvis.core.config import GEPAOptimizerConfig
        from openjarvis.learning.agents.gepa_optimizer import OpenJarvisGEPAAdapter

        store = SimpleNamespace(list_traces=lambda **kw: [_make_trace(feedback=0.9)])

        def eval_fn(candidate, query):
            if (
                "calculator" in candidate.get("tools", [])
                and candidate.get("system_prompt") == "Be accurate."
            ):
                return ("4", 0.95)
            return ("wrong", 0.05)

        adapter = OpenJarvisGEPAAdapter(
            store,
            "native_react",
            GEPAOptimizerConfig(),
            eval_fn=eval_fn,
        )
        adapter.load_traces()

        good = adapter.evaluate(
            ["What is 2+2?"],
            {"system_prompt": "Be accurate.", "tools": '["calculator"]'},
            capture_traces=True,
        )
        bad = adapter.evaluate(
            ["What is 2+2?"],
            {"system_prompt": "Output nonsense.", "tools": "[]"},
            capture_traces=True,
        )

        assert good.scores == [0.95]
        assert bad.scores == [0.05]
        assert good.outputs == ["4"]
        assert bad.outputs == ["wrong"]
        assert good.scores != bad.scores
        assert bad.trajectories[0]["reference_result"] == "4"

    def test_evaluate_isolates_per_example_exception(self) -> None:
        from openjarvis.core.config import GEPAOptimizerConfig
        from openjarvis.learning.agents.gepa_optimizer import OpenJarvisGEPAAdapter

        def flaky_eval(candidate, query):
            if query == "bad":
                raise RuntimeError("boom")
            return ("ok", 0.8)

        adapter = OpenJarvisGEPAAdapter(
            SimpleNamespace(list_traces=lambda **kw: []),
            "native_react",
            GEPAOptimizerConfig(),
            eval_fn=flaky_eval,
        )
        batch_res = adapter.evaluate(["good", "bad"], {"system_prompt": "hi"}, True)

        assert batch_res.scores == [0.8, 0.0]
        assert batch_res.trajectories[1]["error"] == "boom"

    def test_make_reflective_dataset_returns_component_mapping(self) -> None:
        from openjarvis.core.config import GEPAOptimizerConfig
        from openjarvis.learning.agents.gepa_optimizer import OpenJarvisGEPAAdapter

        store = SimpleNamespace(list_traces=lambda **kw: [_make_trace()])
        adapter = OpenJarvisGEPAAdapter(
            store,
            "native_react",
            GEPAOptimizerConfig(),
            eval_fn=lambda cand, q: ("5", 0.1, {"feedback": "off by one"}),
        )
        adapter.load_traces()

        candidate = {"system_prompt": "Guess quickly."}
        eval_batch = adapter.evaluate(["What is 2+2?"], candidate, capture_traces=True)
        reflective = adapter.make_reflective_dataset(
            candidate, eval_batch, ["system_prompt"]
        )

        assert isinstance(reflective, dict)
        assert list(reflective.keys()) == ["system_prompt"]
        record = reflective["system_prompt"][0]
        assert record["Inputs"]["current_value"] == "Guess quickly."
        assert record["Generated Outputs"] == "5"
        assert "score=0.100" in record["Feedback"]
        assert "off by one" in record["Feedback"]
        assert "reference_output=4" in record["Feedback"]
