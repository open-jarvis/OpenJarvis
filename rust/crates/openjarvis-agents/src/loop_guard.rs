//! Loop guard — detect and prevent agent loops.

use sha2::{Digest, Sha256};
use std::collections::{HashMap, VecDeque};

#[allow(dead_code)]
pub struct LoopGuard {
    call_counts: HashMap<String, usize>,
    recent_calls: VecDeque<String>,
    per_tool_counts: HashMap<String, usize>,
    poll_budget: usize,
    max_identical: usize,
    ping_pong_window: usize,
}

impl LoopGuard {
    pub fn new(max_identical: usize, max_ping_pong: usize, poll_budget: usize) -> Self {
        let ping_pong_window = max_ping_pong.saturating_mul(2).max(1);

        Self {
            call_counts: HashMap::new(),
            recent_calls: VecDeque::new(),
            per_tool_counts: HashMap::new(),
            poll_budget,
            max_identical,
            ping_pong_window,
        }
    }

    /// Check a tool call for loop patterns.
    /// Returns the human-readable error message if a loop is detected.
    pub fn check(&mut self, tool_name: &str, arguments: &str) -> Option<String> {
        self.check_with_key(tool_name, arguments)
            .map(|(reason, _key)| reason)
    }

    /// Check a tool call and return a stable detector key alongside its reason.
    pub fn check_with_key(&mut self, tool_name: &str, arguments: &str) -> Option<(String, String)> {
        // 1. Identical calls.
        let hash = self.hash_call(tool_name, arguments);
        let count = self.call_counts.entry(hash.clone()).or_insert(0);
        *count += 1;

        if *count > self.max_identical {
            return Some((
                format!(
                    "Identical call to '{tool_name}' repeated {count} times (max {}).",
                    self.max_identical
                ),
                format!("identical:{hash}"),
            ));
        }

        // 2. Per-tool call budget.
        let count = self
            .per_tool_counts
            .entry(tool_name.to_string())
            .or_insert(0);
        *count += 1;

        if *count > self.poll_budget {
            return Some((
                format!(
                    "Tool '{tool_name}' exceeded poll budget ({}).",
                    self.poll_budget
                ),
                format!("poll:{tool_name}"),
            ));
        }

        // 3. Ping-pong detection: periods 2 and 3.
        self.recent_calls.push_back(tool_name.to_string());

        let max_history = self.ping_pong_window.saturating_mul(2).max(6);
        while self.recent_calls.len() > max_history {
            self.recent_calls.pop_front();
        }

        if self.recent_calls.len() >= self.ping_pong_window && self.detect_ping_pong() {
            return Some((
                "Repetitive tool-calling pattern detected (ping-pong).".to_string(),
                "ping_pong".to_string(),
            ));
        }

        None
    }

    pub fn reset(&mut self) {
        self.call_counts.clear();
        self.recent_calls.clear();
        self.per_tool_counts.clear();
    }

    fn detect_ping_pong(&self) -> bool {
        let seq: Vec<&str> = self.recent_calls.iter().map(String::as_str).collect();
        let n = seq.len();

        for period in [2, 3] {
            if n >= period * 2 {
                let tail = &seq[n - period * 2..];
                let pattern = &tail[..period];

                if tail
                    .iter()
                    .enumerate()
                    .all(|(i, tool)| *tool == pattern[i % period])
                {
                    return true;
                }
            }
        }

        false
    }

    fn hash_call(&self, tool_name: &str, arguments: &str) -> String {
        let mut hasher = Sha256::new();
        hasher.update(tool_name.as_bytes());
        hasher.update(b":");
        hasher.update(arguments.as_bytes());
        let digest = hasher.finalize();

        let mut encoded = String::with_capacity(16);
        const HEX: &[u8; 16] = b"0123456789abcdef";

        for byte in digest.iter().take(8).copied() {
            encoded.push(HEX[(byte >> 4) as usize] as char);
            encoded.push(HEX[(byte & 0x0f) as usize] as char);
        }

        encoded
    }
}

impl Default for LoopGuard {
    fn default() -> Self {
        Self::new(3, 3, 5)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_identical_call_detection_respects_limit() {
        let mut guard = LoopGuard::new(3, 3, 100);

        for _ in 0..3 {
            assert!(guard.check("calc", r#"{"expr":"2+2"}"#).is_none());
        }

        assert!(guard.check("calc", r#"{"expr":"2+2"}"#).is_some());
    }

    #[test]
    fn test_different_calls_ok() {
        let mut guard = LoopGuard::new(3, 3, 100);

        assert!(guard.check("calc", r#"{"expr":"2+2"}"#).is_none());
        assert!(guard.check("calc", r#"{"expr":"3+3"}"#).is_none());
    }

    #[test]
    fn test_poll_budget_is_per_tool() {
        let mut guard = LoopGuard::new(100, 3, 2);

        assert!(guard.check("tool_a", "1").is_none());
        assert!(guard.check("tool_b", "1").is_none());
        assert!(guard.check("tool_a", "2").is_none());
        assert!(guard.check("tool_b", "2").is_none());
        assert!(guard.check("tool_a", "3").is_some());
    }

    #[test]
    fn test_ping_pong_period_two() {
        let mut guard = LoopGuard::new(100, 2, 100);

        for (tool, args) in [("a", "1"), ("b", "2"), ("a", "3")] {
            assert!(guard.check(tool, args).is_none());
        }

        assert!(guard.check("b", "4").is_some());
    }

    #[test]
    fn test_ping_pong_period_three() {
        let mut guard = LoopGuard::new(100, 3, 100);

        for (tool, args) in [("a", "1"), ("b", "2"), ("c", "3"), ("a", "4"), ("b", "5")] {
            assert!(guard.check(tool, args).is_none());
        }

        assert!(guard.check("c", "6").is_some());
    }

    #[test]
    fn test_check_with_key_returns_stable_detector_key() {
        let mut guard = LoopGuard::new(1, 3, 100);

        assert!(guard.check_with_key("calc", "same").is_none());

        let (_, first_key) = guard.check_with_key("calc", "same").unwrap();
        let (_, second_key) = guard.check_with_key("calc", "same").unwrap();

        assert_eq!(first_key, second_key);
        assert!(first_key.starts_with("identical:"));
    }

    #[test]
    fn test_reset_clears_all_tracking() {
        let mut guard = LoopGuard::new(1, 3, 1);

        assert!(guard.check("calc", "same").is_none());
        assert!(guard.check("calc", "same").is_some());

        guard.reset();

        assert!(guard.check("calc", "same").is_none());
    }
}
