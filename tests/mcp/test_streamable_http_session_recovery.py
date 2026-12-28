"""Tests for MCP Streamable HTTP session expiration (HTTP 404) recovery."""

from __future__ import annotations

import json
from typing import Any, List, Tuple

import httpx
import pytest

from openjarvis.mcp.client import MCPClient
from openjarvis.mcp.transport import MCPSessionExpiredError, StreamableHTTPTransport


def _json_response(payload: dict[str, Any], *, session_id: str | None = None) -> httpx.Response:
    headers = {"content-type": "application/json"}
    if session_id is not None:
        headers["mcp-session-id"] = session_id
    return httpx.Response(200, json=payload, headers=headers)


def _make_transport(handler: Any) -> StreamableHTTPTransport:
    transport = StreamableHTTPTransport("http://mcp.local/mcp")
    transport._client.close()
    transport._client = httpx.Client(transport=httpx.MockTransport(handler))
    return transport


def test_call_tool_reinitializes_and_retries_once_on_404_session_expiry() -> None:
    seen: List[Tuple[str, str | None]] = []
    active_session = {"id": "sess-1"}
    dropped = {"once": False}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        method = body["method"]
        sid = request.headers.get("mcp-session-id")
        seen.append((method, sid))

        if method == "initialize":
            if dropped["once"]:
                active_session["id"] = "sess-2"
            return _json_response(
                {"jsonrpc": "2.0", "id": body["id"], "result": {"capabilities": {}}},
                session_id=active_session["id"],
            )
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "tools/call":
            if not dropped["once"] and sid == "sess-1":
                dropped["once"] = True
                return httpx.Response(404, text="Session not found")
            assert sid == "sess-2"
            return _json_response(
                {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"content": [{"type": "text", "text": "pong"}], "isError": False},
                }
            )
        raise AssertionError(f"Unexpected method: {method}")

    transport = _make_transport(handler)
    with MCPClient(transport) as client:
        client.initialize()
        result = client.call_tool("ping", {})

    assert result["content"][0]["text"] == "pong"
    assert transport._session_id == "sess-2"
    assert seen == [
        ("initialize", None),
        ("notifications/initialized", "sess-1"),
        ("tools/call", "sess-1"),
        ("initialize", None),
        ("notifications/initialized", "sess-2"),
        ("tools/call", "sess-2"),
    ]


def test_404_without_session_id_raises_plain_runtime_error_without_retry() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(404, text="Not Found")

    transport = _make_transport(handler)
    with MCPClient(transport) as client:
        with pytest.raises(RuntimeError, match="returned HTTP 404") as exc_info:
            client.initialize()
        assert not isinstance(exc_info.value, MCPSessionExpiredError)

    assert calls == 1


def test_repeated_404_after_reinitialize_stops_after_one_retry() -> None:
    calls: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        method = body["method"]
        calls.append(method)
        if method == "initialize":
            return _json_response(
                {"jsonrpc": "2.0", "id": body["id"], "result": {"capabilities": {}}},
                session_id="sess-x",
            )
        if method == "notifications/initialized":
            return httpx.Response(202)
        return httpx.Response(404, text="Session gone")

    transport = _make_transport(handler)
    with MCPClient(transport) as client:
        client.initialize()
        with pytest.raises(MCPSessionExpiredError, match="session expired"):
            client.call_tool("ping", {})

    assert calls == [
        "initialize",
        "notifications/initialized",
        "tools/call",
        "initialize",
        "notifications/initialized",
        "tools/call",
    ]
