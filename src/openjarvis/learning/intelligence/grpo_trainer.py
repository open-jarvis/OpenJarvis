"""General-purpose GRPO trainer -- Group Relative Policy Optimization.

Fine-tunes any local model by sampling N responses per prompt,
computing group-relative advantages, and applying a per-token clipped
policy gradient against frozen rollout log-probabilities with an unbiased
non-negative Schulman k3 KL penalty vs a frozen reference model.
"""

from __future__ import annotations

import logging
import math
import re
from collections import Counter
from typing import Any, Dict, List, Protocol, Sequence, runtime_checkable

from openjarvis.core.config import GRPOConfig
from openjarvis.core.registry import LearningRegistry
from openjarvis.learning._stubs import IntelligenceLearningPolicy

logger = logging.getLogger(__name__)

# Optional imports
try:
    import torch

    HAS_TORCH = True
except ImportError:
    HAS_TORCH = False
    torch = None  # type: ignore[assignment]

try:
    from transformers import AutoModelForCausalLM, AutoTokenizer

    HAS_TRANSFORMERS = True
except ImportError:
    HAS_TRANSFORMERS = False

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


def _response_token_f1(expected: str, predicted: str) -> float:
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


def compute_group_advantages(rewards: Sequence[float]) -> List[float]:
    """Compute zero-mean, unit-std group-relative advantages safely.

    Uses population standard deviation and returns all zeros when fewer than
    two rewards are provided or reward variance is effectively zero, avoiding
    ``NaN`` gradients for single-sample or uniform-reward groups.
    """
    n = len(rewards)
    if n <= 1:
        return [0.0] * n
    mean_r = sum(rewards) / n
    var_r = sum((r - mean_r) ** 2 for r in rewards) / n
    std_r = math.sqrt(var_r)
    if std_r < 1e-8:
        return [0.0] * n
    return [(r - mean_r) / std_r for r in rewards]


def _response_token_log_probs(logits: Any, full_ids: Any, prompt_len: int) -> Any:
    """Gather per-token log-probabilities strictly over generated response tokens.

    Excludes all prompt tokens so neither policy gradients nor KL penalties
    are applied to the user prompt.
    """
    seq_len = int(full_ids.shape[1])
    if seq_len <= prompt_len or prompt_len < 1:
        return logits.new_empty((0,))

    # Logit at position t predicts token t + 1; response starts at prompt_len.
    response_logits = logits[:, prompt_len - 1 : -1, :]
    response_targets = full_ids[:, prompt_len:]
    log_probs = torch.nn.functional.log_softmax(response_logits, dim=-1)
    return (
        torch.gather(log_probs, 2, response_targets.unsqueeze(-1))
        .squeeze(-1)
        .squeeze(0)
    )


def compute_grpo_sample_loss(
    policy_token_lps: Any,
    old_token_lps: Any,
    ref_token_lps: Any,
    advantage: float,
    *,
    clip_ratio: float,
    kl_coef: float,
) -> Any:
    """Compute per-token clipped GRPO surrogate + Schulman k3 KL loss.

    - Importance ratio is ``exp(policy_lp - old_lp)`` against the rollout policy.
    - Surrogate loss clips ratios outside ``[1 - clip_ratio, 1 + clip_ratio]``.
    - KL penalty uses the unbiased non-negative Schulman k3 estimator
      ``exp(ref_lp - policy_lp) - (ref_lp - policy_lp) - 1``, which is ``>= 0``
      and has zero gradient when ``policy_lp == ref_lp``.
    """
    log_ratio = torch.clamp(
        policy_token_lps - old_token_lps.detach(),
        min=-20.0,
        max=20.0,
    )
    ratio = torch.exp(log_ratio)
    clipped = torch.clamp(ratio, 1.0 - clip_ratio, 1.0 + clip_ratio)
    policy_loss = -torch.min(ratio * advantage, clipped * advantage)

    log_ref_ratio = torch.clamp(
        ref_token_lps.detach() - policy_token_lps,
        min=-20.0,
        max=20.0,
    )
    per_token_kl = torch.exp(log_ref_ratio) - log_ref_ratio - 1.0

    return (policy_loss + kl_coef * per_token_kl).mean()


@runtime_checkable
class RewardFn(Protocol):
    """Protocol for reward functions used by GRPOTrainer."""

    def score(self, prompt: str, response: str, ground_truth: str | None) -> float: ...


class DefaultRewardFn:
    """Default reward function scoring reference alignment and response quality."""

    def score(self, prompt: str, response: str, ground_truth: str | None) -> float:
        """Score a response in ``[0.0, 1.0]`` (higher is better).

        When *ground_truth* is available, scores normalized exact match and
        token-level F1 overlap against *ground_truth* (with a mild length
        penalty for overly verbose responses). Without *ground_truth*, falls
        back to non-degeneracy (repetition resistance), length sanity, and
        prompt-term relevance.
        """
        resp_clean = response.strip()
        if not resp_clean:
            return 0.0

        if ground_truth is not None and ground_truth.strip():
            gt_clean = ground_truth.strip()
            f1 = _response_token_f1(gt_clean, resp_clean)
            # Mild credit when the exact normalized answer appears inside a
            # concise explanation (bounded so long rambling cannot game it).
            gt_tokens = _TOKEN_RE.findall(gt_clean.lower())
            resp_tokens = _TOKEN_RE.findall(resp_clean.lower())
            containment = 0.0
            if (
                gt_tokens
                and resp_tokens
                and len(resp_tokens) <= max(20, len(gt_tokens) * 6)
            ):
                gt_len = len(gt_tokens)
                for idx in range(len(resp_tokens) - gt_len + 1):
                    if resp_tokens[idx : idx + gt_len] == gt_tokens:
                        containment = 0.7
                        break
            score = max(f1, containment)
            if len(resp_clean) > 5000:
                score -= 0.1
            return max(0.0, min(1.0, score))

        # Reference-free fallback: non-empty, low repetition, prompt relevance
        resp_tokens = _TOKEN_RE.findall(resp_clean.lower())
        if not resp_tokens:
            return 0.1

        unique_ratio = len(set(resp_tokens)) / len(resp_tokens)
        prompt_tokens = set(_TOKEN_RE.findall(prompt.lower()))
        relevance = (
            len(set(resp_tokens) & prompt_tokens) / len(prompt_tokens)
            if prompt_tokens
            else 0.0
        )

        score = 0.3 + 0.4 * unique_ratio + 0.2 * relevance
        if len(resp_clean) < 10:
            score -= 0.15
        elif len(resp_clean) > 5000:
            score -= 0.15
        return max(0.0, min(1.0, score))


class GRPOTrainer:
    """General-purpose GRPO trainer.

    Parameters
    ----------
    config:
        GRPOConfig controlling model, sampling, and optimization params.
    reward_fn:
        Pluggable reward function. Defaults to ``DefaultRewardFn``.
    """

    def __init__(
        self,
        config: GRPOConfig,
        reward_fn: RewardFn | None = None,
    ) -> None:
        self.config = config
        self.reward_fn: RewardFn = reward_fn or DefaultRewardFn()
        self._mined_ground_truths: Dict[str, str | None] = {}

    def train(self, trace_store: Any) -> Dict[str, Any]:
        """End-to-end: mine prompts and reference answers from traces, then train.

        Parameters
        ----------
        trace_store:
            Object with ``list_traces()`` returning trace objects.
        """
        self._mined_ground_truths = {}
        prompts = self._mine_prompts(trace_store)
        ground_truths: List[str | None] | None = None
        if prompts and self._mined_ground_truths:
            ground_truths = [self._mined_ground_truths.get(p) for p in prompts]
        self._mined_ground_truths = {}
        return self.train_on_prompts(prompts, ground_truths=ground_truths)

    def train_on_prompts(
        self,
        prompts: List[str],
        ground_truths: List[str | None] | None = None,
    ) -> Dict[str, Any]:
        """Run GRPO training on a set of prompts.

        Parameters
        ----------
        prompts:
            List of prompt strings to train on.
        ground_truths:
            Optional parallel list of ground-truth answers for reward scoring.
        """
        if not prompts:
            return {"status": "skipped", "reason": "no training data"}

        if len(prompts) < self.config.min_prompts:
            return {
                "status": "skipped",
                "reason": (
                    f"only {len(prompts)} prompts, "
                    f"min_prompts={self.config.min_prompts}"
                ),
            }

        if not HAS_TORCH:
            return {"status": "error", "reason": "torch not available"}

        if not HAS_TRANSFORMERS:
            return {"status": "error", "reason": "transformers not available"}

        try:
            return self._run_grpo(prompts, ground_truths)
        except Exception as exc:
            logger.warning("GRPO training failed: %s", exc)
            return {"status": "error", "reason": str(exc)}

    def _mine_prompts(self, trace_store: Any) -> List[str]:
        """Extract unique prompts (and stash paired targets) from the trace store."""
        from openjarvis.learning.training.data import TrainingDataMiner

        miner = TrainingDataMiner(trace_store, min_quality=0.5)
        agent_filter = self.config.agent_filter or None
        pairs = miner.extract_sft_pairs(agent=agent_filter)
        # Deduplicate prompts while preserving paired reference outputs
        seen: set[str] = set()
        prompts: List[str] = []
        ground_truths: Dict[str, str | None] = {}
        for pair in pairs:
            q = pair.get("input", "")
            if q and q not in seen:
                seen.add(q)
                prompts.append(q)
                out = pair.get("output")
                ground_truths[q] = out if isinstance(out, str) and out.strip() else None
        self._mined_ground_truths = ground_truths
        return prompts

    def _run_grpo(
        self,
        prompts: List[str],
        ground_truths: List[str | None] | None,
    ) -> Dict[str, Any]:
        """Execute the GRPO training loop.

        1. Load policy model and frozen reference model
        2. For each epoch:
           a. Sample N responses per prompt under ``pi_old`` (no grad)
           b. Score responses with ``reward_fn`` and normalize group advantages
           c. Run ``num_iterations`` clipped policy-gradient + Schulman k3 KL steps
        """
        if ground_truths is None:
            ground_truths = [None] * len(prompts)

        # Load models
        tokenizer = AutoTokenizer.from_pretrained(self.config.model_name)
        if tokenizer.pad_token is None:
            tokenizer.pad_token = tokenizer.eos_token

        policy_model = AutoModelForCausalLM.from_pretrained(
            self.config.model_name,
            torch_dtype=torch.bfloat16,
            device_map="auto",
        )

        if self.config.gradient_checkpointing and hasattr(
            policy_model, "gradient_checkpointing_enable"
        ):
            policy_model.gradient_checkpointing_enable(
                gradient_checkpointing_kwargs={"use_reentrant": False}
            )

        # Frozen reference model
        ref_kwargs: Dict[str, Any] = {
            "torch_dtype": torch.bfloat16,
            "device_map": "auto",
        }
        if self.config.use_8bit_ref:
            try:
                from transformers import BitsAndBytesConfig

                ref_kwargs["quantization_config"] = BitsAndBytesConfig(
                    load_in_8bit=True
                )
            except ImportError:
                pass
        ref_model = AutoModelForCausalLM.from_pretrained(
            self.config.model_name, **ref_kwargs
        )
        ref_model.requires_grad_(False)

        optimizer = torch.optim.AdamW(
            policy_model.parameters(),
            lr=self.config.learning_rate,
        )

        total_steps = 0
        cumulative_loss = 0.0

        policy_model.train()

        for epoch in range(self.config.num_epochs):
            epoch_loss = 0.0
            epoch_steps = 0

            for i in range(0, len(prompts), self.config.batch_size):
                batch_prompts = prompts[i : i + self.config.batch_size]
                batch_gts = ground_truths[i : i + self.config.batch_size]

                loss = self._grpo_step(
                    policy_model,
                    ref_model,
                    tokenizer,
                    optimizer,
                    batch_prompts,
                    batch_gts,
                )
                epoch_loss += loss
                epoch_steps += 1
                total_steps += 1

            avg_epoch_loss = epoch_loss / epoch_steps if epoch_steps else 0.0
            logger.info(
                "GRPO epoch %d/%d  loss=%.4f",
                epoch + 1,
                self.config.num_epochs,
                avg_epoch_loss,
            )
            cumulative_loss += epoch_loss

        avg_loss = cumulative_loss / total_steps if total_steps else 0.0
        return {
            "status": "completed",
            "epochs": self.config.num_epochs,
            "total_steps": total_steps,
            "avg_loss": avg_loss,
            "prompts": len(prompts),
        }

    def _grpo_step(
        self,
        policy_model: Any,
        ref_model: Any,
        tokenizer: Any,
        optimizer: Any,
        prompts: List[str],
        ground_truths: List[str | None],
    ) -> float:
        """Execute one GRPO rollout + clipped policy-update step on a batch."""
        # Phase 1: Collect rollouts and freeze rollout (pi_old) & reference
        # per-token log-probabilities strictly over generated response tokens.
        rollouts: List[Dict[str, Any]] = []

        for prompt, gt in zip(prompts, ground_truths):
            inputs = tokenizer(
                prompt,
                return_tensors="pt",
                truncation=True,
                max_length=self.config.max_seq_length,
            ).to(policy_model.device)
            prompt_len = int(inputs["input_ids"].shape[1])

            group_rewards: List[float] = []
            group_entries: List[Dict[str, Any]] = []

            for _ in range(self.config.num_samples_per_prompt):
                with torch.no_grad():
                    gen_ids = policy_model.generate(
                        **inputs,
                        max_new_tokens=self.config.max_response_length,
                        temperature=self.config.temperature,
                        do_sample=True,
                        pad_token_id=tokenizer.pad_token_id,
                    )

                full_ids = gen_ids[0].unsqueeze(0)
                response_ids = full_ids[0, prompt_len:]
                response = tokenizer.decode(response_ids, skip_special_tokens=True)
                reward = float(self.reward_fn.score(prompt, response, gt))
                group_rewards.append(reward)

                if response_ids.numel() == 0:
                    group_entries.append({"empty": True})
                    continue

                with torch.no_grad():
                    old_logits = policy_model(full_ids).logits
                    old_token_lps = _response_token_log_probs(
                        old_logits, full_ids, prompt_len
                    ).detach()

                    ref_full_ids = full_ids.to(ref_model.device)
                    ref_logits = ref_model(ref_full_ids).logits
                    ref_token_lps = (
                        _response_token_log_probs(ref_logits, ref_full_ids, prompt_len)
                        .to(policy_model.device)
                        .detach()
                    )

                group_entries.append(
                    {
                        "empty": False,
                        "full_ids": full_ids,
                        "prompt_len": prompt_len,
                        "old_token_lps": old_token_lps,
                        "ref_token_lps": ref_token_lps,
                    }
                )

            advantages = compute_group_advantages(group_rewards)
            for entry, adv in zip(group_entries, advantages):
                if not entry["empty"]:
                    entry["advantage"] = adv
                    rollouts.append(entry)

        if not rollouts:
            return 0.0

        # Phase 2: Perform num_iterations clipped policy updates against frozen
        # rollout log-probabilities (pi_old).
        num_iterations = max(1, int(getattr(self.config, "num_iterations", 1)))
        num_samples = len(rollouts)
        last_avg_loss = 0.0

        for _ in range(num_iterations):
            optimizer.zero_grad()
            iter_loss = 0.0

            for sample in rollouts:
                policy_logits = policy_model(sample["full_ids"]).logits
                policy_token_lps = _response_token_log_probs(
                    policy_logits,
                    sample["full_ids"],
                    sample["prompt_len"],
                )
                sample_loss = compute_grpo_sample_loss(
                    policy_token_lps,
                    sample["old_token_lps"],
                    sample["ref_token_lps"],
                    sample["advantage"],
                    clip_ratio=self.config.clip_ratio,
                    kl_coef=self.config.kl_coef,
                )
                scaled_loss = sample_loss / num_samples
                scaled_loss.backward()
                iter_loss += float(scaled_loss.detach().item())

            torch.nn.utils.clip_grad_norm_(
                policy_model.parameters(), self.config.max_grad_norm
            )
            optimizer.step()
            last_avg_loss = iter_loss

        return last_avg_loss


@LearningRegistry.register("grpo")
class _GRPOLearningPolicy(IntelligenceLearningPolicy):
    """Wrapper to register GRPOTrainer in the LearningRegistry."""

    def __init__(self, **kwargs: object) -> None:
        pass

    def update(self, trace_store: Any, **kwargs: object) -> Dict[str, Any]:
        from openjarvis.core.config import GRPOConfig

        config = GRPOConfig()
        trainer = GRPOTrainer(config)
        return trainer.train(trace_store)


__all__ = [
    "DefaultRewardFn",
    "GRPOTrainer",
    "RewardFn",
    "compute_group_advantages",
    "compute_grpo_sample_loss",
]
