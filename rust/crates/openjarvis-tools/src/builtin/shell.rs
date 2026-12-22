//! Shell execution tool.

use crate::traits::BaseTool;
use openjarvis_core::{OpenJarvisError, ToolResult, ToolSpec};
use once_cell::sync::Lazy;
use serde_json::Value;
use std::collections::HashMap;
use std::io::{Read, Seek, SeekFrom};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

static SPEC: Lazy<ToolSpec> = Lazy::new(|| ToolSpec {
    name: "shell_exec".into(),
    description: "Execute a shell command and return its output".into(),
    parameters: serde_json::json!({
        "type": "object",
        "properties": {
            "command": { "type": "string", "description": "Shell command to execute" },
            "cwd": { "type": "string", "description": "Working directory (optional)" },
            "timeout": { "type": "integer", "description": "Timeout in seconds (default 30, max 300)" }
        },
        "required": ["command"]
    }),
    category: "system".into(),
    cost_estimate: 0.0,
    latency_estimate: 0.0,
    requires_confirmation: true,
    timeout_seconds: 30.0,
    required_capabilities: vec!["code:execute".into()],
    metadata: HashMap::new(),
});

/// Environment variables passed to the child. Everything else (API keys,
/// tokens, ...) is withheld, mirroring the Python `shell_exec` tool.
const SAFE_ENV: &[&str] = &["PATH", "HOME", "USER", "LANG", "TERM"];
#[cfg(windows)]
const WINDOWS_ENV: &[&str] = &[
    "SystemRoot", "SystemDrive", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERPROFILE",
    "LOCALAPPDATA", "APPDATA",
];

const DEFAULT_TIMEOUT_SECS: u64 = 30;
const MAX_TIMEOUT_SECS: u64 = 300;
/// Maximum bytes kept per output stream.
const MAX_OUTPUT_BYTES: u64 = 102_400;

pub struct ShellExecTool;

fn read_capped(file: &mut std::fs::File, label: &str) -> String {
    let mut raw = Vec::new();
    if file.seek(SeekFrom::Start(0)).is_ok() {
        let _ = file.take(MAX_OUTPUT_BYTES + 1).read_to_end(&mut raw);
    }
    let truncated = raw.len() as u64 > MAX_OUTPUT_BYTES;
    if truncated {
        raw.truncate(MAX_OUTPUT_BYTES as usize);
    }
    let mut text = String::from_utf8_lossy(&raw).into_owned();
    if truncated {
        text.push_str(&format!("\n... ({label} truncated)"));
    }
    text
}

/// Kill the child and, on Unix, its whole process group.
fn kill_tree(child: &mut std::process::Child) {
    #[cfg(unix)]
    {
        let _ = Command::new("kill")
            .args(["-KILL", &format!("-{}", child.id())])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
    let _ = child.kill();
    let _ = child.wait();
}

impl BaseTool for ShellExecTool {
    fn tool_id(&self) -> &str {
        "shell_exec"
    }
    fn spec(&self) -> &ToolSpec {
        &SPEC
    }
    fn execute(&self, params: &Value) -> Result<ToolResult, OpenJarvisError> {
        let command = params["command"].as_str().unwrap_or("");
        let cwd = params["cwd"].as_str();
        let timeout = params["timeout"]
            .as_u64()
            .unwrap_or(DEFAULT_TIMEOUT_SECS)
            .clamp(1, MAX_TIMEOUT_SECS);

        let mut cmd = if cfg!(target_os = "windows") {
            let mut c = Command::new("cmd");
            c.args(["/C", command]);
            c
        } else {
            let mut c = Command::new("sh");
            c.args(["-c", command]);
            c
        };

        // Minimal environment: do not leak the parent's secrets to the child.
        cmd.env_clear();
        for key in SAFE_ENV {
            if let Ok(val) = std::env::var(key) {
                cmd.env(key, val);
            }
        }
        #[cfg(windows)]
        for key in WINDOWS_ENV {
            if let Ok(val) = std::env::var(key) {
                cmd.env(key, val);
            }
        }

        #[cfg(unix)]
        {
            use std::os::unix::process::CommandExt;
            cmd.process_group(0);
        }

        if let Some(dir) = cwd {
            cmd.current_dir(dir);
        }

        // Temp files (not pipes) so a descendant holding a pipe open cannot
        // block us, and large output stays out of memory.
        let (mut out_f, mut err_f) = match (tempfile::tempfile(), tempfile::tempfile()) {
            (Ok(o), Ok(e)) => (o, e),
            (Err(e), _) | (_, Err(e)) => {
                return Ok(ToolResult::failure(
                    "shell_exec",
                    format!("Failed to create output buffer: {e}"),
                ))
            }
        };
        let (out_w, err_w) = match (out_f.try_clone(), err_f.try_clone()) {
            (Ok(o), Ok(e)) => (o, e),
            (Err(e), _) | (_, Err(e)) => {
                return Ok(ToolResult::failure(
                    "shell_exec",
                    format!("Failed to create output buffer: {e}"),
                ))
            }
        };
        cmd.stdin(Stdio::null()).stdout(out_w).stderr(err_w);

        let mut child = match cmd.spawn() {
            Ok(c) => c,
            Err(e) => {
                return Ok(ToolResult::failure(
                    "shell_exec",
                    format!("Failed to execute: {e}"),
                ))
            }
        };

        let deadline = Instant::now() + Duration::from_secs(timeout);
        let status = loop {
            match child.try_wait() {
                Ok(Some(status)) => break Some(status),
                Ok(None) => {
                    if Instant::now() >= deadline {
                        kill_tree(&mut child);
                        break None;
                    }
                    std::thread::sleep(Duration::from_millis(20));
                }
                Err(e) => {
                    kill_tree(&mut child);
                    return Ok(ToolResult::failure(
                        "shell_exec",
                        format!("Failed to wait for command: {e}"),
                    ));
                }
            }
        };

        let stdout = read_capped(&mut out_f, "stdout");
        let stderr = read_capped(&mut err_f, "stderr");

        match status {
            None => Ok(ToolResult::failure(
                "shell_exec",
                format!(
                    "Command timed out after {timeout}s\n--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}"
                ),
            )),
            Some(status) => {
                let exit_code = status.code().unwrap_or(-1);
                let content = format!(
                    "Exit code: {exit_code}\n--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}"
                );
                if status.success() {
                    Ok(ToolResult::success("shell_exec", content))
                } else {
                    Ok(ToolResult::failure("shell_exec", content))
                }
            }
        }
    }
}


#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn echo_works() {
        let r = ShellExecTool.execute(&json!({"command": "echo hi"})).unwrap();
        assert!(r.success);
        assert!(r.content.contains("hi"));
    }

    #[test]
    fn parent_secrets_are_not_inherited() {
        std::env::set_var("OJ_TEST_CANARY_SECRET", "hunter2");
        let r = ShellExecTool
            .execute(&json!({"command": "echo CANARY=[$OJ_TEST_CANARY_SECRET]"}))
            .unwrap();
        assert!(r.content.contains("CANARY=[]"), "{}", r.content);
        assert!(!r.content.contains("hunter2"));
    }

    #[cfg(unix)]
    #[test]
    fn path_is_still_available() {
        let r = ShellExecTool.execute(&json!({"command": "command -v ls"})).unwrap();
        assert!(r.success, "{}", r.content);
    }

    #[cfg(unix)]
    #[test]
    fn timeout_is_enforced_and_kills_children() {
        let t = Instant::now();
        let r = ShellExecTool
            .execute(&json!({"command": "sleep 30 & sleep 30", "timeout": 1}))
            .unwrap();
        assert!(!r.success);
        assert!(r.content.contains("timed out"), "{}", r.content);
        assert!(t.elapsed() < Duration::from_secs(5));
    }

    #[cfg(unix)]
    #[test]
    fn output_is_capped() {
        let r = ShellExecTool
            .execute(&json!({"command": "head -c 300000 /dev/zero | tr '\\0' a"}))
            .unwrap();
        assert!(r.content.contains("stdout truncated"));
        assert!(r.content.len() < 110_000);
    }
}
