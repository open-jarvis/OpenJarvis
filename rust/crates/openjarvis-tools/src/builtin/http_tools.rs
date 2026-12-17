//! HTTP request tool.

use crate::traits::BaseTool;
use once_cell::sync::Lazy;
use openjarvis_core::{OpenJarvisError, ToolResult, ToolSpec};
use openjarvis_security::resolve_public_address;
use serde_json::Value;
use std::collections::HashMap;
use std::net::SocketAddr;

static SPEC: Lazy<ToolSpec> = Lazy::new(|| ToolSpec {
    name: "http_request".into(),
    description: "Make an HTTP request".into(),
    parameters: serde_json::json!({
        "type": "object",
        "properties": {
            "url": { "type": "string", "description": "URL to request" },
            "method": { "type": "string", "description": "HTTP method (GET, POST, etc.)" },
            "body": { "type": "string", "description": "Request body (optional)" },
            "headers": { "type": "object", "description": "HTTP headers (optional)" }
        },
        "required": ["url"]
    }),
    category: "network".into(),
    cost_estimate: 0.0,
    latency_estimate: 0.0,
    requires_confirmation: false,
    timeout_seconds: 30.0,
    required_capabilities: vec!["network:fetch".into()],
    metadata: HashMap::new(),
});

pub struct HttpRequestTool;

fn truncate_response_body(body: &str, max_chars: usize) -> (String, bool) {
    if body.chars().count() > max_chars {
        let prefix: String = body.chars().take(max_chars).collect();
        (format!("{prefix}...(truncated)"), true)
    } else {
        (body.to_string(), false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unicode_truncation_is_character_safe() {
        let body = "界".repeat(10001);
        let (truncated, was_truncated) = truncate_response_body(&body, 10000);
        assert!(was_truncated);
        assert!(truncated.ends_with("...(truncated)"));
        assert_eq!(
            truncated.chars().count(),
            10000 + "...(truncated)".chars().count()
        );
    }

    #[test]
    fn unknown_method_is_rejected_before_network() {
        let params = serde_json::json!({
            "url": "https://example.com",
            "method": "TRACE"
        });
        let result = HttpRequestTool.execute(&params).unwrap();
        assert!(!result.success);
        assert!(result.content.contains("Unsupported HTTP method"));
    }

    #[test]
    fn non_string_method_is_rejected_before_network() {
        let params = serde_json::json!({
            "url": "https://example.com",
            "method": 7
        });
        let result = HttpRequestTool.execute(&params).unwrap();
        assert!(!result.success);
        assert!(result.content.contains("expected a string"));
    }
}

impl BaseTool for HttpRequestTool {
    fn tool_id(&self) -> &str {
        "http_request"
    }
    fn spec(&self) -> &ToolSpec {
        &SPEC
    }
    fn execute(&self, params: &Value) -> Result<ToolResult, OpenJarvisError> {
        let url = params["url"].as_str().unwrap_or("");
        let method = match params.get("method") {
            None => "GET".to_string(),
            Some(Value::String(value)) => value.to_uppercase(),
            Some(_) => {
                return Ok(ToolResult::failure(
                    "http_request",
                    "Invalid HTTP method: expected a string",
                ));
            }
        };
        if !matches!(
            method.as_str(),
            "GET" | "POST" | "PUT" | "DELETE" | "PATCH" | "HEAD"
        ) {
            return Ok(ToolResult::failure(
                "http_request",
                format!("Unsupported HTTP method: {method}"),
            ));
        }

        let (host, port, ip) = match resolve_public_address(url) {
            Ok(resolved) => resolved,
            Err(ssrf_error) => {
                return Ok(ToolResult::failure("http_request", ssrf_error));
            }
        };

        let client = reqwest::blocking::Client::builder()
            .timeout(std::time::Duration::from_secs(30))
            .redirect(reqwest::redirect::Policy::none())
            .resolve(&host, SocketAddr::new(ip, port))
            .build()
            .map_err(|e| OpenJarvisError::Io(std::io::Error::other(e.to_string())))?;

        let mut request = match method.as_str() {
            "POST" => client.post(url),
            "PUT" => client.put(url),
            "DELETE" => client.delete(url),
            "PATCH" => client.patch(url),
            "HEAD" => client.head(url),
            _ => client.get(url),
        };

        if let Some(body) = params["body"].as_str() {
            request = request.body(body.to_string());
        }

        if let Some(headers) = params["headers"].as_object() {
            for (k, v) in headers {
                if let Some(val) = v.as_str() {
                    request = request.header(k.as_str(), val);
                }
            }
        }

        match request.send() {
            Ok(resp) => {
                let status = resp.status().as_u16();
                let body = resp.text().unwrap_or_default();
                let (truncated, _) = truncate_response_body(&body, 10000);
                let content = format!("Status: {status}\n{truncated}");
                if status < 400 {
                    Ok(ToolResult::success("http_request", content))
                } else {
                    Ok(ToolResult::failure("http_request", content))
                }
            }
            Err(e) => Ok(ToolResult::failure(
                "http_request",
                format!("Request failed: {e}"),
            )),
        }
    }
}
