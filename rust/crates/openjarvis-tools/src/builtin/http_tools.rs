//! HTTP request tool.

use crate::traits::BaseTool;
use once_cell::sync::Lazy;
use openjarvis_core::{OpenJarvisError, ToolResult, ToolSpec};
use openjarvis_security::ssrf::validated_destination;
use serde_json::Value;
use std::collections::HashMap;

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

fn direct_client(
    url: &reqwest::Url,
    addresses: &[std::net::SocketAddr],
) -> Result<reqwest::blocking::Client, OpenJarvisError> {
    // Neither a proxy nor an automatic redirect may choose a new destination.
    let mut builder = reqwest::blocking::Client::builder()
        .timeout(std::time::Duration::from_secs(30))
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none());
    if let Some(host) = url.domain() {
        builder = builder.resolve_to_addrs(host, addresses);
    }
    builder
        .build()
        .map_err(|e| OpenJarvisError::Io(std::io::Error::other(e.to_string())))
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
        let method = params["method"].as_str().unwrap_or("GET").to_uppercase();

        let (url, addresses) = match validated_destination(url) {
            Ok(target) => target,
            Err(reason) => return Ok(ToolResult::failure("http_request", reason)),
        };
        if !matches!(url.scheme(), "http" | "https")
            || !url.username().is_empty()
            || url.password().is_some()
        {
            return Ok(ToolResult::failure(
                "http_request",
                "Expected an HTTP(S) URL without credentials",
            ));
        }
        // Preserve the original host for TLS while using the approved addresses.
        let client = direct_client(&url, &addresses)?;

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
                // Let the client derive the authority from the validated URL.
                if k.eq_ignore_ascii_case("host") {
                    continue;
                }
                if let Some(val) = v.as_str() {
                    request = request.header(k.as_str(), val);
                }
            }
        }

        match request.send() {
            Ok(resp) => {
                if resp.status().is_redirection() && resp.headers().contains_key("location") {
                    return Ok(ToolResult::failure(
                        "http_request",
                        "Automatic redirects are disabled for native HTTP requests.",
                    ));
                }
                let status = resp.status().as_u16();
                let body = resp.text().unwrap_or_default();
                let truncated = if body.len() > 10000 {
                    format!("{}...(truncated)", &body[..10000])
                } else {
                    body
                };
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

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpListener;
    use std::time::Duration;

    #[test]
    fn uses_selected_address_and_stops_at_first_redirect() {
        // The transport is given a local fixture address directly. No external
        // server or DNS is involved, and the production validator is unchanged.
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let address = listener.local_addr().unwrap();
        let url =
            reqwest::Url::parse(&format!("http://fixture.invalid:{}/", address.port())).unwrap();
        let client = direct_client(&url, &[address]).unwrap();
        let server = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            stream
                .set_read_timeout(Some(Duration::from_secs(2)))
                .unwrap();
            let mut data = [0u8; 4096];
            let n = stream.read(&mut data).unwrap();
            assert!(String::from_utf8_lossy(&data[..n]).contains("fixture.invalid"));
            stream.write_all(b"HTTP/1.1 302 Found\r\nLocation: /next\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").unwrap();
        });
        let response = client.get(url).send().unwrap();
        assert_eq!(response.status(), reqwest::StatusCode::FOUND);
        server.join().unwrap();
    }
}
