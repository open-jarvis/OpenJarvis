"""``jarvis mcp-server`` — serve OpenJarvis tools to MCP clients."""

from __future__ import annotations

import click


def _split(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


@click.command("mcp-server")
@click.option(
    "--tools",
    "include",
    default="",
    help=(
        "Comma-separated tools to expose. Default: all available over stdio; "
        "a read-mostly set over --http."
    ),
)
@click.option(
    "--exclude",
    default="",
    help="Comma-separated tools to hide, e.g. code_interpreter,repl.",
)
@click.option(
    "--no-engine",
    is_flag=True,
    help="Skip the inference engine; hides the llm tool and starts faster.",
)
@click.option("-e", "--engine", "engine_key", default=None, help="Engine backend.")
@click.option("-m", "--model", default=None, help="Model for the llm tool.")
@click.option("--list", "list_only", is_flag=True, help="Print the tools and exit.")
@click.option(
    "--http",
    "use_http",
    is_flag=True,
    help="Serve over HTTP with an API key (for claude.ai and the Claude apps).",
)
@click.option(
    "--host",
    default="127.0.0.1",
    show_default=True,
    help="HTTP address to listen on. Keep 127.0.0.1 behind a tunnel.",
)
@click.option("--port", default=8765, show_default=True, help="HTTP port.")
@click.option(
    "--allow-origin",
    "allowed_origins",
    multiple=True,
    help="Browser Origin allowed to call the HTTP server (repeatable).",
)
@click.option("--show-key", is_flag=True, help="Print the HTTP API key and exit.")
@click.option(
    "--rotate-key",
    is_flag=True,
    help="Replace the HTTP API key, print the new one and exit.",
)
def mcp_server(
    include: str,
    exclude: str,
    no_engine: bool,
    engine_key: str | None,
    model: str | None,
    list_only: bool,
    use_http: bool,
    host: str,
    port: int,
    allowed_origins: tuple[str, ...],
    show_key: bool,
    rotate_key: bool,
) -> None:
    """Serve OpenJarvis tools over MCP, for Claude and other clients.

    \b
    On this computer (stdio):
      Claude Code:  claude mcp add openjarvis -- jarvis mcp-server
      Claude desktop app: add "jarvis" with args ["mcp-server"] to
      claude_desktop_config.json
    \b
    From claude.ai and the Claude iPhone/Android apps (HTTP):
      jarvis mcp-server --http        then expose port 8765 over HTTPS
      (for example: tailscale funnel 8765) and add
      https://<your address>/mcp as a custom connector, signing in with
      "API key" and the key from: jarvis mcp-server --show-key
    """
    import sys

    from openjarvis.mcp import http as mcp_http

    if show_key or rotate_key:
        path = mcp_http.key_path()
        if rotate_key:
            key = mcp_http.rotate_key(path)
            click.echo(
                "New key saved. Update it in your Claude connector; "
                "the old key no longer works.",
                err=True,
            )
        else:
            key, created = mcp_http.load_or_create_key(path)
            if created:
                click.echo(f"Created a new key in {path}.", err=True)
        click.echo(key)
        return

    from openjarvis.mcp.stdio import build_server, serve_stdio

    included = _split(include) or None
    if use_http and included is None:
        included = list(mcp_http.SAFE_REMOTE_TOOLS)

    server = build_server(
        include=included,
        exclude=_split(exclude),
        use_engine=not no_engine,
        engine_key=engine_key,
        model=model,
    )
    names = [tool.spec.name for tool in server.get_tools()]

    if list_only:
        for tool in server.get_tools():
            first_line = (tool.spec.description or "").strip().splitlines()
            click.echo(f"{tool.spec.name:20} {first_line[0] if first_line else ''}")
        return

    if not use_http:
        click.echo(
            f"OpenJarvis MCP server ready ({len(names)} tools) on stdio.", err=True
        )
        serve_stdio(server, sys.stdin, sys.stdout)
        return

    key, created = mcp_http.load_or_create_key()
    click.echo(
        f"OpenJarvis MCP server on http://{host}:{port}{mcp_http.MCP_PATH}\n"
        f"Tools ({len(names)}): {', '.join(names)}\n"
        + (
            f"Created an API key in {mcp_http.key_path()}; "
            "show it with: jarvis mcp-server --show-key\n"
            if created
            else "API key: jarvis mcp-server --show-key\n"
        )
        + "Expose this port over HTTPS (e.g. tailscale funnel "
        f"{port}) and add https://<address>{mcp_http.MCP_PATH} as a "
        "custom connector in claude.ai. Press Ctrl+C to stop.",
        err=True,
    )
    try:
        mcp_http.serve_http(
            server,
            key,
            host=host,
            port=port,
            allowed_origins=allowed_origins,
        )
    except KeyboardInterrupt:
        click.echo("\nStopped.", err=True)
    except OSError as exc:
        raise click.ClickException(f"Could not listen on {host}:{port}: {exc}")
