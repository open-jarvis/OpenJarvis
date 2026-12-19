"""Tests for the MCP Streamable HTTP server (``jarvis mcp-server --http``)."""

from __future__ import annotations

import json
import os
import stat
import sys
import threading
import urllib.error
import urllib.request

import pytest

from openjarvis.mcp import http as mcp_http
from openjarvis.mcp.server import MCPServer
from openjarvis.tools.calculator import CalculatorTool
from openjarvis.tools.think import ThinkTool

KEY = "oj_mcp_" + "k" * 43


@pytest.fixture
def base_url():
    httpd = mcp_http.MCPHTTPServer(
        ("127.0.0.1", 0),
        MCPServer([CalculatorTool(), ThinkTool()]),
        KEY,
        allowed_origins=["https://allowed.example"],
    )
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _request(url, *, method="POST", body=None, key=KEY, headers=None):
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if key is not None:
        req.add_header("Authorization", f"Bearer {key}")
    for name, value in (headers or {}).items():
        req.add_header(name, value)
    try:
        with _NO_PROXY.open(req, timeout=5) as resp:
            raw = resp.read()
            return resp.status, resp.headers, json.loads(raw) if raw else None
    except urllib.error.HTTPError as err:
        raw = err.read()
        return err.code, err.headers, json.loads(raw) if raw else None


PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}


def test_requires_api_key(base_url):
    status, headers, _ = _request(f"{base_url}/mcp", body=PING, key=None)
    assert status == 401
    assert headers["WWW-Authenticate"].startswith("Bearer")


def test_rejects_wrong_key(base_url):
    status, _, _ = _request(f"{base_url}/mcp", body=PING, key="oj_mcp_" + "x" * 43)
    assert status == 401
    status, _, _ = _request(
        f"{base_url}/mcp", body=PING, key=None, headers={"Authorization": KEY}
    )
    assert status == 401


def test_unauthenticated_call_runs_nothing(base_url, monkeypatch):
    calls = []
    monkeypatch.setattr(CalculatorTool, "execute", lambda self, **kw: calls.append(kw))
    _request(
        f"{base_url}/mcp",
        key=None,
        body={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "calculator", "arguments": {"expression": "1+1"}},
        },
    )
    assert calls == []


def test_ping_and_tool_call(base_url):
    assert _request(f"{base_url}/mcp", body=PING)[2] == {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {},
    }
    status, headers, body = _request(
        f"{base_url}/mcp",
        body={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "calculator", "arguments": {"expression": "40 + 2"}},
        },
    )
    assert status == 200
    assert headers["Content-Type"] == "application/json"
    assert "42" in body["result"]["content"][0]["text"]


def test_notification_gets_202(base_url):
    status, _, body = _request(
        f"{base_url}/mcp",
        body={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert (status, body) == (202, None)


def test_origin_check(base_url):
    assert (
        _request(
            f"{base_url}/mcp", body=PING, headers={"Origin": "https://evil.example"}
        )[0]
        == 403
    )
    assert (
        _request(
            f"{base_url}/mcp", body=PING, headers={"Origin": "https://allowed.example"}
        )[0]
        == 200
    )


def test_other_paths_and_methods(base_url):
    assert _request(f"{base_url}/", body=PING)[0] == 404
    assert _request(f"{base_url}/mcp", method="GET")[0] == 405
    assert _request(f"{base_url}/mcp", method="GET", key=None)[0] == 401


def test_body_limit(base_url, monkeypatch):
    monkeypatch.setattr(mcp_http, "MAX_BODY_BYTES", 100)
    status, _, _ = _request(f"{base_url}/mcp", body=b"x" * 200)
    assert status == 413


def test_short_key_refused():
    with pytest.raises(ValueError):
        mcp_http.MCPHTTPServer(("127.0.0.1", 0), MCPServer([]), "short")


def test_key_file_created_private_and_rotated(tmp_path):
    path = tmp_path / "mcp_http_key"
    key, created = mcp_http.load_or_create_key(path)
    assert created and key.startswith("oj_mcp_") and len(key) >= 40
    assert mcp_http.load_or_create_key(path) == (key, False)
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600

    rotated = mcp_http.rotate_key(path)
    assert rotated != key
    assert mcp_http.load_or_create_key(path) == (rotated, False)


def test_safe_remote_tools_exclude_dangerous_tools():
    dangerous = {
        "code_interpreter",
        "repl",
        "shell_exec",
        "file_write",
        "channel_send",
        "browser_navigate",
        "execute_pending_actions",
    }
    assert dangerous.isdisjoint(mcp_http.SAFE_REMOTE_TOOLS)
