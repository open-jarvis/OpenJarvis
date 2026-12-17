# Use OpenJarvis Tools in Claude

`jarvis mcp-server` runs OpenJarvis as a [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server over stdio. Any MCP client can then call OpenJarvis tools: Claude Code, the Claude desktop app, or another agent.

This is the reverse of [External MCP Servers](mcp-external-servers.md), where OpenJarvis is the client.

The tools work the same way they do inside `jarvis`:

- **Memory and retrieval**: `memory_store`, `memory_search`, `retrieval` and the other memory tools read and write your configured memory backend, so Claude and your local agents share what they remember.
- **Personal knowledge**: `knowledge_search`, `knowledge_sql`, `scan_chunks` and `digest_collect` read data you have connected with `jarvis connect`.
- **`llm`**: asks your local model through the configured engine (for example Ollama). Claude can hand simple work to the local model this way.
- **Security**: tool calls go through the same rate limiter, capability policy and `security.allowed_dirs` file limits as your local agents. They are identified as the agent `mcp:stdio`.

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

## Options

| Option | Description |
|---|---|
| `--tools a,b,c` | Expose only these tools. The default is every available tool. |
| `--exclude a,b` | Hide these tools, for example `code_interpreter,repl` or `browser_navigate`. |
| `--no-engine` | Skip the inference engine. Startup is faster and the `llm` tool is hidden. |
| `-e`, `--engine` / `-m`, `--model` | The engine and model the `llm` tool uses. |
| `--list` | Print the tools that would be served, then exit. |

If no engine is reachable, the server still starts and only hides the `llm` tool.

## Notes

- Protocol messages go to stdout and everything else goes to stderr. Claude Code and the desktop app save stderr in their MCP logs, which is the first place to look if the server does not connect.
- Tools that use secrets (Gmail, Calendar and others) read them from your OpenJarvis config, so the server must run as the same user who ran `jarvis connect`.
- Some tools change things or act for you: `code_interpreter`, `repl`, `channel_send`, `memory_store`, `memory_index`, the `browser_*` tools, `queue_action` and `execute_pending_actions`. Use `--exclude` (or `--tools`) to hide any you do not want Claude to have.
