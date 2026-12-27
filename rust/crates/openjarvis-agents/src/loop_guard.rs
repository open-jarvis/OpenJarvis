//! Loop guard — detect and prevent agent loops.

use sha2::{Digest, Sha256};
use std::collections::{HashMap, VecDeque};

#[allow(dead_code)]
pub struct LoopGuard {
    seen_counts: HashMap<String, usize>,
    recent_calls: VecDeque<String>,
    poll_budget: usize,
    poll_count: usize,
    max_identical: usize,
    max_ping_pong: usize,
}

impl LoopGuard {
    pub fn new(max_identical: usize, max_ping_pong: usize, poll_budget: usize) -> Self {
        Self {
            seen_counts: HashMap::new(),
            recent_calls: VecDeque::new(),
            poll_budget,
            poll_count: 0,
            max_identical,
            max_ping_pong,
        }
    }

    /// Check a tool call for loop patterns. Returns an error message if a loop is detected.
    pub fn check(&mut self, tool_name: &str, arguments: &str) -> Option<String> {
        let hash = self.hash_call(tool_name, arguments);

        // Check identical calls
        let identical_count = self.seen_counts.entry(hash.clone()).or_insert(0);
        *identical_count += 1;
        let blocking_threshold = if self.max_identical <= 2 {
            2
        } else {
            self.max_identical
        };
        if *identical_count >= blocking_threshold {
            return Some(format!(
                "Loop detected: identical call to '{tool_name}' with same arguments"
            ));
        }

        // Check ping-pong pattern (A-B-A-B)
        self.recent_calls.push_back(tool_name.to_string());
        if self.recent_calls.len() > self.max_ping_pong * 2 {
            self.recent_calls.pop_front();
        }

        if self.recent_calls.len() >= 4 {
            let len = self.recent_calls.len();
            let calls: Vec<&String> = self.recent_calls.iter().collect();
            if len >= 4
                && calls[len - 1] == calls[len - 3]
                && calls[len - 2] == calls[len - 4]
                && calls[len - 1] != calls[len - 2]
            {
                return Some(format!(
                    "Ping-pong loop detected between '{}' and '{}'",
                    calls[len - 1],
                    calls[len - 2]
                ));
            }
        }

        // Check poll budget
        self.poll_count += 1;
        if self.poll_count > self.poll_budget {
            return Some(format!(
                "Poll budget exceeded: {} calls made (budget: {})",
                self.poll_count, self.poll_budget
            ));
        }

        None
    }

    pub fn reset(&mut self) {
        self.seen_counts.clear();
        self.recent_calls.clear();
        self.poll_count = 0;
    }

    fn hash_call(&self, tool_name: &str, arguments: &str) -> String {
        let mut hasher = Sha256::new();
        hasher.update(tool_name.as_bytes());
        hasher.update(b"|");
        hasher.update(arguments.as_bytes());
        let digest = hasher.finalize();
        let mut encoded = String::with_capacity(digest.len() * 2);
        const HEX: &[u8; 16] = b"0123456789abcdef";
        for byte in digest.iter().copied() {
            encoded.push(HEX[(byte >> 4) as usize] as char);
            encoded.push(HEX[(byte & 0x0f) as usize] as char);
        }
        encoded
    }
}

impl Default for LoopGuard {
    fn default() -> Self {
        Self::new(50, 4, 100)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_identical_call_detection() {
        let mut guard = LoopGuard::new(2, 4, 100);
        assert!(guard.check("calc", r#"{"expr":"2+2"}"#).is_none());
        assert!(guard.check("calc", r#"{"expr":"2+2"}"#).is_some());
    }

    #[test]
    fn test_identical_call_threshold() {
        let mut guard = LoopGuard::new(2, 4, 100);
        assert!(guard.check("calc", r#"{"expr":"2+2"}"#).is_none());
        assert!(guard.check("calc", r#"{"expr":"2+2"}"#).is_some());
    }

    #[test]
    fn test_different_calls_ok() {
        let mut guard = LoopGuard::default();
        assert!(guard.check("calc", r#"{"expr":"2+2"}"#).is_none());
        assert!(guard.check("calc", r#"{"expr":"3+3"}"#).is_none());
    }

    #[test]
    fn test_ping_pong_detection() {
        let mut guard = LoopGuard::new(100, 4, 100);
        assert!(guard.check("tool_a", "1").is_none());
        assert!(guard.check("tool_b", "2").is_none());
        assert!(guard.check("tool_a", "3").is_none());
        let result = guard.check("tool_b", "4");
        assert!(result.is_some());
        assert!(result.unwrap().contains("Ping-pong"));
    }

    #[test]
    fn test_poll_budget() {
        let mut guard = LoopGuard::new(1000, 100, 3);
        assert!(guard.check("t1", "a1").is_none());
        assert!(guard.check("t2", "a2").is_none());
        assert!(guard.check("t3", "a3").is_none());
        let result = guard.check("t4", "a4");
        assert!(result.is_some());
        assert!(result.unwrap().contains("Poll budget"));
    }
}
