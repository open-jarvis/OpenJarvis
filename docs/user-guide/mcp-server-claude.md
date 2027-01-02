# Use OpenJarvis Tools in Claude

`jarvis mcp-server` runs OpenJarvis as a [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server, so MCP clients can call OpenJarvis tools:

- **On the same computer** (stdio): Claude Code and the Claude desktop app.
- **Over the internet** (`--http`, with an API key): a custom connector on claude.ai, which the Claude iPhone and Android apps also use. See [Claude on your phone and claude.ai](#claude-on-your-phone-and-claudeai).

This is the reverse of [External MCP Servers](mcp-external-servers.md), where OpenJarvis is the client.

The tools work the same way they do inside `jarvis`:

- **Memory and retrieval**: `memory_store`, `memory_search`, `retrieval` and the other memory tools read and write your configured memory backend, so Claude and your local agents share what they remember.
- **Personal knowledge**: `knowledge_search`, `knowledge_sql`, `scan_chunks` and `digest_collect` read data you have connected with `jarvis connect`.
- **`llm`**: asks your local model through the configured engine (for example Ollama). Claude can hand simple work to the local model this way.
- **Security**: tool calls go through the same rate limiter, capability policy and `security.allowed_dirs` file limits as your local agents. They are identified as the agent `mcp:stdio`, over both stdio and HTTP.

## Claude Code

```bash
claude mcp add openjarvis -- jarvis mcp-server
```

If `jarvis` is not on your `PATH`, give its full path, for example `~/OpenJarvis/.venv/bin/jarvis`. To expose only some tools:

```bash
claude mcp add openjarvis -- jarvis mcp-server --tools memory_store,memory_search,knowledge_search,llm
```

Check the connection with `claude mcp list`, or run `/mcp` inside Claude Code.

## Claude desktop app

Open **Settings → Developer → Edit Config** and add OpenJarvis to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "openjarvis": {
      "command": "/Users/you/OpenJarvis/.venv/bin/jarvis",
      "args": ["mcp-server", "--exclude", "code_interpreter,repl"]
    }
  }
}
```

The desktop app does not use your shell's `PATH`, so `command` must be an absolute path. Run `which jarvis` to find it. Restart the app afterwards.

## Claude on your phone and claude.ai

Claude's mobile apps and claude.ai connect to tools from Anthropic's cloud, not from your phone. The server therefore has to be reachable from the internet, over HTTPS on port 443. Keep OpenJarvis on your computer and publish only its MCP endpoint through a tunnel. The computer has to stay on for the connector to work.

**1. Start the HTTP server on your computer.**

```bash
jarvis mcp-server --http
```

It listens on `127.0.0.1:8765` only, so nothing outside your computer can reach it directly. The first run creates an API key in `~/.openjarvis/mcp_http_key`, readable only by you. Every request must send that key, and the server answers `401` and runs nothing without it.

Over HTTP the server exposes a read-mostly set of tools by default: memory, knowledge search, calendar, digest, web search, the knowledge graph (read only) and `llm`. Tools that run code, drive a browser, send messages or write files are never served unless you name them with `--tools`. Run `jarvis mcp-server --http --list` to see the tools.

**2. Publish it over HTTPS.** Use one of these:

- **Tailscale Funnel** (recommended, free, and the address never changes). Install [Tailscale](https://tailscale.com/download) and sign in, then run:
  ```bash
  tailscale funnel --bg 8765
  ```
  It prints an address like `https://your-computer.your-tailnet.ts.net`.
- **Cloudflare quick tunnel** (good for trying it out). Install `cloudflared`, then run:
  ```bash
  jarvis tunnel --port 8765
  ```
  It prints a `https://….trycloudflare.com` address. The address changes every time you restart the tunnel, and you then have to update the connector. For a permanent address, set up a [named Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/) on your own domain.

**3. Add the connector on claude.ai.**

1. Show your key with `jarvis mcp-server --show-key`.
2. On claude.ai, open **Settings → Connectors → Add custom connector**.
3. Name it `OpenJarvis`, and set the URL to your HTTPS address followed by `/mcp`, for example `https://your-computer.your-tailnet.ts.net/mcp`.
4. Choose **API key** as the sign-in method, send it as **Authorization: Bearer**, and paste the key.

The connector then appears in the Claude iPhone and Android apps under the same account. Turn it on for a chat from the tools menu.

**Keeping it safe**

- Treat the key like a password. If it leaks, run `jarvis mcp-server --rotate-key` and update the connector. The old key stops working immediately.
- Keep `--host 127.0.0.1`, the default, and let the tunnel reach the server. Binding to another address works but prints a warning.
- Requests from web browsers that send an `Origin` header are refused, which blocks DNS-rebinding attacks. Use `--allow-origin` only if you knowingly call the server from a web page.
- If the connector does not connect, check the terminal running `jarvis mcp-server --http`. `Rejected unauthenticated request` means the key in the connector is wrong. `Refused request with Origin …` means the request carried a browser origin; you can allow that exact origin with `--allow-origin`.
- Stop the tunnel (`tailscale funnel reset`, or Ctrl+C for `jarvis tunnel`) when you don't need it.

## Options

| Option | Description |
|---|---|
| `--tools a,b,c` | Expose only these tools. The default is every available tool over stdio, and a read-mostly set over `--http`. |
| `--exclude a,b` | Hide these tools, for example `code_interpreter,repl` or `browser_navigate`. |
| `--no-engine` | Skip the inference engine. Startup is faster and the `llm` tool is hidden. |
| `-e`, `--engine` / `-m`, `--model` | The engine and model the `llm` tool uses. |
| `--list` | Print the tools that would be served, then exit. |
| `--http` | Serve over HTTP at `/mcp`, with an API key, for claude.ai and the mobile apps. |
| `--host` / `--port` | HTTP address and port. The default is `127.0.0.1:8765`. |
| `--show-key` / `--rotate-key` | Print the HTTP API key, or replace it, then exit. |
| `--allow-origin URL` | Allow requests from this browser origin. Can be given more than once. |

If no engine is reachable, the server still starts and only hides the `llm` tool.

## Notes

- Protocol messages go to stdout and everything else goes to stderr. Claude Code and the desktop app save stderr in their MCP logs, which is the first place to look if the server does not connect.
- Tools that use secrets (Gmail, Calendar and others) read them from your OpenJarvis config, so the server must run as the same user who ran `jarvis connect`.
- Some tools change things or act for you: `code_interpreter`, `repl`, `channel_send`, `memory_store`, `memory_index`, the `browser_*` tools, `queue_action` and `execute_pending_actions`. Use `--exclude` (or `--tools`) to hide any you do not want Claude to have.
