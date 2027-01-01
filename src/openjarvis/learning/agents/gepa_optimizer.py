"""GEPA agent optimizer -- Pareto-efficient evolutionary optimization.

Uses GEPA's adapter pattern to bridge OpenJarvis traces and a live candidate
evaluator into GEPA's evolutionary optimization framework (``gepa.optimize``).
Outputs TOML config updates written via AgentConfigEvolver.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from openjarvis.core.config import GEPAOptimizerConfig
from openjarvis.core.registry import LearningRegistry
from openjarvis.learning._stubs import AgentLearningPolicy

logger = logging.getLogger(__name__)

# Optional dependency
try:
    import gepa

    HAS_GEPA = True
except ImportError:
    HAS_GEPA = False
    gepa = None  # type: ignore[assignment]


CandidateEvalFn = Callable[[Dict[str, Any], str], Any]


@dataclass
class _FallbackEvaluationBatch:
    """Minimal fallback matching ``gepa.core.adapter.EvaluationBatch``."""

    outputs: List[Any]
    scores: List[float]
    trajectories: Optional[List[Dict[str, Any]]] = None


def _make_evaluation_batch(
    outputs: List[Any],
    scores: List[float],
    trajectories: Optional[List[Dict[str, Any]]] = None,
) -> Any:
    """Construct ``gepa.EvaluationBatch`` when available, else fallback."""
    batch_cls = getattr(gepa, "EvaluationBatch", None) if gepa is not None else None
    if batch_cls is not None:
        return batch_cls(
            outputs=outputs,
            scores=scores,
            trajectories=trajectories,
        )
    return _FallbackEvaluationBatch(
        outputs=outputs,
        scores=scores,
        trajectories=trajectories,
    )


def _parse_tools(raw: Any) -> List[str]:
    """Parse a serialized or native tool list into clean tool names."""
    if isinstance(raw, list):
        return [str(t).strip() for t in raw if str(t).strip()]
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(t).strip() for t in parsed if str(t).strip()]
        except (ValueError, TypeError):
            pass
        return [
            part.strip().strip("\"'[]")
            for part in text.replace("\n", ",").split(",")
            if part.strip().strip("\"'[]")
        ]
    return []


def _parse_max_turns(raw: Any, default: int = 10) -> int:
    """Parse ``max_turns`` safely into a positive integer."""
    if isinstance(raw, bool):
        return default
    try:
        value = int(float(str(raw).strip()))
    except (ValueError, TypeError):
        return default
    return max(1, value)


def _parse_temperature(raw: Any, default: float = 0.3) -> float:
    """Parse ``temperature`` safely into a bounded finite float."""
    if isinstance(raw, bool):
        return default
    try:
        value = float(str(raw).strip())
    except (ValueError, TypeError):
        return default
    if not math.isfinite(value):
        return default
    return max(0.0, min(2.0, value))


def _parse_candidate(
    candidate: Mapping[str, Any],
    *,
    default_max_turns: int = 10,
    default_temperature: float = 0.3,
) -> Dict[str, Any]:
    """Convert GEPA string candidate entries into typed agent config values."""
    parsed: Dict[str, Any] = dict(candidate)
    if "system_prompt" in parsed:
        parsed["system_prompt"] = str(parsed["system_prompt"])
    if "tools" in parsed:
        parsed["tools"] = _parse_tools(parsed["tools"])
    if "max_turns" in parsed:
        parsed["max_turns"] = _parse_max_turns(
            parsed["max_turns"], default=default_max_turns
        )
    if "temperature" in parsed:
        parsed["temperature"] = _parse_temperature(
            parsed["temperature"], default=default_temperature
        )
    return parsed


def _normalize_eval_result(raw: Any) -> tuple[str, float, Dict[str, Any]]:
    """Normalize ``eval_fn`` outputs into ``(output, score, diagnostics)``."""
    if isinstance(raw, dict):
        output = str(raw.get("output", ""))
        score = float(raw.get("score", 0.0))
        diagnostics = dict(raw)
    elif isinstance(raw, tuple):
        if len(raw) == 3:
            output = str(raw[0])
            score = float(raw[1])
            diagnostics = dict(raw[2]) if isinstance(raw[2], dict) else {}
        elif len(raw) == 2:
            output = str(raw[0])
            score = float(raw[1])
            diagnostics = {}
        else:
            raise ValueError(
                f"eval_fn tuple result must have 2 or 3 items, got {len(raw)}"
            )
    elif isinstance(raw, (int, float)) and not isinstance(raw, bool):
        output = ""
        score = float(raw)
        diagnostics = {}
    else:
        raise TypeError(f"Unsupported eval_fn return type: {type(raw).__name__}")

    if not math.isfinite(score):
        score = 0.0
    return output, score, diagnostics


class OpenJarvisGEPAAdapter:
    """Implements GEPA's ``GEPAAdapter`` protocol for OpenJarvis agents.

    Bridges trace queries and a live candidate evaluator into GEPA via
    ``evaluate()`` and ``make_reflective_dataset()``.

    Parameters
    ----------
    trace_store:
        Store providing ``list_traces(**kwargs)``.
    agent_name:
        Agent identifier used to filter reference traces.
    config:
        GEPA optimizer configuration.
    eval_fn:
        Callable ``(candidate, query)`` that executes and scores a proposed
        candidate on a query, returning a ``float`` score, ``(output, score)``,
        ``(output, score, diagnostics)``, or a dict with ``score`` (and optional
        ``output``, ``feedback``, ``error``).
    """

    propose_new_texts: Optional[Callable[..., Dict[str, str]]] = None

    def __init__(
        self,
        trace_store: Any,
        agent_name: str,
        config: GEPAOptimizerConfig,
        eval_fn: Optional[CandidateEvalFn] = None,
    ) -> None:
        self.trace_store = trace_store
        self.agent_name = agent_name
        self.config = config
        self.eval_fn = eval_fn
        self._traces: List[Any] = []
        self._best_trace_by_query: Dict[str, Any] = {}

    def load_traces(self) -> None:
        """Load historical reference traces from the store."""
        kwargs: Dict[str, Any] = {"limit": 10_000}
        if self.agent_name:
            kwargs["agent"] = self.agent_name
        self._traces = self.trace_store.list_traces(**kwargs)
        self._best_trace_by_query = {}
        for trace in self._traces:
            query = getattr(trace, "query", None)
            if not query:
                continue
            prev = self._best_trace_by_query.get(query)
            prev_fb = (prev.feedback or 0.0) if prev is not None else float("-inf")
            curr_fb = trace.feedback if trace.feedback is not None else 0.0
            if prev is None or curr_fb > prev_fb:
                self._best_trace_by_query[query] = trace

    def evaluate(
        self,
        batch: Sequence[Any],
        candidate: Mapping[str, Any],
        capture_traces: bool = False,
    ) -> Any:
        """Evaluate *candidate* on *batch* via ``eval_fn``.

        Conforms to ``gepa.core.adapter.GEPAAdapter.evaluate`` and returns an
        ``EvaluationBatch`` with aligned ``outputs``, ``scores``, and optional
        ``trajectories``.
        """
        if self.eval_fn is None:
            raise ValueError(
                "OpenJarvisGEPAAdapter requires an eval_fn to evaluate "
                "candidate configurations; historical trace feedback cannot "
                "score unseen candidates."
            )

        parsed_candidate = _parse_candidate(candidate)
        outputs: List[Any] = []
        scores: List[float] = []
        trajectories: Optional[List[Dict[str, Any]]] = [] if capture_traces else None

        for item in batch:
            if isinstance(item, str):
                query = item
            elif isinstance(item, Mapping) and "query" in item:
                query = str(item["query"])
            else:
                query = str(getattr(item, "query", item))

            ref_trace = self._best_trace_by_query.get(query)

            try:
                raw_result = self.eval_fn(dict(parsed_candidate), query)
                output, score, diagnostics = _normalize_eval_result(raw_result)
                error_msg = diagnostics.get("error")
            except Exception as exc:
                logger.debug("Candidate evaluation failed for query %r: %s", query, exc)
                output = ""
                score = 0.0
                diagnostics = {}
                error_msg = str(exc)

            outputs.append(output)
            scores.append(score)

            if capture_traces and trajectories is not None:
                trajectories.append(
                    {
                        "query": query,
                        "candidate": dict(candidate),
                        "output": output,
                        "score": score,
                        "feedback": diagnostics.get("feedback", ""),
                        "error": error_msg,
                        "tool_calls": diagnostics.get("tool_calls", []),
                        "reference_result": (
                            getattr(ref_trace, "result", None)
                            if ref_trace is not None
                            else None
                        ),
                        "reference_feedback": (
                            getattr(ref_trace, "feedback", None)
                            if ref_trace is not None
                            else None
                        ),
                    }
                )

        return _make_evaluation_batch(
            outputs=outputs,
            scores=scores,
            trajectories=trajectories,
        )

    def assess(
        self,
        batch: List[Any],
        candidate: Dict[str, Any],
        capture_traces: bool = False,
    ) -> Dict[str, Any]:
        """Backwards-compatible wrapper over :meth:`evaluate`."""
        eval_batch = self.evaluate(batch, candidate, capture_traces=capture_traces)
        result: Dict[str, Any] = {
            "outputs": list(eval_batch.outputs),
            "scores": list(eval_batch.scores),
        }
        if capture_traces:
            result["traces"] = list(eval_batch.trajectories or [])
        return result

    def make_reflective_dataset(
        self,
        candidate: Mapping[str, str],
        eval_batch: Any,
        components_to_update: Sequence[str],
    ) -> Dict[str, List[Dict[str, Any]]]:
        """Build GEPA's per-component reflective dataset from *eval_batch*.

        Conforms to ``gepa.core.adapter.GEPAAdapter.make_reflective_dataset``:
        returns a dict mapping each component name to a list of JSON-safe
        diagnostic records for the reflection LM.
        """
        trajectories = getattr(eval_batch, "trajectories", None) or []
        outputs = getattr(eval_batch, "outputs", None) or []
        scores = getattr(eval_batch, "scores", None) or []

        if not trajectories and outputs:
            trajectories = [
                {
                    "query": "",
                    "output": out,
                    "score": scores[idx] if idx < len(scores) else 0.0,
                }
                for idx, out in enumerate(outputs)
            ]

        reflective_dataset: Dict[str, List[Dict[str, Any]]] = {}
        for comp in components_to_update:
            records: List[Dict[str, Any]] = []
            current_val = str(candidate.get(comp, ""))
            for traj in trajectories:
                score = float(traj.get("score", 0.0))
                feedback_parts = [f"score={score:.3f}"]
                if traj.get("feedback"):
                    feedback_parts.append(str(traj["feedback"]))
                if traj.get("error"):
                    feedback_parts.append(f"error={traj['error']}")
                if traj.get("tool_calls"):
                    feedback_parts.append(f"tool_calls={traj['tool_calls']}")
                if traj.get("reference_result"):
                    ref_preview = str(traj["reference_result"])[:200]
                    feedback_parts.append(f"reference_output={ref_preview}")

                records.append(
                    {
                        "Inputs": {
                            "query": str(traj.get("query", "")),
                            "component": comp,
                            "current_value": current_val,
                        },
                        "Generated Outputs": str(traj.get("output", "")),
                        "Feedback": "; ".join(feedback_parts),
                    }
                )
            reflective_dataset[comp] = records

        return reflective_dataset


class GEPAAgentOptimizer:
    """Optimize agent configs using GEPA evolutionary optimization.

    Parameters
    ----------
    config:
        GEPAOptimizerConfig controlling optimization parameters.
    eval_fn:
        Callable ``(candidate, query)`` used by :class:`OpenJarvisGEPAAdapter`
        to score each proposed candidate.
    reflection_lm:
        Optional reflection LM name or callable passed to ``gepa.optimize``.
        Overrides ``config.reflection_lm`` when provided.
    """

    def __init__(
        self,
        config: GEPAOptimizerConfig,
        *,
        eval_fn: Optional[CandidateEvalFn] = None,
        reflection_lm: Any = None,
    ) -> None:
        self.config = config
        self.eval_fn = eval_fn
        self.reflection_lm = reflection_lm

    def optimize(
        self,
        trace_store: Any,
        *,
        eval_fn: Optional[CandidateEvalFn] = None,
        reflection_lm: Any = None,
    ) -> Dict[str, Any]:
        """Run GEPA optimization on traces from the store.

        1. Load traces and build the GEPA adapter
        2. Define the string seed candidate for enabled agent config fields
        3. Run ``gepa.optimize`` with the live candidate evaluator
        4. Convert best candidate back into typed TOML updates
        5. Write via AgentConfigEvolver if config_dir is set
        """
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

        if not HAS_GEPA:
            return {
                "status": "error",
                "reason": (
                    "gepa not installed (pip install 'openjarvis[learning-gepa]')"
                ),
            }

        active_eval_fn = eval_fn if eval_fn is not None else self.eval_fn
        if active_eval_fn is None:
            return {
                "status": "error",
                "reason": (
                    "GEPA optimization requires an eval_fn to evaluate "
                    "candidate configurations against queries"
                ),
            }

        initial_candidate = self._build_initial_candidate(traces)
        if not initial_candidate:
            return {
                "status": "skipped",
                "reason": "no optimization components enabled in config",
            }

        agent_name = self.config.agent_filter or "default"
        adapter = OpenJarvisGEPAAdapter(
            trace_store,
            agent_name,
            self.config,
            eval_fn=active_eval_fn,
        )
        adapter.load_traces()

        active_reflection_lm = (
            reflection_lm
            if reflection_lm is not None
            else (self.reflection_lm or self.config.reflection_lm or None)
        )

        try:
            best_candidate = self._run_gepa(
                adapter,
                traces,
                initial_candidate=initial_candidate,
                reflection_lm=active_reflection_lm,
            )
        except Exception as exc:
            logger.warning("GEPA optimization failed: %s", exc)
            return {"status": "error", "reason": str(exc)}

        config_updates = self._to_config_updates(best_candidate)

        if self.config.config_dir:
            self._write_configs(agent_name, config_updates)

        return {
            "status": "completed",
            "traces_used": len(traces),
            "config_updates": config_updates,
        }

    def _run_gepa(
        self,
        adapter: OpenJarvisGEPAAdapter,
        traces: List[Any],
        *,
        initial_candidate: Optional[Dict[str, str]] = None,
        reflection_lm: Any = None,
    ) -> Dict[str, Any]:
        """Run GEPA's ``gepa.optimize`` evolutionary optimization loop."""
        seed_candidate = (
            initial_candidate
            if initial_candidate is not None
            else self._build_initial_candidate(traces)
        )
        if not seed_candidate:
            raise ValueError(
                "No optimization components enabled in GEPAOptimizerConfig"
            )

        # Extract deterministic deduplicated non-empty queries
        queries = list(
            dict.fromkeys(
                t.query
                for t in traces
                if isinstance(getattr(t, "query", None), str) and t.query.strip()
            )
        )
        if not queries:
            raise ValueError("No non-empty trace queries available for GEPA")

        if len(queries) >= 2:
            split = max(1, min(len(queries) - 1, int(len(queries) * 0.8)))
            trainset = queries[:split]
            valset: Optional[List[str]] = queries[split:]
        else:
            trainset = queries
            valset = None

        active_reflection_lm = (
            reflection_lm
            if reflection_lm is not None
            else (self.reflection_lm or self.config.reflection_lm or None)
        )
        adapter_has_propose = getattr(adapter, "propose_new_texts", None) is not None
        if active_reflection_lm is None and not adapter_has_propose:
            raise ValueError(
                "GEPA optimization requires reflection_lm "
                "(set GEPAOptimizerConfig.reflection_lm or pass reflection_lm=...)"
            )

        minibatch_size = max(1, min(self.config.assessment_batch_size, len(trainset)))

        result = gepa.optimize(
            seed_candidate=seed_candidate,
            trainset=trainset,
            valset=valset,
            adapter=adapter,
            reflection_lm=active_reflection_lm,
            max_metric_calls=self.config.max_metric_calls,
            reflection_minibatch_size=minibatch_size,
        )

        return result.best_candidate if hasattr(result, "best_candidate") else result

    def _build_initial_candidate(self, traces: List[Any]) -> Dict[str, str]:
        """Build GEPA string seed candidate from enabled config components."""
        tool_freq: Dict[str, int] = {}
        turn_counts: List[int] = []

        for t in traces:
            n_tools = 0
            for step in getattr(t, "steps", []) or []:
                step_type = str(step.step_type)
                if "tool_call" in step_type:
                    n_tools += 1
                    tool_name = step.input.get("tool", "") if step.input else ""
                    if tool_name:
                        tool_freq[tool_name] = tool_freq.get(tool_name, 0) + 1
            turn_counts.append(n_tools)

        ranked_tools = sorted(tool_freq, key=tool_freq.get, reverse=True)  # type: ignore[arg-type]

        avg_turns = sum(turn_counts) / len(turn_counts) if turn_counts else 10
        max_turns = max(int(avg_turns * 1.5), 5)

        candidate: Dict[str, str] = {}
        if self.config.optimize_system_prompt:
            candidate["system_prompt"] = ""
        if self.config.optimize_tools:
            candidate["tools"] = json.dumps(ranked_tools[:10])
        if self.config.optimize_max_turns:
            candidate["max_turns"] = str(max_turns)
        if self.config.optimize_temperature:
            candidate["temperature"] = "0.3"
        return candidate

    def _to_config_updates(self, candidate: Mapping[str, Any]) -> Dict[str, Any]:
        """Convert GEPA candidate to typed TOML-compatible config dict."""
        parsed = _parse_candidate(candidate)
        updates: Dict[str, Any] = {}
        if self.config.optimize_system_prompt and "system_prompt" in parsed:
            updates["system_prompt"] = parsed["system_prompt"]
        if self.config.optimize_tools and "tools" in parsed:
            updates["tools"] = parsed["tools"]
        if self.config.optimize_max_turns and "max_turns" in parsed:
            updates["max_turns"] = parsed["max_turns"]
        if self.config.optimize_temperature and "temperature" in parsed:
            updates["temperature"] = parsed["temperature"]
        return updates

    def _write_configs(self, agent_name: str, config_updates: Dict[str, Any]) -> None:
        """Write updated configs via AgentConfigEvolver."""
        import pathlib

        from openjarvis.learning.agents.agent_evolver import AgentConfigEvolver

        evolver = AgentConfigEvolver.__new__(AgentConfigEvolver)
        evolver._config_dir = pathlib.Path(self.config.config_dir)
        evolver._history_dir = evolver._config_dir / ".history"
        evolver._config_dir.mkdir(parents=True, exist_ok=True)
        evolver._history_dir.mkdir(parents=True, exist_ok=True)

        evolver.write_config(
            agent_name,
            tools=config_updates.get("tools", []),
            max_turns=config_updates.get("max_turns", 10),
            temperature=config_updates.get("temperature", 0.3),
            system_prompt=config_updates.get("system_prompt", ""),
        )


@LearningRegistry.register("gepa")
class _GEPALearningPolicy(AgentLearningPolicy):
    """Wrapper to register GEPAAgentOptimizer in the LearningRegistry."""

    def __init__(self, **kwargs: object) -> None:
        pass

    def update(self, trace_store: Any, **kwargs: object) -> Dict[str, Any]:
        config = GEPAOptimizerConfig()
        eval_fn = kwargs.get("eval_fn")
        reflection_lm = kwargs.get("reflection_lm")
        optimizer = GEPAAgentOptimizer(
            config,
            eval_fn=eval_fn if callable(eval_fn) else None,
            reflection_lm=reflection_lm,
        )
        return optimizer.optimize(trace_store)


__all__ = ["GEPAAgentOptimizer", "OpenJarvisGEPAAdapter"]
