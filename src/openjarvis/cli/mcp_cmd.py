"""``jarvis mcp-server`` — serve OpenJarvis tools to MCP clients over stdio."""

from __future__ import annotations

import click


def _split(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


@click.command("mcp-server")
@click.option(
    "--tools",
    "include",
    default="",
    help="Comma-separated tools to expose (default: all available).",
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
def mcp_server(
    include: str,
    exclude: str,
    no_engine: bool,
    engine_key: str | None,
    model: str | None,
    list_only: bool,
) -> None:
    """Serve OpenJarvis tools over MCP stdio, for Claude and other clients.

    \b
    Claude Code:
      claude mcp add openjarvis -- jarvis mcp-server
    Claude desktop app (claude_desktop_config.json):
      "mcpServers": {"openjarvis": {"command": "/path/to/jarvis",
                                    "args": ["mcp-server"]}}
    """
    import sys

    from openjarvis.mcp.stdio import build_server, serve_stdio

    server = build_server(
        include=_split(include) or None,
        exclude=_split(exclude),
        use_engine=not no_engine,
        engine_key=engine_key,
        model=model,
    )

    if list_only:
        for tool in server.get_tools():
            first_line = (tool.spec.description or "").strip().splitlines()
            click.echo(
                f"{tool.spec.name:20} {first_line[0] if first_line else ''}",
                err=True,
            )
        return

    click.echo(
        f"OpenJarvis MCP server ready ({len(server.get_tools())} tools) on stdio.",
        err=True,
    )
    serve_stdio(server, sys.stdin, sys.stdout)
