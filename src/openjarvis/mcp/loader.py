"""Shared helper for loading MCP server tools from a TOML config blob.

Used by ``cli/ask.py``, ``cli/serve.py``, ``system/builder.py`` and
``server/agent_manager_routes.py`` so each call site doesn't reimplement
the server-config → transport → client → discovered-tools pipeline.

The returned tuple of ``(tools, clients)`` is load-bearing: the caller
MUST hold a reference to ``clients`` for as long as the tools are used,
otherwise the MCP transport sessions get garbage-collected and the
underlying HTTP connections close mid-execution (see #461 adversarial
review). The recommended pattern is to stash the client list on the
agent so they share its lifetime:

    tools, mcp_clients = load_mcp_tools_from_config(config.tools.mcp)
    agent = AgentCls(tools=tools, ...)
    agent._mcp_clients = mcp_clients   # keep transports alive
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from openjarvis.core.types import ToolSpec  # noqa: F401
    from openjarvis.mcp.client import MCPClient
    from openjarvis.tools._stubs import BaseTool

logger = logging.getLogger(__name__)


def tag_mcp_tools(
    tools: list["BaseTool"],
    server_name: str,
    server_config: dict[str, Any] | None = None,
) -> list["BaseTool"]:
    """Attach server provenance metadata to external MCP tool adapters."""
    server_name = str(server_name or "").strip()
    safe_config = dict(server_config or {})
    safe_server_config = {
        key: safe_config.get(key)
        for key in (
            "name",
            "url",
            "command",
            "type",
            "server_type",
            "homeassistant",
            "ha",
            "read_only",
            "allow_mutating",
        )
        if safe_config.get(key) is not None
    }
    for tool in tools:
        try:
            spec = tool.spec
            metadata = spec.metadata
            if not isinstance(metadata, dict):
                metadata = {}
            metadata["_openjarvis_source"] = "mcp"
            metadata["_openjarvis_mcp_server"] = server_name
            metadata["_openjarvis_mcp_tool_name"] = str(spec.name or "").strip()
            metadata["_openjarvis_mcp_server_config"] = safe_server_config
            if bool(safe_server_config.get("read_only")):
                metadata.setdefault("readOnlyHint", True)
            spec.metadata = metadata
        except Exception:
            continue
    return tools


def deduplicate_mcp_tools(
    existing: list["BaseTool"],
    discovered: list["BaseTool"],
    server_name: str,
) -> list["BaseTool"]:
    """Keep the first MCP tool for each name across server catalogs."""
    seen = {
        str(tool.spec.name or "").strip()
        for tool in existing
        if getattr(tool, "spec", None) is not None
    }
    unique: list["BaseTool"] = []
    server_name = str(server_name or "").strip()
    for tool in discovered:
        name = str(getattr(getattr(tool, "spec", None), "name", "") or "").strip()
        if not name:
            continue
        if name in seen:
            logger.warning(
                "MCP tool catalog collision for '%s': kept earlier source, "
                "skipping server '%s'",
                name,
                server_name or "<unnamed>",
            )
            continue
        seen.add(name)
        unique.append(tool)
    return unique


def filter_mcp_tools_for_read_only(
    tools: list["BaseTool"],
    server_name: str,
    server_url: str = "",
    server_type: str = "",
    server_config: Any = None,
) -> list["BaseTool"]:
    """Fail closed: retain only tools the central HA policy classifies read-only."""
    try:
        from openjarvis.smart_home.policy import (
            classify_homeassistant_tool,
            is_homeassistant_tool,
            mark_homeassistant_tools,
        )

        marked = mark_homeassistant_tools(
            tools,
            server_name,
            server_url=server_url,
            server_type=server_type,
            server_config=server_config,
        )
        return [
            tool
            for tool in marked
            if is_homeassistant_tool(tool)
            and classify_homeassistant_tool(tool.spec.name) == "read"
        ]
    except Exception:
        logger.warning(
            "Could not enforce read-only MCP filtering for server '%s'",
            str(server_name or "").strip() or "<unnamed>",
        )
        return []


def load_mcp_tools_from_config(
    mcp_cfg: Any,
    *,
    allowed_names: Optional[set[str]] = None,
    config_dir: Optional[Path] = None,
) -> tuple[list["BaseTool"], list["MCPClient"]]:
    """Load tools from every server in ``mcp_cfg.servers``.

    Returns ``(tools, clients)``. ``clients`` is the list of live
    ``MCPClient`` instances — keep a reference or the transports get
    GC'd. Failures in any single server are logged and that server is
    skipped; the rest are returned as a best-effort batch.

    ``servers`` is either inline JSON or a path to a JSON file, resolved
    exactly like ``SystemBuilder`` does via
    :func:`openjarvis.core.config.resolve_mcp_servers`. Relative paths are
    resolved against ``config_dir`` — pass ``config._config_dir`` — which
    defaults to the OpenJarvis home directory.

    ``allowed_names`` is an outer filter applied after each server's
    own include/exclude filter. Pass the caller's `--tools`/`enabled`
    list to honour CLI scoping; pass ``None`` to take every tool.

    Returns ``([], [])`` when mcp is disabled or no servers are
    configured — no exception, no warning.
    """
    # ``enabled`` and ``servers`` come from openjarvis.core.config's
    # MCPConfig dataclass; accept duck-typed equivalents for tests.
    enabled = getattr(mcp_cfg, "enabled", False)
    servers_blob = getattr(mcp_cfg, "servers", None)
    if not enabled or not servers_blob:
        return [], []

    try:
        if isinstance(servers_blob, str):
            from openjarvis.core.config import resolve_mcp_servers
            from openjarvis.core.paths import get_config_dir

            server_list = resolve_mcp_servers(
                servers_blob, config_dir or get_config_dir()
            )
        else:
            server_list = servers_blob
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        logger.warning("Failed to parse MCP servers config: %s", exc)
        return [], []
    if not isinstance(server_list, list):
        logger.warning(
            "MCP servers config is not a list (got %r) — skipping MCP discovery",
            type(server_list).__name__,
        )
        return [], []

    # Imported lazily so that `openjarvis.mcp.loader` can be imported
    # cheaply from CLI startup paths without dragging in the heavy MCP
    # client stack until something actually wants to discover tools.
    from openjarvis.mcp.client import MCPClient
    from openjarvis.mcp.transport import StdioTransport, StreamableHTTPTransport
    from openjarvis.tools.mcp_adapter import MCPToolProvider

    tools: list["BaseTool"] = []
    clients: list["MCPClient"] = []

    for server_cfg in server_list:
        try:
            cfg = json.loads(server_cfg) if isinstance(server_cfg, str) else server_cfg
            name = cfg.get("name", "<unnamed>")
            url = cfg.get("url")
            token = cfg.get("token")
            command = cfg.get("command", "")
            args = cfg.get("args", [])
            env = cfg.get("env")

            if url:
                transport = StreamableHTTPTransport(url=url, token=token)
            elif command:
                if isinstance(env, dict):
                    transport = StdioTransport(
                        command=[command] + args,
                        env={str(k): str(v) for k, v in env.items()},
                    )
                else:
                    transport = StdioTransport(command=[command] + args)
            else:
                logger.warning(
                    "MCP server '%s' has neither 'url' nor 'command' — skipping",
                    name,
                )
                continue

            client = MCPClient(transport)
            try:
                client.initialize()
            except Exception:
                # Not yet in `clients`, so nothing else will ever close it
                # (and the underlying subprocess/connection pool) if we
                # don't do it here (#753).
                try:
                    client.close()
                except Exception as cleanup_exc:
                    # Cleanup is best-effort here.  Preserve the initialize()
                    # exception as the discovery failure while still making a
                    # failed cleanup visible to operators.
                    logger.warning(
                        "Failed to close MCP client for '%s' after "
                        "initialization failed: %s",
                        name,
                        cleanup_exc,
                        exc_info=True,
                    )
                raise
            clients.append(client)

            provider = MCPToolProvider(client)
            discovered = provider.discover()
            tag_mcp_tools(discovered, name, server_config=cfg)
            try:
                from openjarvis.smart_home.policy import mark_homeassistant_tools

                discovered = mark_homeassistant_tools(
                    discovered,
                    name,
                    server_url=str(url or ""),
                    server_type=str(cfg.get("type") or cfg.get("server_type") or ""),
                    server_config=cfg,
                )
            except Exception:
                logger.debug(
                    "Could not tag MCP tools for server '%s'",
                    name,
                    exc_info=True,
                )

            include_tools = set(cfg.get("include_tools", []))
            exclude_tools = set(cfg.get("exclude_tools", []))
            if include_tools:
                discovered = [t for t in discovered if t.spec.name in include_tools]
            if exclude_tools:
                discovered = [t for t in discovered if t.spec.name not in exclude_tools]
            if allowed_names and "*" not in allowed_names:
                discovered = [t for t in discovered if t.spec.name in allowed_names]
            if bool(cfg.get("read_only", False)):
                discovered = filter_mcp_tools_for_read_only(
                    discovered,
                    name,
                    server_url=str(url or ""),
                    server_type=str(
                        cfg.get("type") or cfg.get("server_type") or ""
                    ),
                    server_config=cfg,
                )

            unique_discovered = deduplicate_mcp_tools(tools, discovered, name)
            tools.extend(unique_discovered)
            logger.info(
                "Discovered %d MCP tools from server '%s'", len(discovered), name
            )
        except Exception as exc:  # per-server isolation
            logger.warning(
                "Failed to discover MCP tools from '%s': %s",
                cfg.get("name", "<unnamed>") if "cfg" in locals() else "<unparsed>",
                exc,
            )
            continue

    return tools, clients
