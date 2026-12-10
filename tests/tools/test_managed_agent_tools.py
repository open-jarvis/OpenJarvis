"""Tests for the tools that delegate to Agents page (managed) agents."""

from __future__ import annotations

import json

import httpx

from openjarvis.tools.managed_agent_tools import (
    AgentCheckResultTool,
    AgentServerClient,
    DelegateToAgentTool,
    ManagedAgentsListTool,
    resolve_agent,
)


class FakeServer:
    """In-memory stand-in for the /v1/managed-agents routes."""

    def __init__(self, agents, *, finish_after_polls=1, fail=False, reply="Done."):
        self.agents = {a["id"]: dict(a) for a in agents}
        self.messages = {a["id"]: [] for a in agents}
        self.finish_after_polls = finish_after_polls
        self.fail = fail
        self.reply = reply
        self.polls = 0
        self.now = 1000.0
        self.requests = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/v1/managed-agents")
        self.requests.append((request.method, path))
        parts = [p for p in path.split("/") if p]
        if request.method == "GET" and not parts:
            return httpx.Response(200, json={"agents": list(self.agents.values())})
        agent_id = parts[0]
        if agent_id not in self.agents:
            return httpx.Response(404, json={"detail": "Agent not found"})
        agent = self.agents[agent_id]
        if request.method == "GET" and len(parts) == 1:
            return httpx.Response(200, json=agent)
        if parts[1] == "messages" and request.method == "POST":
            body = json.loads(request.content)
            assert body["mode"] == "immediate" and body["stream"] is False
            self.now += 1
            msg = {
                "id": "m1",
                "direction": "user_to_agent",
                "content": body["content"],
                "created_at": self.now,
            }
            self.messages[agent_id].append(msg)
            if agent["status"] == "idle":
                agent["status"] = "running"
            return httpx.Response(200, json=msg)
        if parts[1] == "run":
            agent["status"] = "running"
            return httpx.Response(200, json={"status": "running"})
        if parts[1] == "messages" and request.method == "GET":
            if agent["status"] == "running":
                self.polls += 1
                if self.polls >= self.finish_after_polls:
                    if self.fail:
                        agent["status"] = "error"
                        agent["summary_memory"] = "ERROR: engine down"
                    else:
                        agent["status"] = "idle"
                        self.now += 5
                        self.messages[agent_id].append(
                            {
                                "id": "m2",
                                "direction": "agent_to_user",
                                "content": self.reply,
                                "created_at": self.now,
                            }
                        )
            return httpx.Response(
                200, json={"messages": list(reversed(self.messages[agent_id]))}
            )
        return httpx.Response(404, json={"detail": "unknown"})


AGENTS = [
    {
        "id": "a1",
        "name": "Code reviewer",
        "agent_type": "monitor_operative",
        "status": "idle",
        "config": {"instruction": "Review code.", "tools": ["file_read"]},
    },
    {
        "id": "a2",
        "name": "Research tracker",
        "agent_type": "monitor_operative",
        "status": "idle",
        "config": {"instruction": "Track research."},
    },
    {"id": "a3", "name": "Old", "status": "archived", "config": {}},
]


def _tool(cls, server):
    client = AgentServerClient(
        "http://test", transport=httpx.MockTransport(server.handler), api_key=""
    )
    clock = {"t": server.now}

    def sleep(s):
        clock["t"] += s

    return cls(client, sleep=sleep, clock=lambda: clock["t"])


def test_tool_ids():
    assert ManagedAgentsListTool.tool_id == "managed_agents_list"
    assert DelegateToAgentTool.tool_id == "delegate_to_agent"
    assert AgentCheckResultTool.tool_id == "agent_check_result"
    assert DelegateToAgentTool().spec.timeout_seconds > 600


def test_resolve_agent_by_partial_name_and_id():
    assert resolve_agent(AGENTS, "code review")[0]["id"] == "a1"
    assert resolve_agent(AGENTS, "a2")[0]["id"] == "a2"
    agent, reason = resolve_agent(AGENTS, "Old")
    assert agent is None and "Code reviewer" in reason
    agent, reason = resolve_agent(AGENTS, "er")
    assert agent is None and "several" in reason


def test_list_skips_archived():
    result = _tool(ManagedAgentsListTool, FakeServer(AGENTS)).execute()
    assert result.success
    assert "Code reviewer" in result.content and "Research tracker" in result.content
    assert "Old" not in result.content


def test_delegate_returns_report():
    server = FakeServer(AGENTS, finish_after_polls=3, reply="No bugs found.")
    result = _tool(DelegateToAgentTool, server).execute(
        agent="code reviewer", task="Review ~/proj"
    )
    assert result.success, result.content
    assert "No bugs found." in result.content
    assert ("POST", "/a1/messages") in server.requests


def test_delegate_without_task_runs_instruction():
    server = FakeServer(AGENTS)
    result = _tool(DelegateToAgentTool, server).execute(agent="Research tracker")
    assert result.success
    assert ("POST", "/a2/run") in server.requests


def test_delegate_times_out_but_keeps_running():
    server = FakeServer(AGENTS, finish_after_polls=10_000)
    result = _tool(DelegateToAgentTool, server).execute(
        agent="Code reviewer", task="x", wait_seconds=10
    )
    assert result.success
    assert result.metadata["status"] == "running"
    assert "agent_check_result" in result.content


def test_delegate_reports_failure():
    server = FakeServer(AGENTS, finish_after_polls=2, fail=True)
    result = _tool(DelegateToAgentTool, server).execute(agent="Code reviewer", task="x")
    assert not result.success
    assert "engine down" in result.content


def test_delegate_unknown_agent_lists_names():
    result = _tool(DelegateToAgentTool, FakeServer(AGENTS)).execute(
        agent="Accountant", task="x"
    )
    assert not result.success
    assert "Research tracker" in result.content


def test_delegate_server_down():
    def boom(request):
        raise httpx.ConnectError("refused")

    client = AgentServerClient(
        "http://test", transport=httpx.MockTransport(boom), api_key=""
    )
    result = DelegateToAgentTool(client).execute(agent="x", task="y")
    assert not result.success
    assert "not reachable" in result.content


def test_check_result_shows_latest_report():
    server = FakeServer(AGENTS)
    server.messages["a1"].append(
        {"direction": "agent_to_user", "content": "Report A", "created_at": 5.0}
    )
    result = _tool(AgentCheckResultTool, server).execute(agent="Code reviewer")
    assert result.success
    assert "Report A" in result.content and "idle" in result.content
