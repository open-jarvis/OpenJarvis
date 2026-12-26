"""Tests for the general-purpose GRPO trainer."""

from __future__ import annotations

import math
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from openjarvis.learning.intelligence.grpo_trainer import HAS_TORCH


class TestGRPOConfig:
    def test_default_config(self) -> None:
        from openjarvis.core.config import GRPOConfig

        cfg = GRPOConfig()
        assert cfg.model_name == "Qwen/Qwen3-1.7B"
        assert cfg.num_samples_per_prompt == 8
        assert cfg.num_iterations == 2
        assert cfg.kl_coef == 0.0001
        assert cfg.clip_ratio == 0.2
        assert cfg.min_prompts == 10


class TestDefaultRewardFn:
    def test_score_returns_float(self) -> None:
        from openjarvis.learning.intelligence.grpo_trainer import DefaultRewardFn

        reward = DefaultRewardFn()
        score = reward.score("prompt", "response", None)
        assert isinstance(score, float)
        assert 0.0 <= score <= 1.0

    def test_score_with_ground_truth(self) -> None:
        from openjarvis.learning.intelligence.grpo_trainer import DefaultRewardFn

        reward = DefaultRewardFn()
        # When response matches ground truth, score should be higher
        score_match = reward.score("what is 2+2?", "4", "4")
        score_no_match = reward.score("what is 2+2?", "5", "4")
        assert score_match == 1.0
        assert score_no_match == 0.0
        assert score_match > score_no_match

    def test_score_ranks_partial_above_wrong_and_penalizes_repetition(self) -> None:
        from openjarvis.learning.intelligence.grpo_trainer import DefaultRewardFn

        reward = DefaultRewardFn()
        exact = reward.score("Capital?", "Paris France", "Paris France")
        partial = reward.score("Capital?", "Paris", "Paris France")
        wrong = reward.score("Capital?", "Tokyo Japan", "Paris France")
        empty = reward.score("Capital?", "   ", "Paris France")
        assert exact > partial > wrong == empty == 0.0

        # Without ground truth, degenerate repetition scores lower than normal text
        normal = reward.score(
            "Explain sorting algorithms",
            "Sorting algorithms arrange elements in order using comparisons.",
            None,
        )
        degenerate = reward.score(
            "Explain sorting algorithms",
            "spam " * 40,
            None,
        )
        assert normal > degenerate


class TestGroupAdvantages:
    def test_single_sample_and_uniform_rewards_never_nan(self) -> None:
        from openjarvis.learning.intelligence.grpo_trainer import (
            compute_group_advantages,
        )

        single = compute_group_advantages([0.8])
        assert single == [0.0]

        uniform = compute_group_advantages([0.5, 0.5, 0.5, 0.5])
        assert uniform == [0.0, 0.0, 0.0, 0.0]
        assert all(math.isfinite(a) for a in uniform)

    def test_varied_rewards_zero_mean_unit_std(self) -> None:
        from openjarvis.learning.intelligence.grpo_trainer import (
            compute_group_advantages,
        )

        adv = compute_group_advantages([0.0, 0.25, 0.75, 1.0])
        assert abs(sum(adv) / len(adv)) < 1e-8
        var = sum(a * a for a in adv) / len(adv)
        assert abs(math.sqrt(var) - 1.0) < 1e-8
        assert adv[-1] > adv[0]


class TestGRPOTrainer:
    def test_init(self) -> None:
        from openjarvis.core.config import GRPOConfig
        from openjarvis.learning.intelligence.grpo_trainer import GRPOTrainer

        cfg = GRPOConfig()
        trainer = GRPOTrainer(cfg)
        assert trainer.config is cfg

    def test_train_on_prompts_empty(self) -> None:
        from openjarvis.core.config import GRPOConfig
        from openjarvis.learning.intelligence.grpo_trainer import GRPOTrainer

        trainer = GRPOTrainer(GRPOConfig())
        result = trainer.train_on_prompts([])
        assert result["status"] == "skipped"

    def test_train_on_prompts_too_few(self) -> None:
        from openjarvis.core.config import GRPOConfig
        from openjarvis.learning.intelligence.grpo_trainer import GRPOTrainer

        trainer = GRPOTrainer(GRPOConfig(min_prompts=5))
        result = trainer.train_on_prompts(["hello"])
        assert result["status"] == "skipped"
        assert "min_prompts" in result.get("reason", "")

    def test_custom_reward_fn(self) -> None:
        from openjarvis.core.config import GRPOConfig
        from openjarvis.learning.intelligence.grpo_trainer import GRPOTrainer

        class MyReward:
            def score(
                self, prompt: str, response: str, ground_truth: str | None
            ) -> float:
                return 0.42

        trainer = GRPOTrainer(GRPOConfig(), reward_fn=MyReward())
        assert trainer.reward_fn.score("a", "b", None) == 0.42

    def test_train_delegates_to_miner(self) -> None:
        from openjarvis.core.config import GRPOConfig
        from openjarvis.learning.intelligence.grpo_trainer import GRPOTrainer

        trainer = GRPOTrainer(GRPOConfig(min_prompts=1))
        mock_store = MagicMock()

        with patch.object(trainer, "_mine_prompts", return_value=[]) as mock_mine:
            result = trainer.train(mock_store)
            mock_mine.assert_called_once_with(mock_store)
            assert result["status"] == "skipped"

    def test_train_forwards_mined_ground_truths(self) -> None:
        """Mined SFT outputs must be forwarded as ground_truths, not discarded."""
        from openjarvis.core.config import GRPOConfig
        from openjarvis.core.types import Trace
        from openjarvis.learning.intelligence.grpo_trainer import GRPOTrainer

        traces = [
            Trace(
                query="What is 2+2?",
                result="4",
                outcome="success",
                feedback=0.95,
            ),
            Trace(
                query="Capital of France?",
                result="Paris",
                outcome="success",
                feedback=0.9,
            ),
        ]
        store = SimpleNamespace(list_traces=lambda **kw: traces)
        trainer = GRPOTrainer(GRPOConfig(min_prompts=1))

        captured = {}

        def fake_train_on_prompts(prompts, ground_truths=None):
            captured["prompts"] = prompts
            captured["ground_truths"] = ground_truths
            return {"status": "completed"}

        with patch.object(
            trainer, "train_on_prompts", side_effect=fake_train_on_prompts
        ):
            res = trainer.train(store)

        assert res["status"] == "completed"
        assert captured["prompts"] == ["What is 2+2?", "Capital of France?"]
        assert captured["ground_truths"] == ["4", "Paris"]


@pytest.mark.skipif(not HAS_TORCH, reason="torch not installed")
class TestGRPOMathWithTorch:
    def test_response_log_probs_exclude_prompt_tokens(self) -> None:
        import torch

        from openjarvis.learning.intelligence.grpo_trainer import (
            _response_token_log_probs,
        )

        # Sequence: 3 prompt tokens [1, 2, 3] + 2 response tokens [4, 5]
        full_ids = torch.tensor([[1, 2, 3, 4, 5]])
        logits = torch.randn(1, 5, 8, requires_grad=True)

        resp_lps = _response_token_log_probs(logits, full_ids, prompt_len=3)
        assert resp_lps.shape == (2,)
        resp_lps.sum().backward()

        # Only logits at positions 2 (predicting 3->4) and 3 (predicting 4->5)
        # get gradients; prompt positions 0, 1 and trailing position 4 stay 0.
        assert torch.all(logits.grad[0, :2, :] == 0)
        assert torch.all(logits.grad[0, 4, :] == 0)
        assert logits.grad[0, 2:4, :].abs().sum().item() > 0

    def test_clipping_and_schulman_k3_kl_gradients(self) -> None:
        import torch

        from openjarvis.learning.intelligence.grpo_trainer import (
            compute_grpo_sample_loss,
        )

        # 1. Clipping stops gradient when ratio > 1 + clip_ratio for positive advantage
        old_lp = torch.tensor([-2.0, -2.0])
        ref_lp = old_lp.clone()
        # exp(-1.0 - (-2.0)) = e ~= 2.718 > 1.2 -> strictly clipped
        policy_lp = torch.tensor([-1.0, -1.0], requires_grad=True)
        loss = compute_grpo_sample_loss(
            policy_lp, old_lp, ref_lp, advantage=1.0, clip_ratio=0.2, kl_coef=0.0
        )
        loss.backward()
        assert torch.allclose(policy_lp.grad, torch.zeros_like(policy_lp))
        assert loss.item() == pytest.approx(-1.2, abs=1e-6)

        # 2. Schulman k3 KL is non-negative and has exact zero gradient at policy == ref
        policy_eq = torch.tensor([-1.5, -0.7], requires_grad=True)
        ref_eq = policy_eq.detach().clone()
        kl_loss = compute_grpo_sample_loss(
            policy_eq,
            policy_eq.detach(),
            ref_eq,
            advantage=0.0,
            clip_ratio=0.2,
            kl_coef=1.0,
        )
        assert kl_loss.item() == pytest.approx(0.0, abs=1e-7)
        kl_loss.backward()
        assert torch.allclose(policy_eq.grad, torch.zeros_like(policy_eq), atol=1e-7)

        # 3. KL stays strictly positive regardless of sign of (policy_lp - ref_lp)
        for delta in (-1.0, -0.3, 0.3, 1.0):
            p = torch.tensor([-1.5 + delta, -0.7 + delta])
            r = torch.tensor([-1.5, -0.7])
            val = compute_grpo_sample_loss(
                p, p, r, advantage=0.0, clip_ratio=0.2, kl_coef=1.0
            )
            assert val.item() > 0.0

    def test_grpo_step_runs_multiple_clipped_iterations_on_cpu(self) -> None:
        import torch
        import torch.nn as nn

        from openjarvis.core.config import GRPOConfig
        from openjarvis.learning.intelligence.grpo_trainer import GRPOTrainer

        torch.manual_seed(0)

        class _TinyCausalLM(nn.Module):
            def __init__(self, vocab_size: int = 16, dim: int = 8) -> None:
                super().__init__()
                self.emb = nn.Embedding(vocab_size, dim)
                self.head = nn.Linear(dim, vocab_size)
                self.device = torch.device("cpu")
                self.gen_calls = 0

            def forward(self, input_ids: torch.Tensor):
                return SimpleNamespace(logits=self.head(self.emb(input_ids)))

            def generate(self, input_ids: torch.Tensor, **kwargs):
                self.gen_calls += 1
                # Alternate between two different response token sequences
                resp = torch.tensor([[6, 7]] if self.gen_calls % 2 == 1 else [[8, 9]])
                return torch.cat([input_ids, resp], dim=1)

        class _TinyTokenizer:
            pad_token_id = 0

            def __call__(self, text, return_tensors="pt", **kwargs):
                class _Batch(dict):
                    def to(self, device):
                        return self

                return _Batch(input_ids=torch.tensor([[1, 2, 3]]))

            def decode(self, ids, skip_special_tokens=True):
                return "good" if int(ids[0]) == 6 else "bad"

        class _BinaryReward:
            def score(self, prompt, response, gt):
                return 1.0 if response == "good" else 0.0

        policy = _TinyCausalLM()
        ref = _TinyCausalLM()
        ref.load_state_dict(policy.state_dict())
        ref.requires_grad_(False)
        before = policy.head.weight.detach().clone()

        cfg = GRPOConfig(
            num_samples_per_prompt=2,
            num_iterations=3,
            learning_rate=1e-2,
            clip_ratio=0.2,
            kl_coef=0.01,
        )
        trainer = GRPOTrainer(cfg, reward_fn=_BinaryReward())
        optimizer = torch.optim.AdamW(policy.parameters(), lr=cfg.learning_rate)

        loss_val = trainer._grpo_step(
            policy, ref, _TinyTokenizer(), optimizer, ["hi"], ["good"]
        )

        assert math.isfinite(loss_val)
        assert not torch.allclose(before, policy.head.weight.detach())

        # Single-sample groups must also remain finite (zero advantage, no NaN)
        single_cfg = GRPOConfig(
            num_samples_per_prompt=1,
            num_iterations=1,
            learning_rate=1e-2,
            kl_coef=0.01,
        )
        single_trainer = GRPOTrainer(single_cfg, reward_fn=_BinaryReward())
        single_loss = single_trainer._grpo_step(
            policy, ref, _TinyTokenizer(), optimizer, ["hi"], ["good"]
        )
        assert math.isfinite(single_loss)
