"""Tools that let Jarvis orchestrate the agents on the Agents page.

The agents the user builds on the Agents page (``/agents``) are "managed
agents": stored by ``jarvis serve`` and run by its agent executor with their
own instruction, tools and model. These tools talk to that server over its
local HTTP API, so Jarvis can delegate from any process (web chat, hands-free
voice, Discord calls) and the run shows up on the Agents page as if the user
had sent the message there.

- ``managed_agents_list``: who is on the team and what each one does.
- ``delegate_to_agent``: hand an agent a task and wait for its report.
- ``agent_check_result``: read an agent's status and latest report later.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional

import httpx

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

API_PREFIX = "/v1/managed-agents"
DEFAULT_WAIT_SECONDS = 180
MAX_WAIT_SECONDS = 600
POLL_SECONDS = 2.0
_REPORT_LIMIT = 6000
_BUSY_STATUSES = ("running",)
_FAILED_STATUSES = ("error", "needs_attention", "budget_exceeded")


def _server_base() -> str:
    from openjarvis.tools.dashboard_tools import interface_url

    return interface_url("")


def _api_key() -> str:
    import os

    key = os.environ.get("OPENJARVIS_API_KEY", "")
    if key:
        return key
    try:
        import tomllib

        from openjarvis.core.config import DEFAULT_CONFIG_PATH

        with open(DEFAULT_CONFIG_PATH, "rb") as fh:
            raw = tomllib.load(fh)
        return str(raw.get("server", {}).get("auth", {}).get("api_key", "") or "")
    except Exception:
        return ""


class AgentServerError(RuntimeError):
    """The ``jarvis serve`` agent API could not be used."""


class AgentServerClient:
    """Minimal client for the managed-agent routes of ``jarvis serve``."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        transport: Optional[httpx.BaseTransport] = None,
        api_key: Optional[str] = None,
    ) -> None:
        self._base = (base_url if base_url is not None else _server_base()).rstrip("/")
        self._transport = transport
        self._api_key = _api_key() if api_key is None else api_key

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        headers = {}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        try:
            with httpx.Client(
                base_url=self._base,
                timeout=15.0,
                transport=self._transport,
                headers=headers,
            ) as client:
                resp = client.request(method, API_PREFIX + path, **kwargs)
        except httpx.HTTPError as exc:
            raise AgentServerError(
                "The Jarvis server (jarvis serve) is not reachable, so the "
                f"Agents page agents cannot run: {exc}"
            ) from exc
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("detail", resp.text)
            except Exception:
                detail = resp.text
            raise AgentServerError(f"{detail} (HTTP {resp.status_code})")
        return resp.json()

    def list_agents(self) -> List[Dict[str, Any]]:
        return list(self._request("GET", "").get("agents", []))

    def get_agent(self, agent_id: str) -> Dict[str, Any]:
        return dict(self._request("GET", f"/{agent_id}"))

    def send_task(self, agent_id: str, content: str) -> Dict[str, Any]:
        return dict(
            self._request(
                "POST",
                f"/{agent_id}/messages",
                json={"content": content, "mode": "immediate", "stream": False},
            )
        )

    def run(self, agent_id: str) -> Dict[str, Any]:
        return dict(self._request("POST", f"/{agent_id}/run"))

    def messages(self, agent_id: str) -> List[Dict[str, Any]]:
        return list(self._request("GET", f"/{agent_id}/messages").get("messages", []))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _norm(text: str) -> str:
    return " ".join(str(text or "").lower().replace("-", " ").replace("_", " ").split())


def resolve_agent(
    agents: List[Dict[str, Any]], wanted: str
) -> tuple[Optional[Dict[str, Any]], str]:
    """Find an agent by id or (partial, case-insensitive) name.

    Returns ``(agent, "")`` or ``(None, reason)``.
    """
    live = [a for a in agents if a.get("status") != "archived"]
    key = _norm(wanted)
    if not key:
        return None, "No agent named."
    for agent in live:
        if agent.get("id") == wanted.strip():
            return agent, ""
    exact = [a for a in live if _norm(a.get("name", "")) == key]
    if len(exact) == 1:
        return exact[0], ""
    partial = [
        a
        for a in live
        if key in _norm(a.get("name", "")) or _norm(a.get("name", "")) in key
    ]
    if len(partial) == 1:
        return partial[0], ""
    names = ", ".join(f"'{a.get('name')}'" for a in live) or "none"
    if len(partial) > 1:
        return None, f"'{wanted}' matches several agents ({names}); use the exact name."
    return None, f"No agent called '{wanted}'. Agents on the Agents page: {names}."


def _describe(agent: Dict[str, Any]) -> str:
    config = agent.get("config") or {}
    purpose = str(config.get("instruction") or agent.get("agent_type") or "").strip()
    if len(purpose) > 300:
        purpose = purpose[:300].rsplit(" ", 1)[0] + "…"
    tools = config.get("tools") or []
    line = f"- {agent.get('name')} (id {agent.get('id')}, {agent.get('status')})"
    if purpose:
        line += f": {purpose}"
    if tools:
        line += f" Tools: {', '.join(tools[:12])}"
        if len(tools) > 12:
            line += f" (+{len(tools) - 12} more)"
    return line


def _clip(text: str) -> str:
    text = str(text or "").strip()
    if len(text) <= _REPORT_LIMIT:
        return text
    return text[:_REPORT_LIMIT] + "\n…(report cut; full text on the Agents page)"


def _replies_after(
    messages: List[Dict[str, Any]], since: float
) -> List[Dict[str, Any]]:
    replies = [
        m
        for m in messages
        if m.get("direction") == "agent_to_user"
        and float(m.get("created_at") or 0) >= since
    ]
    return sorted(replies, key=lambda m: float(m.get("created_at") or 0))


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


class _ManagedAgentTool(BaseTool):
    def __init__(
        self,
        client: Optional[AgentServerClient] = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._client = client
        self._sleep = sleep
        self._clock = clock

    @property
    def client(self) -> AgentServerClient:
        if self._client is None:
            self._client = AgentServerClient()
        return self._client

    def _result(self, content: str, ok: bool = True, **metadata: Any) -> ToolResult:
        return ToolResult(
            tool_name=self.tool_id, success=ok, content=content, metadata=metadata
        )

    def _find(self, wanted: str) -> tuple[Optional[Dict[str, Any]], str]:
        return resolve_agent(self.client.list_agents(), wanted)


@ToolRegistry.register("managed_agents_list")
class ManagedAgentsListTool(_ManagedAgentTool):
    tool_id = "managed_agents_list"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description=(
                "List the agents on the user's Agents page (your team of "
                "specialist agents, e.g. a code reviewer or research tracker): "
                "name, status, what each one does and its tools. Call it when "
                "a job fits a specialist, then hand it over with "
                "delegate_to_agent."
            ),
            parameters={"type": "object", "properties": {}},
            category="agents",
        )

    def execute(self, **params: Any) -> ToolResult:
        try:
            agents = [
                a for a in self.client.list_agents() if a.get("status") != "archived"
            ]
        except AgentServerError as exc:
            return self._result(str(exc), ok=False)
        if not agents:
            return self._result(
                "There are no agents on the Agents page yet. The user can add "
                "them at /agents (dashboard_open 'agents')."
            )
        lines = [_describe(a) for a in agents]
        return self._result(
            "Agents you can delegate to with delegate_to_agent:\n" + "\n".join(lines),
            count=len(agents),
        )


@ToolRegistry.register("delegate_to_agent")
class DelegateToAgentTool(_ManagedAgentTool):
    tool_id = "delegate_to_agent"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description=(
                "Hand a task to one of the user's agents from the Agents page "
                "and wait for its report. The agent works with its own "
                "instruction and tools; write a self-contained task (paths, "
                "URLs, what to report). Returns the agent's report, or says it "
                "is still working, in which case read it later with "
                "agent_check_result. Leave task empty to run the agent's "
                "standing instruction. Use managed_agents_list for names."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "agent": {
                        "type": "string",
                        "description": "Agent name (or id) from managed_agents_list.",
                    },
                    "task": {
                        "type": "string",
                        "description": "What the agent should do and report back.",
                    },
                    "wait_seconds": {
                        "type": "integer",
                        "description": (
                            f"How long to wait for the report (default "
                            f"{DEFAULT_WAIT_SECONDS}, max {MAX_WAIT_SECONDS}; "
                            "0 = start it and return at once)."
                        ),
                    },
                },
                "required": ["agent"],
            },
            category="agents",
            timeout_seconds=MAX_WAIT_SECONDS + 30,
        )

    def execute(self, **params: Any) -> ToolResult:
        wanted = str(params.get("agent") or "").strip()
        task = str(params.get("task") or "").strip()
        try:
            wait = int(params.get("wait_seconds", DEFAULT_WAIT_SECONDS))
        except (TypeError, ValueError):
            wait = DEFAULT_WAIT_SECONDS
        wait = max(0, min(wait, MAX_WAIT_SECONDS))

        try:
            agent, reason = self._find(wanted)
            if agent is None:
                return self._result(reason, ok=False)
            agent_id, name = agent["id"], agent.get("name", agent["id"])
            if agent.get("status") == "paused":
                return self._result(
                    f"{name} is paused on the Agents page; ask the user to "
                    "resume it first.",
                    ok=False,
                )
            if agent.get("status") in _BUSY_STATUSES:
                if task:
                    self.client.send_task(agent_id, task)
                return self._result(
                    f"{name} is busy with another run."
                    + (" Your task is queued for its next run." if task else "")
                    + " Check later with agent_check_result.",
                    agent_id=agent_id,
                    status="queued",
                )

            since = self._clock() - 1.0
            if task:
                sent = self.client.send_task(agent_id, task)
                since = float(sent.get("created_at") or since)
            else:
                self.client.run(agent_id)

            if wait == 0:
                return self._result(
                    f"{name} started. Read its report later with agent_check_result.",
                    agent_id=agent_id,
                    status="running",
                )
            return self._wait_for_report(agent_id, name, since, wait)
        except AgentServerError as exc:
            return self._result(str(exc), ok=False)

    def _wait_for_report(
        self, agent_id: str, name: str, since: float, wait: int
    ) -> ToolResult:
        deadline = self._clock() + wait
        seen_running = False
        while True:
            replies = _replies_after(self.client.messages(agent_id), since)
            if replies:
                return self._result(
                    f"Report from {name}:\n{_clip(replies[-1].get('content', ''))}",
                    agent_id=agent_id,
                    status="completed",
                )
            state = self.client.get_agent(agent_id)
            status = state.get("status")
            if status in _BUSY_STATUSES:
                seen_running = True
            elif status in _FAILED_STATUSES:
                summary = str(state.get("summary_memory") or "").strip()
                return self._result(
                    f"{name} failed ({status}). {summary[-800:]}".strip(),
                    ok=False,
                    agent_id=agent_id,
                    status=status,
                )
            elif seen_running and status == "idle":
                # Finished without storing a report (e.g. empty answer).
                replies = _replies_after(self.client.messages(agent_id), since)
                if replies:
                    continue
                return self._result(
                    f"{name} finished without a report. See the Agents page.",
                    agent_id=agent_id,
                    status="completed",
                )
            if self._clock() >= deadline:
                return self._result(
                    f"{name} is still working after {wait}s. It keeps going in "
                    "the background; read its report later with "
                    "agent_check_result (also on the Agents page).",
                    agent_id=agent_id,
                    status="running",
                )
            self._sleep(POLL_SECONDS)


@ToolRegistry.register("agent_check_result")
class AgentCheckResultTool(_ManagedAgentTool):
    tool_id = "agent_check_result"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description=(
                "Check one of the user's Agents page agents: whether it is "
                "still running and its latest report. Use it after "
                "delegate_to_agent said the agent is still working."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "agent": {
                        "type": "string",
                        "description": "Agent name (or id).",
                    },
                },
                "required": ["agent"],
            },
            category="agents",
        )

    def execute(self, **params: Any) -> ToolResult:
        wanted = str(params.get("agent") or "").strip()
        try:
            agent, reason = self._find(wanted)
            if agent is None:
                return self._result(reason, ok=False)
            agent_id, name = agent["id"], agent.get("name", agent["id"])
            status = agent.get("status")
            replies = _replies_after(self.client.messages(agent_id), 0.0)
        except AgentServerError as exc:
            return self._result(str(exc), ok=False)
        head = f"{name} is {status}."
        if not replies:
            return self._result(f"{head} It has no report yet.", status=status)
        last = replies[-1]
        when = time.strftime(
            "%Y-%m-%d %H:%M", time.localtime(float(last.get("created_at") or 0))
        )
        return self._result(
            f"{head} Latest report ({when}):\n{_clip(last.get('content', ''))}",
            status=status,
            agent_id=agent_id,
        )


__all__ = [
    "AgentCheckResultTool",
    "AgentServerClient",
    "AgentServerError",
    "DelegateToAgentTool",
    "ManagedAgentsListTool",
    "resolve_agent",
]
