"""Tests for OutlookConnector — Microsoft OAuth over IMAP XOAUTH2."""

from __future__ import annotations

import base64
import json
import time
from imaplib import IMAP4
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from openjarvis.connectors.oauth import load_tokens, save_tokens
from openjarvis.connectors.outlook import OutlookConnector
from openjarvis.core.registry import ConnectorRegistry


def _authenticated_imap() -> MagicMock:
    imap = MagicMock()
    imap.authenticate.return_value = ("OK", [])
    imap.select.return_value = ("OK", [])
    imap.response.return_value = ("UIDVALIDITY", [b"777"])
    return imap


def _oauth_response(email_address: str = "") -> dict[str, object]:
    response: dict[str, object] = {
        "access_token": "access-token",
        "refresh_token": "refresh-token",
        "expires_in": 3600,
        "token_type": "Bearer",
    }
    if email_address:
        claims = (
            base64.urlsafe_b64encode(
                json.dumps({"preferred_username": email_address}).encode()
            )
            .decode()
            .rstrip("=")
        )
        response["id_token"] = f"header.{claims}.signature"
    return response


def test_outlook_registered() -> None:
    ConnectorRegistry.register_value("outlook", OutlookConnector)
    assert ConnectorRegistry.contains("outlook")
    cls = ConnectorRegistry.get("outlook")
    assert cls.connector_id == "outlook"
    assert cls.display_name == "Outlook / Microsoft 365"


def test_outlook_uses_correct_imap_host() -> None:
    conn = OutlookConnector()
    assert conn._imap_host == "outlook.office365.com"


def test_outlook_auth_url() -> None:
    conn = OutlookConnector()
    assert "entra.microsoft.com" in conn.auth_url()


def test_outlook_rejects_app_password_authentication(tmp_path: Path) -> None:
    conn = OutlookConnector(credentials_path=str(tmp_path / "outlook.json"))
    with pytest.raises(ValueError, match="OAuth 2.0"):
        conn.connect_with_credentials("user@outlook.com", "app-password")
    with pytest.raises(ValueError, match="OAuth 2.0"):
        conn.handle_callback("user@outlook.com:app-password")


def test_outlook_oauth_validates_and_persists_credentials(tmp_path: Path) -> None:
    credentials_path = str(tmp_path / "outlook.json")
    conn = OutlookConnector(credentials_path=credentials_path)
    mock_imap = _authenticated_imap()

    with patch.object(conn, "_make_imap_client", return_value=mock_imap):
        conn.connect_with_oauth_tokens(
            _oauth_response(),
            "client-id",
            "client-secret",
            email_address="user@outlook.com",
        )

    tokens = load_tokens(credentials_path)
    assert tokens is not None
    assert tokens["email"] == "user@outlook.com"
    assert tokens["access_token"] == "access-token"
    assert tokens["refresh_token"] == "refresh-token"
    assert tokens["validated"] is True
    assert conn.is_connected() is True
    assert mock_imap.authenticate.call_args.args[0] == "XOAUTH2"
    assert mock_imap.authenticate.call_args.args[1](b"") == (
        b"user=user@outlook.com\x01auth=Bearer access-token\x01\x01"
    )


def test_outlook_oauth_uses_identity_from_microsoft_token(
    tmp_path: Path,
) -> None:
    conn = OutlookConnector(credentials_path=str(tmp_path / "outlook.json"))
    with patch.object(conn, "_make_imap_client", return_value=_authenticated_imap()):
        conn.connect_with_oauth_tokens(
            _oauth_response("user@outlook.com"),
            "client-id",
            "client-secret",
        )

    tokens = load_tokens(conn._credentials_path)
    assert tokens is not None
    assert tokens["email"] == "user@outlook.com"


def test_outlook_oauth_failure_does_not_persist_user_tokens(tmp_path: Path) -> None:
    credentials_path = str(tmp_path / "outlook.json")
    conn = OutlookConnector(credentials_path=credentials_path)
    mock_imap = _authenticated_imap()
    mock_imap.authenticate.return_value = ("NO", [b"Invalid token"])

    with (
        patch.object(conn, "_make_imap_client", return_value=mock_imap),
        pytest.raises(IMAP4.error, match="IMAP OAuth authentication rejected"),
    ):
        conn.connect_with_oauth_tokens(
            _oauth_response(),
            "client-id",
            "client-secret",
            email_address="user@outlook.com",
        )

    assert load_tokens(credentials_path) is None


def test_outlook_refreshes_expired_access_token(tmp_path: Path) -> None:
    credentials_path = str(tmp_path / "outlook.json")
    conn = OutlookConnector(credentials_path=credentials_path)
    mock_imap = _authenticated_imap()
    with patch.object(conn, "_make_imap_client", return_value=mock_imap):
        conn.connect_with_oauth_tokens(
            _oauth_response(),
            "client-id",
            "client-secret",
            email_address="user@outlook.com",
        )

    tokens = load_tokens(credentials_path)
    assert tokens is not None
    tokens["expires_at"] = time.time() - 1
    save_tokens(credentials_path, tokens)

    response = MagicMock()
    response.json.return_value = {
        "access_token": "refreshed-access-token",
        "refresh_token": "refreshed-refresh-token",
        "expires_in": 3600,
    }
    mock_imap = _authenticated_imap()
    with (
        patch("httpx.post", return_value=response) as post,
        patch.object(conn, "_make_imap_client", return_value=mock_imap),
    ):
        conn._open_imap()

    post.assert_called_once()
    assert mock_imap.authenticate.call_args.args[1](b"") == (
        b"user=user@outlook.com\x01auth=Bearer refreshed-access-token\x01\x01"
    )
    refreshed = load_tokens(credentials_path)
    assert refreshed is not None
    assert refreshed["refresh_token"] == "refreshed-refresh-token"


def test_outlook_sync_source_is_outlook(tmp_path: Path) -> None:
    conn = OutlookConnector(credentials_path=str(tmp_path / "outlook.json"))
    mock_imap = _authenticated_imap()
    mock_imap.uid.side_effect = [
        ("OK", [b"1"]),
        (
            "OK",
            [
                (
                    b"1",
                    b"From: sender@test.com\r\n"
                    b"To: user@outlook.com\r\n"
                    b"Subject: Test Email\r\n"
                    b"Date: Mon, 01 Jan 2024 00:00:00 +0000\r\n"
                    b"Message-ID: <test123@test.com>\r\n"
                    b"\r\n"
                    b"Hello from Outlook test",
                )
            ],
        ),
    ]
    mock_imap.logout.return_value = ("OK", [])

    with patch.object(conn, "_make_imap_client", return_value=mock_imap):
        conn.connect_with_oauth_tokens(
            _oauth_response(),
            "client-id",
            "client-secret",
            email_address="user@outlook.com",
        )
        docs = list(conn.sync())

    assert len(docs) == 1
    assert docs[0].source == "outlook"
    assert docs[0].doc_id.startswith("outlook:")
    assert docs[0].title == "Test Email"
    assert mock_imap.uid.call_args_list[0].args == ("SEARCH", None, "ALL")
    assert mock_imap.uid.call_args_list[1].args == ("FETCH", b"1", "(RFC822)")
