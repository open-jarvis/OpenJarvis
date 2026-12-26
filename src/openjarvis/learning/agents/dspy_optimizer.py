"""DSPy agent optimizer -- programmatic pipeline optimization.

Wraps an agent's reasoning pipeline as a DSPy Module and optimizes
it end-to-end using DSPy teleprompters. Outputs TOML-compatible
config updates written via AgentConfigEvolver.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from importlib.util import find_spec
from typing import Any, Callable, Dict, List, Optional

from openjarvis.core.config import DSPyOptimizerConfig
from openjarvis.core.registry import LearningRegistry
from openjarvis.learning._stubs import AgentLearningPolicy

logger = logging.getLogger(__name__)

# Detect availability without loading DSPy or its persistent cache at startup.
try:
    HAS_DSPY = find_spec("dspy") is not None
except (ImportError, ValueError):
    HAS_DSPY = False
dspy: Any = None

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
_FAILED_OUTCOMES = frozenset({"error", "failure", "failed"})

MetricFn = Callable[[Any, Any, Any], float | bool]


def _token_f1(expected: str, predicted: str) -> float:
    """Compute normalized token-level F1 in ``[0.0, 1.0]``."""
    exp_clean = expected.strip()
    pred_clean = predicted.strip()
    if not exp_clean or not pred_clean:
        return 0.0
    if exp_clean.lower() == pred_clean.lower():
        return 1.0

    exp_tokens = _TOKEN_RE.findall(exp_clean.lower())
    pred_tokens = _TOKEN_RE.findall(pred_clean.lower())
    if not exp_tokens or not pred_tokens:
        return 0.0
    if exp_tokens == pred_tokens:
        return 1.0

    common = sum((Counter(exp_tokens) & Counter(pred_tokens)).values())
    if common == 0:
        return 0.0
    precision = common / len(pred_tokens)
    recall = common / len(exp_tokens)
    return (2.0 * precision * recall) / (precision + recall)


def _score_prediction(
    example: Any,
    prediction: Any,
    trace: Any = None,
    *,
    threshold: float = 0.7,
) -> float | bool:
    """Evaluate a DSPy prediction against ``example.answer``.

    In evaluation mode (``trace is None``) returns a continuous token-F1
    score in ``[0.0, 1.0]``. During bootstrapping (``trace is not None``)
    returns a boolean indicating whether the score meets *threshold* so
    low-quality predictions are not accepted as few-shot demos.
    """
    expected = str(getattr(example, "answer", "") or "")
    predicted = str(getattr(prediction, "answer", "") or "")
    score = _token_f1(expected, predicted)
    if trace is not None:
        return score >= threshold
    return score


def _select_reference_traces(
    traces: List[Any],
    *,
    min_feedback: float,
) -> List[Any]:
    """Filter usable traces and deduplicate by query (keeping best feedback)."""
    best_by_query: Dict[str, tuple[float, Any]] = {}
    order: List[str] = []

    for tr in traces:
        query = getattr(tr, "query", None)
        answer = getattr(tr, "result", None)
        if not isinstance(query, str) or not query.strip():
            continue
        if not isinstance(answer, str) or not answer.strip():
            continue

        outcome = str(getattr(tr, "outcome", "") or "").lower()
        if outcome in _FAILED_OUTCOMES:
            continue

        feedback = getattr(tr, "feedback", None)
        if feedback is not None and float(feedback) < min_feedback:
            continue

        rank_score = float(feedback) if feedback is not None else min_feedback
        if query not in best_by_query:
            best_by_query[query] = (rank_score, tr)
            order.append(query)
        elif rank_score > best_by_query[query][0]:
            best_by_query[query] = (rank_score, tr)

    return [best_by_query[q][1] for q in order]


class DSPyAgentOptimizer:
    """Optimize agent configs using DSPy teleprompters.

    Parameters
    ----------
    config:
        DSPyOptimizerConfig controlling optimizer type and parameters.
    metric_fn:
        Optional custom DSPy metric ``(example, prediction, trace=None)``.
        Defaults to normalized answer-similarity scoring against
        ``example.answer`` gated by ``config.metric_threshold``.
    """

    def __init__(
        self,
        config: DSPyOptimizerConfig,
        *,
        metric_fn: Optional[MetricFn] = None,
    ) -> None:
        self.config = config
        self.metric_fn = metric_fn

    def optimize(
        self,
        trace_store: Any,
        *,
        metric_fn: Optional[MetricFn] = None,
    ) -> Dict[str, Any]:
        """Run DSPy optimization on traces from the store.

        1. Extract traces and convert to DSPy Examples
        2. Build a DSPy Module mirroring the agent pipeline
        3. Run the configured teleprompter
        4. Extract optimized parameters as TOML updates
        5. Write via AgentConfigEvolver if config_dir is set
        """
        # Get traces
        kwargs: Dict[str, Any] = {"limit": 10_000}
        if self.config.agent_filter:
            kwargs["agent"] = self.config.agent_filter
        traces = trace_store.list_traces(**kwargs)

        if len(traces) < self.config.min_traces:
            return {
                "status": "skipped",
                "reason": (
                    f"only {len(traces)} traces, min_traces={self.config.min_traces}"
                ),
            }

        if not HAS_DSPY:
            return {
                "status": "error",
                "reason": (
                    "DSPy is missing. The learning-dspy extra is temporarily "
                    "unavailable due to orjson advisories."
                ),
            }

        active_metric = metric_fn if metric_fn is not None else self.metric_fn

        try:
            optimized = self._run_dspy_optimization(traces, metric_fn=active_metric)
        except Exception as exc:
            logger.warning("DSPy optimization failed: %s", exc)
            return {"status": "error", "reason": str(exc)}

        if optimized is None:
            return {
                "status": "skipped",
                "reason": (
                    f"fewer than {self.config.min_traces} usable traces "
                    f"meeting metric_threshold={self.config.metric_threshold}"
                ),
            }

        config_updates = self._to_config_updates(optimized)

        # Write configs if config_dir is set
        if self.config.config_dir:
            self._write_configs(config_updates)

        return {
            "status": "completed",
            "traces_used": len(traces),
            "config_updates": config_updates,
        }

    def _run_dspy_optimization(
        self,
        traces: List[Any],
        *,
        metric_fn: Optional[MetricFn] = None,
    ) -> Optional[Dict[str, Any]]:
        """Run the DSPy teleprompter on converted trace examples."""
        global dspy
        if dspy is None:
            import importlib

            dspy = importlib.import_module("dspy")
        # DiskCache has no published fix for unsafe deserialization. Keep
        # optimizer responses in memory and never read persistent cache entries.
        # Missing cache controls fail through optimize() before any model call.
        dspy.configure_cache(
            enable_disk_cache=False,
            enable_memory_cache=True,
            restrict_pickle=True,
        )

        selected_traces = _select_reference_traces(
            traces,
            min_feedback=self.config.metric_threshold,
        )
        if len(selected_traces) < self.config.min_traces:
            return None

        # Convert filtered reference traces to dspy.Example objects
        examples = [
            dspy.Example(
                question=t.query,
                answer=t.result,
            ).with_inputs("question")
            for t in selected_traces
        ]

        threshold = self.config.metric_threshold
        if metric_fn is not None:
            metric = metric_fn
        else:

            def metric(
                example: Any, prediction: Any, trace: Any = None
            ) -> float | bool:
                return _score_prediction(
                    example, prediction, trace=trace, threshold=threshold
                )

        # Build a minimal DSPy program
        class AgentModule(dspy.Module):
            def __init__(self_inner: Any) -> None:
                super().__init__()
                self_inner.generate = dspy.ChainOfThought("question -> answer")

            def forward(self_inner: Any, question: str) -> Any:
                return self_inner.generate(question=question)

        program = AgentModule()

        # Select optimizer
        optimizer_name = self.config.optimizer
        if optimizer_name == "BootstrapFewShotWithRandomSearch":
            teleprompter = dspy.BootstrapFewShotWithRandomSearch(
                metric=metric,
                max_bootstrapped_demos=self.config.max_bootstrapped_demos,
                max_labeled_demos=self.config.max_labeled_demos,
                num_candidate_programs=self.config.num_candidate_programs,
            )
        elif optimizer_name == "BootstrapFewShot":
            teleprompter = dspy.BootstrapFewShot(
                metric=metric,
                max_bootstrapped_demos=self.config.max_bootstrapped_demos,
                max_labeled_demos=self.config.max_labeled_demos,
            )
        else:
            teleprompter = dspy.BootstrapFewShot(
                metric=metric,
                max_bootstrapped_demos=self.config.max_bootstrapped_demos,
            )

        # Split data for train/validation
        if len(examples) >= 2:
            split = max(1, min(len(examples) - 1, int(len(examples) * 0.8)))
            train_set = examples[:split]
            val_set = examples[split:]
        else:
            train_set = examples
            val_set = []

        if optimizer_name == "BootstrapFewShotWithRandomSearch" and val_set:
            optimized_program = teleprompter.compile(
                program, trainset=train_set, valset=val_set
            )
        else:
            optimized_program = teleprompter.compile(program, trainset=train_set)

        # Extract optimized parameters
        result: Dict[str, Any] = {}
        # ChainOfThought wraps its predictor; BootstrapFewShot attaches demos
        # to that predictor, not to the ChainOfThought module.
        generate = getattr(optimized_program, "generate", None)
        predictor = getattr(generate, "predict", generate)
        demos = getattr(predictor, "demos", None)
        if demos is not None:
            result["few_shot_examples"] = [
                {"input": d.question, "output": d.answer}
                for d in demos
                if hasattr(d, "question") and hasattr(d, "answer")
            ]

        return result

    def _to_config_updates(self, optimized: Dict[str, Any]) -> Dict[str, Any]:
        """Convert DSPy optimization results to TOML-compatible config."""
        updates: Dict[str, Any] = {}

        if self.config.optimize_system_prompt and "system_prompt" in optimized:
            updates["system_prompt"] = optimized["system_prompt"]

        if self.config.optimize_few_shot and "few_shot_examples" in optimized:
            updates["few_shot_examples"] = optimized["few_shot_examples"]

        if self.config.optimize_tool_descriptions and "tool_descriptions" in optimized:
            updates["tool_descriptions"] = optimized["tool_descriptions"]

        return updates

    def _write_configs(self, config_updates: Dict[str, Any]) -> None:
        """Write updated configs via AgentConfigEvolver."""
        import pathlib

        from openjarvis.learning.agents.agent_evolver import (
            AgentConfigEvolver,
        )

        evolver = AgentConfigEvolver.__new__(AgentConfigEvolver)
        evolver._config_dir = pathlib.Path(self.config.config_dir)
        evolver._history_dir = evolver._config_dir / ".history"
        evolver._config_dir.mkdir(parents=True, exist_ok=True)
        evolver._history_dir.mkdir(parents=True, exist_ok=True)

        agent_name = self.config.agent_filter or "default"
        evolver.write_config(
            agent_name,
            tools=config_updates.get("tools", []),
            system_prompt=config_updates.get("system_prompt", ""),
        )


@LearningRegistry.register("dspy")
class _DSPyLearningPolicy(AgentLearningPolicy):
    """Wrapper to register DSPyAgentOptimizer in the LearningRegistry."""

    def __init__(self, **kwargs: object) -> None:
        pass

    def update(self, trace_store: Any, **kwargs: object) -> Dict[str, Any]:
        config = DSPyOptimizerConfig()
        metric_fn = kwargs.get("metric_fn")
        optimizer = DSPyAgentOptimizer(
            config,
            metric_fn=metric_fn if callable(metric_fn) else None,
        )
        return optimizer.optimize(trace_store)


__all__ = ["DSPyAgentOptimizer"]
