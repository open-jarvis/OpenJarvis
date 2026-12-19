"""CLI commands for API key management."""

from __future__ import annotations

import os
import stat

import click
import tomlkit

from openjarvis.core.config import load_config
from openjarvis.core.paths import get_config_dir, get_config_path
from openjarvis.security.file_utils import secure_write_text
from openjarvis.server.auth_middleware import generate_api_key


@click.group("auth")
def auth() -> None:
    """Manage API authentication keys."""


@auth.command("create-key")
def create_key() -> None:
    """Generate a new API key and store it in config."""
    key = generate_api_key()
    config_path = get_config_path()

    # Ensure config directory exists
    get_config_dir().mkdir(parents=True, exist_ok=True)

    # Parse TOML structurally so single/double quotes and formatting cannot
    # leave a key unchanged while the CLI reports success.
    if config_path.exists():
        content = config_path.read_text(encoding="utf-8")
        try:
            document = tomlkit.parse(content)
        except Exception as exc:
            raise click.ClickException(
                f"Could not parse config TOML: {type(exc).__name__}"
            ) from exc
    else:
        document = tomlkit.document()

    server = document.get("server")
    if server is None:
        server = tomlkit.table()
        document["server"] = server
    auth_section = server.get("auth")
    if auth_section is None:
        auth_section = tomlkit.table()
        server["auth"] = auth_section
    auth_section["api_key"] = key
    content = tomlkit.dumps(document)

    secure_write_text(config_path, content, mode=stat.S_IRUSR | stat.S_IWUSR)
    load_config.cache_clear()

    click.echo(f"API key generated: {key}")
    click.echo(f"Stored in: {config_path}")
    click.echo("File permissions set to 0600 (user-only read/write).")
    env_key = str(os.environ.get("OPENJARVIS_API_KEY", "") or "").strip()
    if env_key:
        click.echo(
            "WARNING: OPENJARVIS_API_KEY is set and overrides the config key "
            "for a running or newly started process. The environment key must "
            "be changed or cleared explicitly."
        )
    click.echo("Restart Jarvis before the running process will use this key.")


@auth.command("revoke-key")
def revoke_key() -> None:
    """Revoke the current API key."""
    env_key = str(os.environ.get("OPENJARVIS_API_KEY", "") or "").strip()
    config_path = get_config_path()
    if not config_path.exists():
        click.echo("No config file found.")
        if env_key:
            click.echo(
                "WARNING: OPENJARVIS_API_KEY is still set and overrides config. "
                "The active server will keep accepting that environment key "
                "until it is cleared and the server is restarted."
            )
        click.echo(
            "No config key was changed. Restart or reload Jarvis only if you "
            "changed OPENJARVIS_API_KEY."
        )
        return

    content = config_path.read_text(encoding="utf-8")
    try:
        document = tomlkit.parse(content)
    except Exception as exc:
        raise click.ClickException(
            f"Could not parse config TOML: {type(exc).__name__}"
        ) from exc

    server = document.get("server")
    auth_section = server.get("auth") if server is not None else None
    if auth_section is None or "api_key" not in auth_section:
        click.echo("No API key found in config.")
        if env_key:
            click.echo(
                "WARNING: OPENJARVIS_API_KEY is still set and overrides config. "
                "The active server will keep accepting that environment key "
                "until it is cleared and the server is restarted."
            )
        click.echo(
            "No config key was changed. Restart or reload Jarvis only if you "
            "changed OPENJARVIS_API_KEY."
        )
        return
    auth_section["api_key"] = ""
    content = tomlkit.dumps(document)
    secure_write_text(config_path, content, mode=stat.S_IRUSR | stat.S_IWUSR)
    load_config.cache_clear()
    env_key = str(os.environ.get("OPENJARVIS_API_KEY", "") or "").strip()
    click.echo(
        "Configured API key revoked. A running server does not reload config "
        "automatically."
    )
    if env_key:
        click.echo(
            "WARNING: OPENJARVIS_API_KEY is still set and overrides config. "
            "The active server will keep accepting that environment key "
            "until it is cleared and the server is restarted."
        )
    click.echo(
        "Restart or reload Jarvis for revoke/rotation to apply to the active process."
    )
