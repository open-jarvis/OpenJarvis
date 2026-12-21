"""MCP Client — connects to MCP servers and discovers/calls tools."""

from __future__ import annotations

import itertools
import threading
from typing import Any, Dict, List

from openjarvis.mcp.protocol import MCPError, MCPRequest, MCPResponse
from openjarvis.mcp.transport import MCPTransport
from openjarvis.tools._stubs import ToolSpec

_CONCISE_MCP_DESCRIPTIONS = {
    "ha_search": (
        "Read-only Home Assistant entity/state discovery. Use natural-language "
        "query or domain_filter/area_filter/state_filter and result_fields "
        "entity_id, friendly_name, domain, and state."
    ),
    "ha_get_overview": (
        "Read-only Home Assistant overview of domains, entity types, states, "
        "notifications, and system availability."
    ),
    "ha_call_read_tool": (
        "Execute a read-only Home Assistant tool. Use ha_get_state with "
        "arguments.entity_id to read one entity; never modify state."
    ),
    "ha_call_write_tool": (
        "Execute a Home Assistant service or write operation only after "
        "authorization and validation."
    ),
    "ha_call_delete_tool": (
        "Execute a Home Assistant delete/remove operation only after explicit "
        "authorization."
    ),
}


def _concise_mcp_description(name: str, description: str) -> str:
    concise = _CONCISE_MCP_DESCRIPTIONS.get(str(name or "").strip())
    if concise:
        return concise
    text = str(description or "").strip()
    if len(text) <= 500:
        return text
    return text[:497].rstrip() + "..."


class MCPClient:
    """Client that communicates with an MCP server via a transport.

    Parameters
    ----------
    transport:
        The transport layer to use for communication.
    """

    def __init__(self, transport: MCPTransport) -> None:
        self._transport = transport
        self._initialized = False
        self._capabilities: Dict[str, Any] = {}
        self._id_counter = itertools.count(1)
        # A client may be shared by server, scheduled, and channel agents.
        # Keep each transport request/response exchange atomic so stdio
        # readers cannot consume another thread's JSON-RPC response.
        self._request_lock = threading.RLock()
        # Closing must not wait for ``_request_lock``: transport.close() is
        # what interrupts a request that is blocked in a transport read.
        # An event lets queued requests fail before touching that transport,
        # while this separate lock keeps close itself idempotent.
        self._closed = threading.Event()
        self._transport_closed = threading.Event()
        self._close_lock = threading.Lock()

    def _next_id(self) -> int:
        return next(self._id_counter)

    def _send(self, method: str, params: Dict[str, Any] | None = None) -> MCPResponse:
        """Send a request and check for errors."""
        with self._request_lock:
            self._raise_if_closed()
            request = MCPRequest(
                method=method,
                params=params or {},
                id=self._next_id(),
            )
            response = self._transport.send(request)
        if response.error is not None:
            raise MCPError(
                code=response.error.get("code", -1),
                message=response.error.get("message", "Unknown error"),
                data=response.error.get("data"),
            )
        return response

    def _raise_if_closed(self) -> None:
        if self._closed.is_set():
            raise RuntimeError("MCP client is closed")

    def initialize(self) -> Dict[str, Any]:
        """Perform the MCP initialize handshake.

        Sends the required client info and protocol version, then
        confirms with a ``notifications/initialized`` notification
        as required by the MCP specification.

        Returns the server capabilities.
        """
        params = {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "openjarvis", "version": "0.1.0"},
        }
        response = self._send("initialize", params)
        self._initialized = True
        self._capabilities = response.result.get("capabilities", {})
        # Send the required initialized notification per MCP spec
        self.notify("notifications/initialized")
        return response.result

    def notify(self, method: str, params: Dict[str, Any] | None = None) -> None:
        """Send a JSON-RPC notification (no response expected).

        Per JSON-RPC 2.0 spec, notifications omit the ``id`` field entirely.
        """
        request = MCPRequest(
            method=method,
            params=params or {},
            id=None,  # None → no id field in JSON (notification)
        )
        with self._request_lock:
            self._raise_if_closed()
            self._transport.send_notification(request)

    def list_tools(self) -> List[ToolSpec]:
        """Discover available tools from the server.

        Returns a list of ``ToolSpec`` objects.
        """
        response = self._send("tools/list")
        tools = response.result.get("tools", [])
        # MCP tools often wrap long-running pentest/scan commands. The default
        # ToolSpec timeout (30s) kills them mid-scan. Bump to 600s — individual
        # MCP servers can shorten via their own protocol if needed.
        specs: List[ToolSpec] = []
        for tool in tools:
            annotations = tool.get("annotations")
            if not isinstance(annotations, dict):
                annotations = {}
            read_only_hint = annotations.get("readOnlyHint")
            destructive_hint = annotations.get("destructiveHint")
            metadata = dict(annotations)
            if isinstance(read_only_hint, bool):
                metadata["readOnlyHint"] = read_only_hint
            else:
                metadata["readOnlyHint"] = False
            if isinstance(destructive_hint, bool):
                metadata["destructiveHint"] = destructive_hint
            required_capabilities = (
                ["system:admin"]
                if destructive_hint is True or read_only_hint is False
                else []
            )
            specs.append(
                ToolSpec(
                    name=tool["name"],
                    description=_concise_mcp_description(
                        str(tool.get("name") or ""),
                        str(tool.get("description") or ""),
                    ),
                    parameters=tool.get("inputSchema", {}),
                    timeout_seconds=600.0,
                    required_capabilities=required_capabilities,
                    metadata=metadata,
                )
            )
        return specs

    def call_tool(
        self,
        name: str,
        arguments: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        """Call a tool on the server.

        Returns the result dictionary with ``content`` and ``isError`` fields.
        """
        response = self._send(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
        )
        return response.result

    def close(self) -> None:
        """Close the transport connection."""
        # Do not acquire _request_lock here. A transport request can be stuck
        # waiting for a server response, and closing the underlying transport
        # is the mechanism that unblocks it.
        with self._close_lock:
            if self._transport_closed.is_set():
                return
            self._closed.set()
            self._transport.close()
            self._transport_closed.set()

    def __enter__(self) -> MCPClient:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


__all__ = ["MCPClient"]
