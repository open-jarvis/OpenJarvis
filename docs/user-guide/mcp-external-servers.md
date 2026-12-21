# External MCP Server Integration

OpenJarvis can extend agent capabilities by connecting to external [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) servers. This allows agents to use tools provided by services like Home Assistant, databases, custom APIs, or any MCP-compatible server -- without writing custom tool code.

## How It Works

When OpenJarvis starts, it reads the `[tools.mcp]` section in `config.toml`. For each configured server, it:

1. Opens a connection using the appropriate transport (Streamable HTTP or stdio).
2. Performs the MCP initialize handshake (protocol version negotiation and `initialized` notification).
3. Discovers available tools via `tools/list`.
4. Wraps each discovered tool as a standard `BaseTool` so agents can call them like any built-in tool.

If a server is unreachable or returns an error, OpenJarvis logs a warning and continues loading the remaining servers. One broken server does not prevent other tools from being available.

## Configuration

External MCP servers are configured in `config.toml` under `[tools.mcp]`. The
`servers` field accepts either inline JSON or a path to a JSON file:

```toml
[tools.mcp]
enabled = true
servers = '[{"name": "homeassistant", "url": "http://172.16.3.1:9583/private_abc123"}]'
```

For larger configurations, keep the server objects in a separate file next to
`config.toml`:

```toml
[tools.mcp]
enabled = true
servers = "mcp-servers.json"
```

```json
[
  {
    "name": "homeassistant",
    "url": "http://172.16.3.1:9583/private_abc123"
  },
  {
    "name": "database",
    "command": "db-mcp-server",
    "args": ["--db", "postgres://localhost/mydb"]
  }
]
```

Relative paths are resolved from the directory containing `config.toml` and
must remain inside that directory. Absolute paths (including paths expanded
from `~`) are also supported. A file may contain either an array of server
objects or one server object, which OpenJarvis wraps in an array.

Inline `servers` values are **JSON-encoded strings** containing an array of
server objects. Each object defines one external MCP server.

!!! note
    An inline value must be a JSON string (with single-quote TOML delimiters
    around it), not a native TOML array. A file path is a normal TOML string.

### Secure Environment Values

Keep private MCP URLs and tokens outside source-controlled JSON. Use an owner-only
environment file or process environment variables:

```bash
# ~/.openjarvis/ha-mcp.env (chmod 600)
HA_MCP_URL=http://127.0.0.1:9584/private_abc123
HA_MCP_TOKEN=replace-only-for-servers-that-require-bearer-auth
```

```json
[
  {
    "name": "homeassistant",
    "env_file": "~/.openjarvis/ha-mcp.env",
    "url_env": "HA_MCP_URL",
    "token_env": "HA_MCP_TOKEN"
  }
]
```

Process environment variables override matching values loaded from `env_file`.
Relative `env_file` paths must stay under the directory containing `config.toml`;
absolute paths are allowed. Environment files must be owner-readable only
(`chmod 600`) and smaller than 64 KiB. `${VARIABLE}` placeholders are also
supported in server fields and arrays.

## Server Config Schema

Each server object supports the following fields:

| Field            | Type           | Required | Description                                              |
|------------------|----------------|----------|----------------------------------------------------------|
| `name`           | string         | No       | Human-readable name used in log messages. Defaults to `<unnamed>`. |
| `url`            | string         | No*      | URL for Streamable HTTP transport.                       |
| `token`          | string         | No       | Bearer token sent as `Authorization: Bearer <token>` with Streamable HTTP (e.g. a Home Assistant long-lived access token). Keep a file-based `servers` config owner-readable only (`chmod 600`) when it holds tokens. |
| `command`         | string         | No*      | Command to launch a stdio-based MCP server.              |
| `args`           | list of strings| No       | Arguments passed to the stdio command.                   |
| `include_tools`  | list of strings| No       | Whitelist of tool names to import. Only these tools are loaded. |
| `exclude_tools`  | list of strings| No       | Blacklist of tool names to skip. All other tools are loaded. |
| `read_only`      | bool           | No       | For a Home Assistant server, import only tools classified by the central policy as read-only. |
| `allow_mutating` | bool           | No       | Explicitly authorize unknown external MCP mutation tools. Defaults to false; unknown mutations fail closed. |
| `env_file`       | string         | No       | Owner-only environment file (JSON config directory or absolute path). |
| `url_env`        | string         | No       | Name of an environment variable containing the Streamable HTTP URL. |
| `token_env`      | string         | No       | Name of an environment variable containing the bearer token. |
| `command_env`    | string         | No       | Name of an environment variable containing the stdio command. |
| `env`            | object         | No       | Environment variables passed only to a stdio MCP subprocess. |

*Either `url` or `command` must be provided. If neither is set, the server is skipped with a warning.

When both `include_tools` and `exclude_tools` are specified, the whitelist is applied first, then the blacklist filters the result.

## Examples

### Home Assistant via Streamable HTTP

Connect to the [HA-MCP](https://github.com/homeassistant-ai/ha-mcp) Home Assistant add-on:

```toml
[tools.mcp]
enabled = true
servers = '[{"name": "homeassistant", "url": "http://172.16.3.1:9583/private_abc123"}]'
```

This discovers all HA tools (entity control, automations, history, etc.) and makes them available to agents.

For a read-only first deployment, set `read_only = true` when the server is
the Home Assistant built-in MCP endpoint or HA-MCP:

```toml
[tools.mcp]
enabled = true
servers = '[{"name":"homeassistant","url":"http://127.0.0.1:8123/api/mcp","read_only":true}]'
```

Read-only mode is enforced by OpenJarvis's central Home Assistant policy, not
by the model. It imports only Home Assistant tools classified as read-only;
write, delete, automation, backup and configuration tools are not loaded.

### Stdio Server

Launch a local MCP server as a subprocess:

```toml
[tools.mcp]
enabled = true
servers = '[{"name": "myserver", "command": "python", "args": ["-m", "my_mcp_server"]}]'
```

OpenJarvis starts the process automatically, communicates via JSON-RPC over stdin/stdout, and terminates it on shutdown.

### Multiple Servers

```toml
[tools.mcp]
enabled = true
servers = '[{"name": "homeassistant", "url": "http://172.16.3.1:9583/private_abc123"}, {"name": "database", "command": "db-mcp-server", "args": ["--db", "postgres://localhost/mydb"]}]'
```

### Tool Filtering

When a server exposes many tools but you only need a few, use `include_tools` to whitelist:

```toml
[tools.mcp]
enabled = true
servers = '[{"name": "ha", "url": "http://172.16.3.1:9583/private_abc123", "include_tools": ["hassTurnOn", "hassTurnOff", "hassGetState"]}]'
```

To load everything except specific tools, use `exclude_tools`:

```toml
[tools.mcp]
enabled = true
servers = '[{"name": "ha", "url": "http://172.16.3.1:9583/private_abc123", "exclude_tools": ["hassCreateBackup", "hassDeleteBackup"]}]'
```

Tool names must match what the server reports. Home Assistant's built-in MCP
Server integration (`https://<host>/api/mcp`) prefixes them with their domain,
e.g. `homeassistant__GetLiveContext` or `intent__HassTurnOn`.

!!! note
    `jarvis ask`, `jarvis serve` and `jarvis chat` also apply the agent's tool
    list (`--tools`, otherwise `[tools] enabled` / `[agent] tools`) to MCP
    tools. If you set such a list, add the MCP tool names you want to it;
    leave it unset to load every tool that passes the per-server filters.
    MCP tools are only offered to agents that use tools (e.g. `native_react`,
    `orchestrator`), not to `simple`.

## Transport Types

### Streamable HTTP

Used when the `url` field is set. The transport sends JSON-RPC requests as HTTP POST to the given URL using `httpx`. It tracks the `Mcp-Session-Id` header across requests as required by the MCP Streamable HTTP specification.

**When to use:** Remote MCP servers, services running as HTTP endpoints (e.g., Home Assistant MCP add-on, cloud-hosted MCP servers).

**Connection parameters:**

- Connect timeout: 10 seconds
- Request timeout: 60 seconds

### Stdio

Used when the `command` field is set. OpenJarvis spawns the command as a subprocess and communicates via JSON-RPC lines on stdin/stdout.

**When to use:** Local MCP servers distributed as CLI tools, development/testing, servers that require filesystem access on the same machine.

!!! info "SSETransport alias"
    `SSETransport` is provided as a backward-compatible alias for `StreamableHTTPTransport`. Both refer to the same implementation.

## Error Handling

OpenJarvis handles MCP server failures gracefully:

- **Server unreachable:** A warning is logged and the server is skipped. All other servers and built-in tools continue to load normally.
- **Timeout:** HTTP requests time out after 60 seconds. The server is skipped with a warning.
- **Invalid config:** If the `servers` JSON is malformed or a server entry has neither `url` nor `command`, a warning is logged and that entry is skipped.
- **Tool discovery failure:** If `tools/list` fails on a server, the error is caught and the server is skipped.
- **Runtime tool call failure:** If a tool call to an external MCP server fails at runtime, it returns a `ToolResult` with `success=False` and the error message.

No single server failure causes OpenJarvis to crash or prevents other tools from working.

## Troubleshooting

### Server not discovered

1. Check that `[tools.mcp]` has `enabled = true`.
2. Verify the inline `servers` JSON is valid, or that the configured JSON file
   exists and is readable. A common mistake is using TOML arrays instead of a
   JSON string.
3. Check the OpenJarvis logs for warnings like `Failed to discover external MCP tools`.

### Connection refused / timeout

1. Verify the server is running and reachable from the OpenJarvis host: `curl -v http://host:port/`.
2. Check firewall rules between the OpenJarvis container and the MCP server.
3. For Docker deployments, ensure both containers are on the same network or use host IPs.

### Tools not appearing

1. Run with debug logging to see which tools were discovered.
2. Check if `include_tools` or `exclude_tools` filters are too restrictive.
3. Verify the MCP server actually exposes tools via `tools/list` (some servers only expose resources or prompts).

### Stdio server crashes immediately

1. Test the command manually: `python -m my_mcp_server` should start and wait for input on stdin.
2. Check stderr output in the OpenJarvis logs for error messages from the subprocess.
3. Ensure all dependencies for the MCP server are installed in the same environment.
