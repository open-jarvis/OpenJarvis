"""Tests for the DSPy agent optimizer (mocked -- no dspy dependency required)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


class TestDSPyOptimizerConfig:
    def test_default_config(self) -> None:
        from openjarvis.core.config import DSPyOptimizerConfig

        cfg = DSPyOptimizerConfig()
        assert cfg.optimizer == "BootstrapFewShotWithRandomSearch"
        assert cfg.max_bootstrapped_demos == 4
        assert cfg.min_traces == 20

    def test_optimizer_init(self) -> None:
        from openjarvis.core.config import DSPyOptimizerConfig
        from openjarvis.learning.agents.dspy_optimizer import DSPyAgentOptimizer

        cfg = DSPyOptimizerConfig()
        optimizer = DSPyAgentOptimizer(cfg)
        assert optimizer.config is cfg


class TestDSPyOptimizerTraceConversion:
    def test_missing_safe_cache_controls_fail_before_model_use(self, monkeypatch):
        import openjarvis.learning.agents.dspy_optimizer as mod
        from openjarvis.core.config import DSPyOptimizerConfig

        model = MagicMock()
        monkeypatch.setattr(mod, "HAS_DSPY", True)
        monkeypatch.setattr(mod, "dspy", SimpleNamespace(ChainOfThought=model))
        store = SimpleNamespace(list_traces=lambda **kwargs: [SimpleNamespace()])
        optimizer = mod.DSPyAgentOptimizer(DSPyOptimizerConfig(min_traces=1))

        result = optimizer.optimize(store)

        assert result["status"] == "error"
        model.assert_not_called()

    def test_too_few_traces_skipped(self) -> None:
        from openjarvis.core.config import DSPyOptimizerConfig
        from openjarvis.learning.agents.dspy_optimizer import DSPyAgentOptimizer

        optimizer = DSPyAgentOptimizer(DSPyOptimizerConfig(min_traces=10))
        mock_store = MagicMock()
        mock_store.list_traces.return_value = []

        result = optimizer.optimize(mock_store)
        assert result["status"] == "skipped"

    def test_optimize_returns_toml_updates(self) -> None:
        from openjarvis.core.config import DSPyOptimizerConfig
        from openjarvis.core.types import StepType, Trace, TraceStep
        from openjarvis.learning.agents.dspy_optimizer import DSPyAgentOptimizer

        cfg = DSPyOptimizerConfig(min_traces=1)
        optimizer = DSPyAgentOptimizer(cfg)

        # Create mock traces
        now = time.time()
        traces = []
        for i in range(5):
            traces.append(
                Trace(
                    query=f"test query {i}",
                    agent="native_react",
                    model="qwen3:8b",
                    result=f"result {i}",
                    outcome="success",
                    feedback=0.9,
                    started_at=now,
                    ended_at=now + 1,
                    total_tokens=100,
                    total_latency_seconds=1.0,
                    steps=[
                        TraceStep(
                            step_type=StepType.GENERATE,
                            timestamp=now,
                            duration_seconds=0.5,
                        )
                    ],
                )
            )

        mock_store = MagicMock()
        mock_store.list_traces.return_value = traces

        # Mock dspy so the test works without the dependency
        import openjarvis.learning.agents.dspy_optimizer as mod

        with patch.object(mod, "HAS_DSPY", True):
            with patch.object(
                optimizer,
                "_run_dspy_optimization",
                return_value={
                    "system_prompt": "You are a helpful assistant.",
                    "few_shot_examples": [{"input": "hi", "output": "hello"}],
                },
            ):
                result = optimizer.optimize(mock_store)
                assert result["status"] == "completed"
                assert "config_updates" in result

    def test_extracts_demos_from_compiled_chain_of_thought(self, monkeypatch) -> None:
        """DSPy stores compiled ChainOfThought demos on its inner predictor."""
        import openjarvis.learning.agents.dspy_optimizer as mod
        from openjarvis.core.config import DSPyOptimizerConfig

        class FakeExample:
            def __init__(self, *, question: str, answer: str) -> None:
                fake_dspy.configure_cache.assert_called_once_with(
                    enable_disk_cache=False,
                    enable_memory_cache=True,
                    restrict_pickle=True,
                )
                self.question = question
                self.answer = answer

            def with_inputs(self, *names: str):
                assert names == ("question",)
                return self

        class FakeModule:
            pass

        class FakeChainOfThought:
            def __init__(self, signature: str) -> None:
                assert signature == "question -> answer"

        class FakeBootstrapFewShot:
            def __init__(self, **kwargs) -> None:
                pass

            def compile(self, program, *, trainset):
                assert isinstance(program.generate, FakeChainOfThought)
                assert trainset[0].question == "How are you?"
                demos = [FakeExample(question="How are you?", answer="Well")]
                return SimpleNamespace(
                    generate=SimpleNamespace(predict=SimpleNamespace(demos=demos))
                )

        fake_dspy = SimpleNamespace(
            Example=FakeExample,
            Module=FakeModule,
            ChainOfThought=FakeChainOfThought,
            BootstrapFewShot=FakeBootstrapFewShot,
            configure_cache=MagicMock(),
        )
        monkeypatch.setattr(mod, "dspy", fake_dspy)
        monkeypatch.setattr(mod, "HAS_DSPY", True)

        optimizer = mod.DSPyAgentOptimizer(
            DSPyOptimizerConfig(optimizer="BootstrapFewShot", min_traces=1)
        )
        trace = SimpleNamespace(query="How are you?", result="Well", feedback=1.0)
        store = SimpleNamespace(list_traces=lambda **kwargs: [trace])

        result = optimizer.optimize(store)

        assert result["status"] == "completed"
        fake_dspy.configure_cache.assert_called_once_with(
            enable_disk_cache=False,
            enable_memory_cache=True,
            restrict_pickle=True,
        )
        assert result["config_updates"]["few_shot_examples"] == [
            {"input": "How are you?", "output": "Well"}
        ]

    def test_default_metric_evaluates_prediction_and_gates_bootstrapping(
        self, monkeypatch
    ) -> None:
        """Metric inspects prediction.answer instead of returning trace.feedback."""
        import openjarvis.learning.agents.dspy_optimizer as mod
        from openjarvis.core.config import DSPyOptimizerConfig

        captured_metric = {}

        class FakeExample:
            def __init__(self, *, question: str, answer: str) -> None:
                self.question = question
                self.answer = answer

            def with_inputs(self, *names: str):
                return self

        class FakeModule:
            pass

        class FakeChainOfThought:
            def __init__(self, signature: str) -> None:
                self.signature = signature

        class FakeRandomSearch:
            def __init__(self, *, metric, **kwargs) -> None:
                captured_metric["fn"] = metric

            def compile(self, program, *, trainset, valset=None):
                captured_metric["trainset"] = trainset
                captured_metric["valset"] = valset
                return SimpleNamespace(
                    generate=SimpleNamespace(predict=SimpleNamespace(demos=[]))
                )

        fake_dspy = SimpleNamespace(
            Example=FakeExample,
            Module=FakeModule,
            ChainOfThought=FakeChainOfThought,
            BootstrapFewShotWithRandomSearch=FakeRandomSearch,
            configure_cache=MagicMock(),
        )
        monkeypatch.setattr(mod, "dspy", fake_dspy)
        monkeypatch.setattr(mod, "HAS_DSPY", True)

        traces = [
            SimpleNamespace(
                query="What is 2+2?", result="4", feedback=1.0, outcome="success"
            ),
            SimpleNamespace(
                query="Capital of France?",
                result="Paris",
                feedback=0.95,
                outcome="success",
            ),
            # Low-feedback and error traces must be filtered out of reference examples
            SimpleNamespace(
                query="Broken query", result="bad", feedback=0.1, outcome="success"
            ),
            SimpleNamespace(
                query="Errored query", result="err", feedback=0.9, outcome="error"
            ),
        ]
        store = SimpleNamespace(list_traces=lambda **kw: traces)
        optimizer = mod.DSPyAgentOptimizer(
            DSPyOptimizerConfig(
                optimizer="BootstrapFewShotWithRandomSearch",
                min_traces=1,
                metric_threshold=0.7,
            )
        )

        result = optimizer.optimize(store)
        assert result["status"] == "completed"

        # Low-feedback and errored traces excluded; held-out valset passed
        assert [ex.question for ex in captured_metric["trainset"]] == ["What is 2+2?"]
        assert [ex.question for ex in captured_metric["valset"]] == [
            "Capital of France?"
        ]

        metric = captured_metric["fn"]
        ex = FakeExample(question="What is 2+2?", answer="4")

        # Evaluation mode (trace=None): exact match > wrong/empty answer
        assert metric(ex, SimpleNamespace(answer="4")) == 1.0
        assert metric(ex, SimpleNamespace(answer="5")) == 0.0
        assert metric(ex, SimpleNamespace(answer="")) == 0.0

        # Bootstrapping mode (trace is not None): boolean gated by metric_threshold
        assert metric(ex, SimpleNamespace(answer="4"), trace=["step"]) is True
        assert metric(ex, SimpleNamespace(answer="5"), trace=["step"]) is False
        assert metric(ex, SimpleNamespace(answer=""), trace=["step"]) is False

    def test_custom_metric_fn_override_and_all_low_feedback_skipped(
        self, monkeypatch
    ) -> None:
        import openjarvis.learning.agents.dspy_optimizer as mod
        from openjarvis.core.config import DSPyOptimizerConfig

        seen_metric = {}

        class FakeExample:
            def __init__(self, *, question: str, answer: str) -> None:
                self.question = question
                self.answer = answer

            def with_inputs(self, *names: str):
                return self

        class FakeBootstrapFewShot:
            def __init__(self, *, metric, **kwargs) -> None:
                seen_metric["fn"] = metric

            def compile(self, program, *, trainset):
                return SimpleNamespace(
                    generate=SimpleNamespace(predict=SimpleNamespace(demos=[]))
                )

        fake_dspy = SimpleNamespace(
            Example=FakeExample,
            Module=type("FakeModule", (), {}),
            ChainOfThought=lambda sig: None,
            BootstrapFewShot=FakeBootstrapFewShot,
            configure_cache=MagicMock(),
        )
        monkeypatch.setattr(mod, "dspy", fake_dspy)
        monkeypatch.setattr(mod, "HAS_DSPY", True)

        # Low-feedback traces below threshold -> cleanly skipped
        bad_store = SimpleNamespace(
            list_traces=lambda **kw: [
                SimpleNamespace(
                    query="q", result="bad", feedback=0.2, outcome="success"
                )
            ]
        )
        opt = mod.DSPyAgentOptimizer(
            DSPyOptimizerConfig(
                optimizer="BootstrapFewShot", min_traces=1, metric_threshold=0.7
            )
        )
        assert opt.optimize(bad_store)["status"] == "skipped"

        # Custom metric_fn is wired directly to the teleprompter
        custom_metric = lambda ex, pred, trace=None: 0.77  # noqa: E731
        good_store = SimpleNamespace(
            list_traces=lambda **kw: [
                SimpleNamespace(
                    query="q", result="good", feedback=0.9, outcome="success"
                )
            ]
        )
        opt_custom = mod.DSPyAgentOptimizer(
            DSPyOptimizerConfig(optimizer="BootstrapFewShot", min_traces=1),
            metric_fn=custom_metric,
        )
        res = opt_custom.optimize(good_store)
        assert res["status"] == "completed"
        assert seen_metric["fn"] is custom_metric


def test_importing_optimizer_does_not_load_optional_sdk(tmp_path):
    (tmp_path / "dspy.py").write_text(
        "raise AssertionError('SDK imported at startup')\n"
    )
    source = Path(__file__).resolve().parents[3] / "src"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; "
            "from openjarvis.learning.agents import dspy_optimizer as m; "
            "assert m.HAS_DSPY; assert 'dspy' not in sys.modules",
        ],
        env={**os.environ, "PYTHONPATH": str(tmp_path) + os.pathsep + str(source)},
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
