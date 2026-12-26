"""Tests for ``jarvis connect`` CLI command."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

from click.testing import CliRunner

from openjarvis.cli import cli
from openjarvis.connectors.oauth import load_tokens
from openjarvis.connectors.outlook import OutlookConnector


def test_connect_list_no_connectors() -> None:
    """--list with an empty registry shows a 'no connectors' message."""
    runner = CliRunner()
    with mock.patch(
        "openjarvis.cli.connect_cmd.connect.__wrapped__"
        if hasattr(cli, "__wrapped__")
        else "openjarvis.core.registry.ConnectorRegistry.items",
        return_value=(),
    ):
        with mock.patch(
            "openjarvis.core.registry.ConnectorRegistry.items",
            return_value=(),
        ):
            result = runner.invoke(cli, ["connect", "--list"])

    assert result.exit_code == 0
    assert "No connectors registered" in result.output


def test_connect_list_with_connector(tmp_path: object) -> None:
    """--list with a connector registered shows it in the table."""
    runner = CliRunner()

    # Build a minimal mock connector class
    mock_cls = mock.MagicMock()
    mock_cls.auth_type = "filesystem"
    mock_instance = mock.MagicMock()
    mock_instance.is_connected.return_value = True
    mock_cls.return_value = mock_instance

    with mock.patch(
        "openjarvis.core.registry.ConnectorRegistry.items",
        return_value=(("obsidian", mock_cls),),
    ):
        result = runner.invoke(cli, ["connect", "--list"])

    assert result.exit_code == 0
    assert "obsidian" in result.output


def test_connect_help() -> None:
    """--help exits 0 and mentions the word 'connect'."""
    runner = CliRunner()
    result = runner.invoke(cli, ["connect", "--help"])
    assert result.exit_code == 0
    assert "connect" in result.output.lower()


def test_connect_specific_source(tmp_path: object) -> None:
    """connect --path /nonexistent obsidian shows an error gracefully."""
    runner = CliRunner()

    mock_cls = mock.MagicMock()
    mock_cls.auth_type = "filesystem"
    mock_instance = mock.MagicMock()
    # Path does not exist -> is_connected returns False
    mock_instance.is_connected.return_value = False
    mock_cls.return_value = mock_instance

    with (
        mock.patch(
            "openjarvis.core.registry.ConnectorRegistry.contains",
            return_value=True,
        ),
        mock.patch(
            "openjarvis.core.registry.ConnectorRegistry.get",
            return_value=mock_cls,
        ),
    ):
        # --path before the positional source arg (standard Click group behaviour)
        result = runner.invoke(cli, ["connect", "--path", "/nonexistent", "obsidian"])

    assert result.exit_code == 0
    # Should mention the source and give an indication something went wrong
    assert "obsidian" in result.output or "nonexistent" in result.output


def test_connect_disconnect() -> None:
    """--disconnect gmail exits 0."""
    runner = CliRunner()

    mock_cls = mock.MagicMock()
    mock_instance = mock.MagicMock()
    mock_cls.return_value = mock_instance

    with (
        mock.patch(
            "openjarvis.core.registry.ConnectorRegistry.contains",
            return_value=True,
        ),
        mock.patch(
            "openjarvis.core.registry.ConnectorRegistry.get",
            return_value=mock_cls,
        ),
    ):
        result = runner.invoke(cli, ["connect", "--disconnect", "gmail"])

    assert result.exit_code == 0
    mock_instance.disconnect.assert_called_once()


def test_connect_outlook_validates_credentials_before_reporting_success(
    tmp_path: Path,
) -> None:
    """Outlook CLI validates OAuth with IMAP before reporting success."""
    credentials_path = tmp_path / "outlook.json"
    connector = OutlookConnector(credentials_path=str(credentials_path))
    connector_cls = mock.MagicMock()
    connector_cls.auth_type = "oauth"
    connector_cls.return_value = connector
    mock_imap = mock.MagicMock()
    mock_imap.authenticate.return_value = ("OK", [])
    mock_imap.select.return_value = ("OK", [])
    mock_imap.response.return_value = ("UIDVALIDITY", [b"777"])

    with (
        mock.patch(
            "openjarvis.core.registry.ConnectorRegistry.contains",
            return_value=True,
        ),
        mock.patch(
            "openjarvis.core.registry.ConnectorRegistry.get",
            return_value=connector_cls,
        ),
        mock.patch(
            "openjarvis.connectors.oauth.get_client_credentials",
            return_value=None,
        ),
        mock.patch(
            "openjarvis.connectors.oauth.save_client_credentials"
        ) as save_client_credentials,
        mock.patch(
            "openjarvis.connectors.oauth.run_connector_oauth",
            return_value={
                "access_token": "access-token",
                "refresh_token": "refresh-token",
                "expires_in": 3600,
            },
        ) as run_oauth,
        mock.patch.object(connector, "_make_imap_client", return_value=mock_imap),
    ):
        result = CliRunner().invoke(
            cli,
            ["connect", "outlook"],
            input="user@outlook.com\nclient-id\nclient-secret\n",
        )

    assert result.exit_code == 0
    assert "authorised successfully" in result.output
    assert "client-secret" not in result.output
    save_client_credentials.assert_called_once()
    run_oauth.assert_called_once_with(
        "outlook",
        "client-id",
        "client-secret",
        persist=False,
    )
    tokens = load_tokens(str(credentials_path))
    assert tokens is not None
    assert tokens["email"] == "user@outlook.com"
    assert tokens["access_token"] == "access-token"
    assert tokens["validated"] is True


def test_connect_outlook_validation_failure_does_not_persist_credentials(
    tmp_path: Path,
) -> None:
    """Failed OAuth IMAP validation does not persist the user's tokens."""
    credentials_path = tmp_path / "outlook.json"
    connector = OutlookConnector(credentials_path=str(credentials_path))
    connector_cls = mock.MagicMock()
    connector_cls.auth_type = "oauth"
    connector_cls.return_value = connector
    mock_imap = mock.MagicMock()
    mock_imap.authenticate.return_value = ("NO", [b"Invalid credentials"])

    with (
        mock.patch(
            "openjarvis.core.registry.ConnectorRegistry.contains",
            return_value=True,
        ),
        mock.patch(
            "openjarvis.core.registry.ConnectorRegistry.get",
            return_value=connector_cls,
        ),
        mock.patch(
            "openjarvis.connectors.oauth.get_client_credentials",
            return_value=("client-id", "client-secret"),
        ),
        mock.patch(
            "openjarvis.connectors.oauth.run_connector_oauth",
            return_value={
                "access_token": "access-token",
                "refresh_token": "refresh-token",
                "expires_in": 3600,
            },
        ),
        mock.patch.object(connector, "_make_imap_client", return_value=mock_imap),
    ):
        result = CliRunner().invoke(
            cli,
            ["connect", "outlook"],
            input="user@outlook.com\n",
        )

    assert result.exit_code == 0
    assert "OAuth connection failed" in result.output
    tokens = load_tokens(str(credentials_path))
    assert tokens is None or "access_token" not in tokens
