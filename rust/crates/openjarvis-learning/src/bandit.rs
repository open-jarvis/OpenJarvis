//! BanditRouterPolicy — Thompson Sampling / UCB1 for model selection.

use crate::traits::RouterPolicy;
use openjarvis_core::RoutingContext;
use parking_lot::Mutex;
use rand::prelude::*;
use std::collections::HashMap;

#[derive(Debug, Clone)]
struct ArmStats {
    successes: f64,
    failures: f64,
    total_reward: f64,
    count: usize,
}

impl Default for ArmStats {
    fn default() -> Self {
        Self {
            successes: 1.0,
            failures: 1.0,
            total_reward: 0.0,
            count: 0,
        }
    }
}

pub struct BanditRouterPolicy {
    models: Vec<String>,
    stats: Mutex<HashMap<String, ArmStats>>,
    strategy: BanditStrategy,
}

#[derive(Debug, Clone, Copy)]
pub enum BanditStrategy {
    ThompsonSampling,
    UCB1,
}

impl BanditRouterPolicy {
    pub fn new(models: Vec<String>, strategy: BanditStrategy) -> Self {
        Self {
            models,
            stats: Mutex::new(HashMap::new()),
            strategy,
        }
    }

    pub fn update(&self, model: &str, reward: f64) {
        let mut stats = self.stats.lock();
        let arm = stats.entry(model.to_string()).or_default();
        arm.count += 1;
        arm.total_reward += reward;
        if reward > 0.5 {
            arm.successes += 1.0;
        } else {
            arm.failures += 1.0;
        }
    }

    fn thompson_sample(&self) -> String {
        let stats = self.stats.lock();
        let mut rng = rand::rng();
        let mut best_model = self.models[0].clone();
        let mut best_sample = f64::NEG_INFINITY;

        for model in &self.models {
            let arm = stats.get(model).cloned().unwrap_or_default();
            let sample = beta_sample(&mut rng, arm.successes, arm.failures);
            if sample > best_sample {
                best_sample = sample;
                best_model = model.clone();
            }
        }
        best_model
    }

    fn ucb1_select(&self) -> String {
        let stats = self.stats.lock();
        let total_count: usize = stats.values().map(|a| a.count).sum();
        if total_count == 0 {
            return self.models[0].clone();
        }

        let mut best_model = self.models[0].clone();
        let mut best_score = f64::NEG_INFINITY;

        for model in &self.models {
            let arm = stats.get(model).cloned().unwrap_or_default();
            if arm.count == 0 {
                return model.clone();
            }
            let avg_reward = arm.total_reward / arm.count as f64;
            let exploration = (2.0 * (total_count as f64).ln() / arm.count as f64).sqrt();
            let score = avg_reward + exploration;
            if score > best_score {
                best_score = score;
                best_model = model.clone();
            }
        }
        best_model
    }
}

impl RouterPolicy for BanditRouterPolicy {
    fn select_model(&self, _context: &RoutingContext) -> String {
        if self.models.is_empty() {
            return String::new();
        }
        match self.strategy {
            BanditStrategy::ThompsonSampling => self.thompson_sample(),
            BanditStrategy::UCB1 => self.ucb1_select(),
        }
    }
}

fn standard_normal<R: Rng + ?Sized>(rng: &mut R) -> f64 {
    // Box-Muller transform; ensure u1 > 0.0 so ln(u1) is finite.
    let u1 = loop {
        let u: f64 = rng.random();
        if u > 0.0 {
            break u;
        }
    };
    let u2: f64 = rng.random();
    (-2.0 * u1.ln()).sqrt() * (std::f64::consts::TAU * u2).cos()
}

fn beta_sample<R: Rng + ?Sized>(rng: &mut R, alpha: f64, beta: f64) -> f64 {
    let x: f64 = gamma_sample(rng, alpha);
    let y: f64 = gamma_sample(rng, beta);
    if x + y == 0.0 {
        return 0.5;
    }
    x / (x + y)
}

fn gamma_sample<R: Rng + ?Sized>(rng: &mut R, shape: f64) -> f64 {
    if !shape.is_finite() || shape <= 0.0 {
        return 0.0;
    }
    if shape < 1.0 {
        let u = loop {
            let u: f64 = rng.random();
            if u > 0.0 {
                break u;
            }
        };
        return gamma_sample(rng, shape + 1.0) * u.powf(1.0 / shape);
    }
    // Marsaglia & Tsang (2000), "A Simple Method for Generating Gamma Variables"
    let d = shape - 1.0 / 3.0;
    let c = 1.0 / (9.0 * d).sqrt();
    loop {
        let x = standard_normal(rng);
        let v = (1.0 + c * x).powi(3);
        if v <= 0.0 {
            continue;
        }
        let x2 = x * x;
        let u: f64 = rng.random();
        if u < 1.0 - 0.0331 * x2 * x2 {
            return d * v;
        }
        if u.ln() < 0.5 * x2 + d * (1.0 - v + v.ln()) {
            return d * v;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rand::rngs::StdRng;

    fn sample_beta_stats(
        alpha: f64,
        beta: f64,
        n: usize,
        seed: u64,
    ) -> (f64, f64, f64, f64, f64, f64) {
        let mut rng = StdRng::seed_from_u64(seed);
        let mut sum = 0.0;
        let mut sum_sq = 0.0;
        let mut min_v = f64::INFINITY;
        let mut max_v = f64::NEG_INFINITY;
        let mut below_05 = 0usize;
        let mut above_95 = 0usize;
        for _ in 0..n {
            let x = beta_sample(&mut rng, alpha, beta);
            assert!(
                (0.0..=1.0).contains(&x),
                "Beta({alpha}, {beta}) sample out of [0, 1]: {x}"
            );
            sum += x;
            sum_sq += x * x;
            min_v = min_v.min(x);
            max_v = max_v.max(x);
            if x < 0.05 {
                below_05 += 1;
            }
            if x > 0.95 {
                above_95 += 1;
            }
        }
        let n_f = n as f64;
        let mean = sum / n_f;
        let var = sum_sq / n_f - mean * mean;
        (
            mean,
            var,
            min_v,
            max_v,
            below_05 as f64 / n_f,
            above_95 as f64 / n_f,
        )
    }

    #[test]
    fn test_beta_1_1_moments_and_tails() {
        let (mean, var, min_v, max_v, below_05, above_95) = sample_beta_stats(1.0, 1.0, 50_000, 42);
        let expected_mean = 0.5;
        let expected_var = 1.0 / 12.0;
        assert!(
            (mean - expected_mean).abs() < 0.008,
            "Beta(1,1) mean={mean:.6}, expected={expected_mean:.6}"
        );
        assert!(
            (var - expected_var).abs() < 0.004,
            "Beta(1,1) var={var:.6}, expected={expected_var:.6}, min={min_v:.6}, max={max_v:.6}, p<0.05={below_05:.4}, p>0.95={above_95:.4}"
        );
        assert!(
            (0.04..=0.06).contains(&below_05),
            "Beta(1,1) lower tail P(X<0.05)={below_05:.4}, expected ~0.05 (min={min_v:.6})"
        );
        assert!(
            (0.04..=0.06).contains(&above_95),
            "Beta(1,1) upper tail P(X>0.95)={above_95:.4}, expected ~0.05 (max={max_v:.6})"
        );
        assert!(min_v < 0.01, "Beta(1,1) min={min_v:.6} should reach near 0");
        assert!(max_v > 0.99, "Beta(1,1) max={max_v:.6} should reach near 1");
    }

    #[test]
    fn test_beta_2_5_moments_and_tails() {
        let (mean, var, min_v, max_v, _, _) = sample_beta_stats(2.0, 5.0, 50_000, 101);
        let expected_mean = 2.0 / 7.0;
        let expected_var = (2.0 * 5.0) / (49.0 * 8.0);
        assert!(
            (mean - expected_mean).abs() < 0.008,
            "Beta(2,5) mean={mean:.6}, expected={expected_mean:.6}"
        );
        assert!(
            (var - expected_var).abs() < 0.003,
            "Beta(2,5) var={var:.6}, expected={expected_var:.6}, min={min_v:.6}, max={max_v:.6}"
        );
        assert!(
            min_v < 0.03,
            "Beta(2,5) min={min_v:.6} should reach lower tail"
        );
        assert!(
            max_v > 0.75,
            "Beta(2,5) max={max_v:.6} should reach upper tail"
        );
    }

    #[test]
    fn test_beta_10_2_moments_and_tails() {
        let (mean, var, min_v, max_v, _, _) = sample_beta_stats(10.0, 2.0, 50_000, 202);
        let expected_mean = 10.0 / 12.0;
        let expected_var = (10.0 * 2.0) / (144.0 * 13.0);
        assert!(
            (mean - expected_mean).abs() < 0.006,
            "Beta(10,2) mean={mean:.6}, expected={expected_mean:.6}"
        );
        assert!(
            (var - expected_var).abs() < 0.002,
            "Beta(10,2) var={var:.6}, expected={expected_var:.6}, min={min_v:.6}, max={max_v:.6}"
        );
        assert!(
            min_v < 0.45,
            "Beta(10,2) min={min_v:.6} should reach lower tail"
        );
        assert!(
            max_v > 0.99,
            "Beta(10,2) max={max_v:.6} should reach upper tail"
        );
    }

    #[test]
    fn test_beta_sub_unit_shape_moments_and_tails() {
        let (mean, var, min_v, max_v, below_05, above_95) =
            sample_beta_stats(0.5, 0.5, 50_000, 303);
        let expected_mean = 0.5;
        let expected_var = 0.125;
        assert!(
            (mean - expected_mean).abs() < 0.01,
            "Beta(0.5,0.5) mean={mean:.6}, expected={expected_mean:.6}"
        );
        assert!(
            (var - expected_var).abs() < 0.006,
            "Beta(0.5,0.5) var={var:.6}, expected={expected_var:.6}, min={min_v:.6}, max={max_v:.6}"
        );
        assert!(
            below_05 > 0.12,
            "Beta(0.5,0.5) lower tail P(X<0.05)={below_05:.4}, expected ~0.1436"
        );
        assert!(
            above_95 > 0.12,
            "Beta(0.5,0.5) upper tail P(X>0.95)={above_95:.4}, expected ~0.1436"
        );
    }

    #[test]
    fn test_standard_normal_moments_and_tails() {
        let mut rng = StdRng::seed_from_u64(7);
        let n = 50_000;
        let mut sum = 0.0;
        let mut sum_sq = 0.0;
        let mut min_v = f64::INFINITY;
        let mut max_v = f64::NEG_INFINITY;
        for _ in 0..n {
            let z = standard_normal(&mut rng);
            assert!(
                z.is_finite(),
                "standard_normal produced non-finite value: {z}"
            );
            sum += z;
            sum_sq += z * z;
            min_v = min_v.min(z);
            max_v = max_v.max(z);
        }
        let mean = sum / n as f64;
        let var = sum_sq / n as f64 - mean * mean;
        assert!(mean.abs() < 0.02, "N(0,1) mean={mean:.6}");
        assert!((var - 1.0).abs() < 0.03, "N(0,1) var={var:.6}");
        assert!(
            min_v < -3.0 && max_v > 3.0,
            "N(0,1) range=[{min_v:.3}, {max_v:.3}]"
        );
    }

    #[test]
    fn test_gamma_sample_moments_and_edge_cases() {
        let mut rng = StdRng::seed_from_u64(404);
        assert_eq!(gamma_sample(&mut rng, 0.0), 0.0);
        assert_eq!(gamma_sample(&mut rng, -2.5), 0.0);
        assert_eq!(gamma_sample(&mut rng, f64::NAN), 0.0);
        assert_eq!(gamma_sample(&mut rng, f64::INFINITY), 0.0);

        // Gamma(shape, scale=1) has mean = shape, var = shape
        for &shape in &[0.5_f64, 1.0, 5.0] {
            let n = 50_000;
            let mut sum = 0.0;
            let mut sum_sq = 0.0;
            let mut max_v = 0.0_f64;
            for _ in 0..n {
                let g = gamma_sample(&mut rng, shape);
                assert!(g.is_finite() && g >= 0.0);
                sum += g;
                sum_sq += g * g;
                max_v = max_v.max(g);
            }
            let mean = sum / n as f64;
            let var = sum_sq / n as f64 - mean * mean;
            assert!(
                (mean - shape).abs() < 0.05 * shape.max(1.0),
                "Gamma({shape}) mean={mean:.6}, expected={shape}"
            );
            assert!(
                (var - shape).abs() < 0.1 * shape.max(1.0),
                "Gamma({shape}) var={var:.6}, expected={shape}, max={max_v:.6}"
            );
        }
    }

    #[test]
    fn test_bandit_thompson_sampling() {
        let policy = BanditRouterPolicy::new(
            vec!["model_a".into(), "model_b".into()],
            BanditStrategy::ThompsonSampling,
        );
        for _ in 0..10 {
            policy.update("model_a", 0.8);
        }
        for _ in 0..10 {
            policy.update("model_b", 0.2);
        }
        let mut a_count = 0;
        let ctx = RoutingContext::default();
        for _ in 0..100 {
            if policy.select_model(&ctx) == "model_a" {
                a_count += 1;
            }
        }
        assert!(a_count > 50, "model_a should be selected more often");
    }

    #[test]
    fn test_bandit_ucb1() {
        let policy = BanditRouterPolicy::new(
            vec!["m1".into(), "m2".into()],
            BanditStrategy::UCB1,
        );
        let ctx = RoutingContext::default();
        let selected = policy.select_model(&ctx);
        assert!(!selected.is_empty());
    }
}
