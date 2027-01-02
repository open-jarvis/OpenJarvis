"""Run the OpenJarvis MCP server over stdio.

MCP clients such as the Claude desktop app and Claude Code start a local
server as a subprocess and exchange newline-delimited JSON-RPC 2.0 messages
over its stdin and stdout. This module wires an :class:`MCPServer` to that
transport:

- stdout carries protocol messages only. Anything else written to
  ``sys.stdout`` while the server runs (stray prints from tools or
  libraries) is sent to stderr, which clients treat as a log.
- Notifications (messages without an ``id``) never get a response.
- ``ping`` is answered here; every other method goes to ``MCPServer``.
- The protocol version the client asks for is echoed back when this server
  supports it, so older clients keep working.
"""

from __future__ import annotations

import contextlib
import json
import logging
import sys
from typing import Any, Dict, Iterable, List, Optional, TextIO

from openjarvis.mcp.protocol import (
    INTERNAL_ERROR,
    INVALID_REQUEST,
    PARSE_ERROR,
    MCPRequest,
    MCPResponse,
)
from openjarvis.mcp.server import MCPServer

logger = logging.getLogger(__name__)

SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)


def _error(id_: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def handle_message(server: MCPServer, raw: str) -> Optional[Dict[str, Any]]:
    """Handle one JSON-RPC message and return the response, or ``None``.

    ``None`` means nothing should be written (a notification, or a response
    sent to us by the client).
    """
    try:
        msg = json.loads(raw)
    except json.JSONDecodeError as exc:
        return _error(None, PARSE_ERROR, f"Parse error: {exc}")

    if not isinstance(msg, dict):
        # JSON-RPC batches were removed from MCP in 2025-06-18.
        return _error(None, INVALID_REQUEST, "Expected a single JSON-RPC object")

    is_notification = "id" not in msg
    id_ = msg.get("id")
    method = msg.get("method")

    if not isinstance(method, str):
        if is_notification or "result" in msg or "error" in msg:
            return None  # a client response or malformed notification
        return _error(id_, INVALID_REQUEST, "Missing method")

    if is_notification:
        # notifications/initialized, notifications/cancelled, ... need no reply.
        logger.debug("Notification received: %s", method)
        return None

    if method == "ping":
        return {"jsonrpc": "2.0", "id": id_, "result": {}}

    params = msg.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _error(id_, INVALID_REQUEST, "params must be an object")

    try:
        response: MCPResponse = server.handle(
            MCPRequest(method=method, params=params, id=id_)
        )
    except Exception as exc:  # MCPServer already guards tool calls
        logger.exception("Unhandled error in %s", method)
        return _error(id_, INTERNAL_ERROR, f"Internal error: {exc}")

    out = json.loads(response.to_json())
    out["id"] = id_

    if method == "initialize" and isinstance(out.get("result"), dict):
        requested = params.get("protocolVersion")
        if requested in SUPPORTED_PROTOCOL_VERSIONS:
            out["result"]["protocolVersion"] = requested
        # This server never sends notifications/tools/list_changed.
        out["result"]["capabilities"] = {"tools": {"listChanged": False}}
    return out


def serve_stdio(
    server: MCPServer,
    stdin: Optional[Iterable[str]] = None,
    stdout: Optional[TextIO] = None,
) -> None:
    """Serve *server* until *stdin* closes."""
    stdin = stdin if stdin is not None else sys.stdin
    out = stdout if stdout is not None else sys.stdout

    # Keep stray prints off the protocol stream.
    with contextlib.redirect_stdout(sys.stderr):
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            response = handle_message(server, line)
            if response is None:
                continue
            out.write(json.dumps(response, ensure_ascii=False) + "\n")
            out.flush()


def build_server(
    *,
    include: Optional[List[str]] = None,
    exclude: Optional[List[str]] = None,
    use_engine: bool = True,
    engine_key: Optional[str] = None,
    model: Optional[str] = None,
) -> MCPServer:
    """Build an ``MCPServer`` from the user's OpenJarvis config.

    Tools get the same dependencies they get inside ``jarvis``: the memory
    backend for ``memory_*`` and ``retrieval``, the inference engine and
    model for ``llm``, the configured channel for ``channel_*``, and the
    security profile's capability policy, rate limiter and allowed
    directories. Without a reachable engine the server still starts; only
    the ``llm`` tool is then unavailable.
    """
    from openjarvis.core.config import load_config
    from openjarvis.core.events import get_event_bus
    from openjarvis.security import setup_security
    from openjarvis.system.builder import SystemBuilder
    from openjarvis.tools._paths import validate_allowed_dirs

    config = load_config()
    bus = get_event_bus()
    builder = SystemBuilder(config)
    if engine_key:
        builder.engine(engine_key)
    if model:
        builder.model(model)

    engine = None
    resolved_model = model or ""
    if use_engine:
        try:
            engine, _ = builder._resolve_engine(config)
            resolved_model = builder._resolve_model(config, engine)
        except Exception as exc:
            logger.warning("No inference engine; the llm tool is disabled: %s", exc)

    sec = setup_security(config, engine, bus)
    memory_backend = builder._resolve_memory(config)
    channel_backend = builder._resolve_channel(config, bus)

    discovered = MCPServer(
        allowed_dirs=validate_allowed_dirs(config.security.allowed_dirs),
    ).get_tools()

    wanted = set(include) if include else None
    unwanted = set(exclude or [])
    if engine is None:
        unwanted.add("llm")
    if wanted:
        unknown = wanted - {t.spec.name for t in discovered}
        if unknown:
            logger.warning("Unknown tools ignored: %s", ", ".join(sorted(unknown)))

    tools = []
    for tool in discovered:
        name = tool.spec.name
        if (wanted is not None and name not in wanted) or name in unwanted:
            continue
        SystemBuilder._inject_tool_deps(
            tool, sec.engine, resolved_model, memory_backend, channel_backend
        )
        tools.append(tool)

    logger.info(
        "Serving %d tools: %s", len(tools), ", ".join(t.spec.name for t in tools)
    )
    return MCPServer(
        tools,
        bus=bus,
        capability_policy=sec.capability_policy,
        rate_limiter=sec.rate_limiter,
        agent_id="mcp:stdio",
    )


__all__ = [
    "SUPPORTED_PROTOCOL_VERSIONS",
    "build_server",
    "handle_message",
    "serve_stdio",
]
