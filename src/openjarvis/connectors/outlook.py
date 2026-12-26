"""Outlook / Microsoft 365 connector using IMAP with Microsoft OAuth 2.0."""

from __future__ import annotations

import base64
import json
import time
from datetime import datetime
from imaplib import IMAP4
from typing import Any, Dict, Iterator, Optional

from openjarvis.connectors._stubs import Document
from openjarvis.connectors.gmail_imap import (
    GmailIMAPConnector,
    _normalize_imap_port,
    _normalize_imap_security,
    _read_uidvalidity,
)
from openjarvis.connectors.oauth import (
    OAUTH_PROVIDERS,
    load_tokens,
    require_access_token,
    save_tokens,
)
from openjarvis.core.config import DEFAULT_CONFIG_DIR
from openjarvis.core.registry import ConnectorRegistry

_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "outlook.json")
_TOKEN_REFRESH_MARGIN_SECONDS = 60


@ConnectorRegistry.register("outlook")
class OutlookConnector(GmailIMAPConnector):
    """Outlook connector using Microsoft OAuth 2.0 and IMAP XOAUTH2."""

    connector_id = "outlook"
    display_name = "Outlook / Microsoft 365"
    auth_type = "oauth"
    _default_imap_host = "outlook.office365.com"

    def __init__(
        self,
        email_address: str = "",
        app_password: str = "",
        credentials_path: str = "",
        *,
        max_messages: int = 500,
    ) -> None:
        if app_password:
            raise ValueError(
                "Outlook IMAP requires Microsoft OAuth 2.0; "
                "run `jarvis connect outlook`."
            )
        super().__init__(
            email_address,
            "",
            credentials_path or _DEFAULT_CREDENTIALS_PATH,
            max_messages=max_messages,
        )

    def auth_url(self) -> str:
        return OAUTH_PROVIDERS["microsoft"].setup_url

    def handle_callback(self, code: str) -> None:
        raise ValueError(
            "Outlook IMAP requires Microsoft OAuth 2.0; run `jarvis connect outlook`."
        )

    def connect_with_credentials(
        self,
        email_address: str,
        app_password: str,
        *,
        imap_host: str = "",
        imap_port: int | None = None,
        imap_security: str = "",
    ) -> None:
        raise ValueError(
            "Outlook IMAP requires Microsoft OAuth 2.0; "
            "app passwords are not supported."
        )

    @staticmethod
    def _email_from_id_token(id_token: str) -> str:
        try:
            encoded_claims = id_token.split(".")[1]
            decoded_claims = base64.urlsafe_b64decode(
                encoded_claims + "=" * (-len(encoded_claims) % 4)
            )
            claims = json.loads(decoded_claims)
        except (IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError(
                "Microsoft OAuth did not return a usable account identity"
            ) from exc

        if not isinstance(claims, dict):
            raise ValueError("Microsoft OAuth did not return a usable account identity")
        email_address = claims.get("preferred_username") or claims.get("email")
        if not isinstance(email_address, str) or not email_address.strip():
            raise ValueError(
                "Microsoft OAuth did not return an email address; "
                "specify the Outlook email address when connecting"
            )
        return email_address.strip()

    def connect_with_oauth_tokens(
        self,
        token_response: Dict[str, Any],
        client_id: str,
        client_secret: str,
        *,
        email_address: str = "",
    ) -> None:
        """Validate OAuth access with IMAP, then persist the account tokens."""
        access_token = require_access_token(token_response)
        refresh_token = token_response.get("refresh_token")
        if not isinstance(refresh_token, str) or not refresh_token.strip():
            raise ValueError(
                "Microsoft OAuth did not return a refresh token; "
                "authorize with offline_access enabled"
            )
        email_address = email_address.strip() or self._email_from_id_token(
            str(token_response.get("id_token", ""))
        )
        host = self._host_for_email(email_address)
        security = _normalize_imap_security("")
        port = _normalize_imap_port(None, security)

        imap = self._open_authenticated_imap(
            email_address,
            access_token,
            host,
            port,
            security,
        )
        self._close_imap(imap)

        expires_in = int(token_response.get("expires_in", 3600))
        save_tokens(
            self._credentials_path,
            {
                "email": email_address,
                "access_token": access_token,
                "refresh_token": refresh_token,
                "token_type": token_response.get("token_type", "Bearer"),
                "expires_in": expires_in,
                "expires_at": time.time() + expires_in,
                "client_id": client_id,
                "client_secret": client_secret,
                "imap_host": host,
                "imap_port": port,
                "imap_security": security,
                "validated": True,
            },
        )
        self._email = email_address
        self._password = ""
        self._imap_host = host
        self._imap_port = port
        self._imap_security = security
        self._credentials_validated = True

    def _resolve_connection(self) -> tuple[str, str, str, int, str, bool]:
        email_address, _, host, port, security, validated = (
            super()._resolve_connection()
        )
        tokens = load_tokens(self._credentials_path) or {}
        return (
            email_address,
            str(tokens.get("access_token", "")),
            host,
            port,
            security,
            validated,
        )

    def is_connected(self) -> bool:
        tokens = load_tokens(self._credentials_path) or {}
        return bool(
            tokens.get("email")
            and tokens.get("validated") is True
            and tokens.get("access_token")
        )

    def _refresh_access_token_if_needed(self) -> None:
        tokens = load_tokens(self._credentials_path) or {}
        if not tokens.get("access_token"):
            raise ValueError("Outlook OAuth credentials are missing; reconnect Outlook")

        try:
            expires_at = float(tokens.get("expires_at", 0))
        except (TypeError, ValueError):
            expires_at = 0
        if expires_at > time.time() + _TOKEN_REFRESH_MARGIN_SECONDS:
            return

        refresh_token = tokens.get("refresh_token")
        client_id = tokens.get("client_id")
        client_secret = tokens.get("client_secret")
        if not (refresh_token and client_id and client_secret):
            raise ValueError("Outlook OAuth credentials expired; reconnect Outlook")

        import httpx

        provider = OAUTH_PROVIDERS["microsoft"]
        response = httpx.post(
            provider.token_endpoint,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=30.0,
        )
        response.raise_for_status()
        refreshed_tokens = response.json()
        new_access_token = require_access_token(refreshed_tokens)
        expires_in = int(refreshed_tokens.get("expires_in", 3600))
        tokens.update(
            {
                "access_token": new_access_token,
                "refresh_token": refreshed_tokens.get("refresh_token", refresh_token),
                "token_type": refreshed_tokens.get(
                    "token_type", tokens.get("token_type", "Bearer")
                ),
                "expires_in": expires_in,
                "expires_at": time.time() + expires_in,
            }
        )
        save_tokens(self._credentials_path, tokens)

    def _open_imap(self) -> IMAP4:
        self._refresh_access_token_if_needed()
        return super()._open_imap()

    def _open_authenticated_imap(
        self,
        email_address: str,
        access_token: str,
        host: str,
        port: int,
        security: str,
    ) -> IMAP4:
        imap = self._make_imap_client(host, port, security)
        try:
            auth_string = (
                f"user={email_address}\x01auth=Bearer {access_token}\x01\x01"
            ).encode("utf-8")
            status, _ = imap.authenticate("XOAUTH2", lambda _: auth_string)
            if status != "OK":
                raise IMAP4.error("IMAP OAuth authentication rejected")
            status, _ = imap.select("INBOX", readonly=True)
            if status != "OK":
                raise IMAP4.error("Unable to select INBOX read-only")
            setattr(imap, "_openjarvis_uidvalidity", _read_uidvalidity(imap))
            return imap
        except Exception:
            self._close_imap(imap)
            raise

    def sync(
        self,
        *,
        since: Optional[datetime] = None,
        cursor: Optional[str] = None,
    ) -> Iterator[Document]:
        for doc in super().sync(since=since, cursor=cursor):
            doc.source = "outlook"
            doc.doc_id = doc.doc_id.replace("gmail:", "outlook:", 1)
            yield doc
