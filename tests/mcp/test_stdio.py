"""Tests for the MCP stdio transport (``jarvis mcp-server``)."""

from __future__ import annotations

import io
import json

import pytest

from openjarvis.mcp.server import MCPServer
from openjarvis.mcp.stdio import handle_message, serve_stdio
from openjarvis.tools.calculator import CalculatorTool
from openjarvis.tools.think import ThinkTool


@pytest.fixture
def server():
    return MCPServer([CalculatorTool(), ThinkTool()])


def _call(server, msg):
    return handle_message(server, json.dumps(msg))


def test_initialize_echoes_supported_client_version(server):
    resp = _call(
        server,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}},
        },
    )
    assert resp["id"] == 1
    assert resp["result"]["protocolVersion"] == "2025-06-18"
    assert resp["result"]["serverInfo"]["name"] == "openjarvis"
    assert resp["result"]["capabilities"] == {"tools": {"listChanged": False}}


def test_initialize_unknown_version_gets_server_version(server):
    resp = _call(
        server,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "1999-01-01"},
        },
    )
    assert resp["result"]["protocolVersion"] == MCPServer.PROTOCOL_VERSION


def test_notifications_get_no_response(server):
    assert (
        _call(server, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    )
    # A notification for a method that would otherwise error is still silent.
    assert _call(server, {"jsonrpc": "2.0", "method": "tools/list"}) is None


def test_client_responses_are_ignored(server):
    assert _call(server, {"jsonrpc": "2.0", "id": 9, "result": {}}) is None


def test_ping(server):
    assert _call(server, {"jsonrpc": "2.0", "id": "a", "method": "ping"}) == {
        "jsonrpc": "2.0",
        "id": "a",
        "result": {},
    }


def test_string_ids_are_preserved(server):
    resp = _call(server, {"jsonrpc": "2.0", "id": "req-7", "method": "tools/list"})
    assert resp["id"] == "req-7"
    assert {t["name"] for t in resp["result"]["tools"]} == {"calculator", "think"}


def test_tools_call(server):
    resp = _call(
        server,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "calculator", "arguments": {"expression": "40 + 2"}},
        },
    )
    assert resp["result"]["isError"] is False
    assert "42" in resp["result"]["content"][0]["text"]


def test_errors(server):
    assert handle_message(server, "not json")["error"]["code"] == -32700
    assert handle_message(server, "[1, 2]")["error"]["code"] == -32600
    assert _call(server, {"jsonrpc": "2.0", "id": 1})["error"]["code"] == -32600
    resp = _call(server, {"jsonrpc": "2.0", "id": 1, "method": "nope"})
    assert resp["error"]["code"] == -32601
    resp = _call(
        server, {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": []}
    )
    assert resp["error"]["code"] == -32600


def test_serve_stdio_writes_only_protocol_lines(server, capsys):
    class NoisyTool(ThinkTool):
        def execute(self, **params):
            print("stray output from a tool")
            return super().execute(**params)

    noisy = MCPServer([NoisyTool()])
    stdin = io.StringIO(
        "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                "",
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "think", "arguments": {"thought": "hi"}},
                    }
                ),
            ]
        )
        + "\n"
    )
    stdout = io.StringIO()
    serve_stdio(noisy, stdin, stdout)

    lines = stdout.getvalue().splitlines()
    assert [json.loads(line)["id"] for line in lines] == [1, 2]
    assert "stray output from a tool" in capsys.readouterr().err
