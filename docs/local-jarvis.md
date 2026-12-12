# Jarvis Local Operation

## Active layout

- API server: `127.0.0.1:8000`
- Ollama system service: `127.0.0.1:11434`
- Home Assistant: container, host networking, `127.0.0.1:8123`
- Home Assistant MCP: private local endpoint
- Default model: `qwen3.5:4b`
- Complex-model fallback: `qwen3.5:9b`
- Legacy model: `qwen2.5:3b` remains installed but is not the default
- User config: `~/.openjarvis/config.toml`
- MCP config: `~/.openjarvis/mcp-servers.json`
- HA MCP environment: `~/.openjarvis/ha-mcp.env`, mode `600`
- Memory database: `~/.openjarvis/memory.db`
- Sessions database: `~/.openjarvis/sessions.db`
- Traces database: `~/.openjarvis/traces.db`

## Model routing

- Short, ordinary, and urgent requests prefer `qwen3.5:4b`.
- Code, math, reasoning, and high-complexity requests prefer `qwen3.5:9b`.
- Ollama requests use `think=false` and a default context window of `8192`.
- The 9B model is not enabled as a permanent default.

## Benchmark result

CPU and Vulkan iGPU were tested with identical prompts and generation settings:

| Model | CPU avg TPS | Vulkan iGPU avg TPS |
|---|---:|---:|
| qwen2.5:3b | 18.01 | 14.37 |
| qwen3.5:4b | 11.27 | 9.62 |
| qwen3.5:9b | 6.35 | 4.86 |

Ollama recognizes the Intel Iris Xe through Vulkan, but CPU inference was faster
and consumed less load latency in the benchmark. Vulkan acceleration is therefore
not enabled permanently.

## Home Assistant

The Home Assistant MCP server is discovered at startup and provides read/write
proxies through OpenJarvis. Read-only state queries are resolved deterministically
for explicit entity IDs. Reversible, explicit `light.*` and `switch.*` commands
also use a deterministic guard.

Sensitive operations are not direct:

- locks
- alarm control and disarming
- backup and restore
- deletion
- automation/config changes

These require a separate approval flow before execution.

## Memory and sessions

The SQLite memory backend includes a native-Fallback implementation and works
without the optional Rust extension. Sessions use `~/.openjarvis/sessions.db`
and have a 168-hour retention setting in the active config.

## WhatsApp

The OpenJarvis WhatsApp channel is intentionally disabled until the user selects
one of:

- WhatsApp Cloud API
- an approved third-party integration
- a personal-account Baileys setup

Baileys or a personal account must not be enabled without an explicit user
decision and sender allowlist.

The existing Home Assistant `pingwa` integration remains unchanged.

## Remote access

- Tailscale is active.
- Tailscale Serve exposes Home Assistant only within the tailnet.
- Ollama and Jarvis remain bound to `127.0.0.1`.
- SSH remains available.
- No Funnel or public Internet route is configured for Ollama or Jarvis.

## API authentication

The Jarvis API is protected by `OPENJARVIS_API_KEY` or `[server.auth].api_key`.
The active key is stored in `~/.openjarvis/config.toml` with mode `600`.
`/health` remains available without credentials; `/v1/*`, `/api/*`, metrics,
and API documentation require `Authorization: Bearer <key>` while a key exists.

Any Home Assistant `rest_command` that calls Jarvis must add the same
authorization secret and use `qwen3.5:4b` for normal chat calls. Restoring a
pre-API-key `rest_command` configuration will return HTTP 401 from Jarvis.

## Recovery

The implementation backup is in:

`~/.copilot/session-state/303a3212-a246-4130-9320-24c779f290ba/files/pre-implementation-backup/`

Restore the active config:

```bash
cp -p pre-implementation-backup/openjarvis-user/config.toml ~/.openjarvis/config.toml
systemctl --user daemon-reload
systemctl --user restart openjarvis-local.service
```

Restore the user service unit:

```bash
cp -p pre-implementation-backup/systemd-user/openjarvis-local.service \
  ~/.config/systemd/user/openjarvis-local.service
systemctl --user daemon-reload
systemctl --user restart openjarvis-local.service
```

Restore project tracked changes:

```bash
cd /home/doron/OpenJarvis
git apply --reverse pre-implementation-backup/tracked.diff
tar -xzf pre-implementation-backup/untracked.tar.gz
```
