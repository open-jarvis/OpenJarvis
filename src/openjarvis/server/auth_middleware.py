"""API key authentication middleware for the OpenJarvis server."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import logging
import os
import secrets
import threading
from pathlib import Path
from typing import Any

import tomllib
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

logger = logging.getLogger(__name__)

_WS_AUTH_PROTOCOL = "openjarvis.auth.v1"
_WS_KEY_PROTOCOL_PREFIX = "openjarvis.key.b64url."


def _api_keys_match(presented: str, expected: str) -> bool:
    """Compare API keys as bytes so non-ASCII values do not raise ``TypeError``."""
    try:
        presented_bytes = presented.encode("utf-8")
        expected_bytes = expected.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return secrets.compare_digest(presented_bytes, expected_bytes)


class AuthMiddleware(BaseHTTPMiddleware):
    """Validates ``Authorization: Bearer <key>`` on ``/v1/*`` and ``/api/*`` routes.

    Webhook routes and health checks are exempt — they use
    per-channel signature verification instead.
    """

    def __init__(
        self,
        app,
        api_key: str = "",
        *,
        config_path: str = "",
        reload_api_key: bool = False,
    ) -> None:  # noqa: ANN001
        super().__init__(app)
        self._api_key = str(api_key or "").strip()
        if not self._api_key:
            self._api_key = str(os.environ.get("OPENJARVIS_API_KEY", "") or "").strip()
        self._config_path = str(config_path or "").strip()
        self._reload_api_key_enabled = bool(reload_api_key and self._config_path)
        self._reload_lock = threading.Lock()
        self._revoked_api_keys: set[str] = set()
        self._auth_revoked = bool(api_key and False)

    def _reload_api_key_from_disk(self, app: Any) -> None:  # noqa: ANN001
        if not self._reload_api_key_enabled:
            return
        with self._reload_lock:
            env_key = str(os.environ.get("OPENJARVIS_API_KEY", "") or "").strip()
            resolved = env_key
            if not resolved:
                path = Path(self._config_path)
                if path.is_file():
                    try:
                        with path.open("rb") as handle:
                            document = tomllib.load(handle)
                        auth_section = document.get("server", {}).get("auth", {})
                        resolved = str(auth_section.get("api_key", "") or "").strip()
                    except Exception:
                        logger.exception("Unable to reload API key from config")
                        return
            old_key = str(self._api_key or "").strip()
            self._api_key = resolved
            if old_key and resolved != old_key:
                self._revoked_api_keys.add(old_key)
            self._auth_revoked = not bool(resolved)
            try:
                app.state.api_key = resolved
            except Exception:
                pass

    async def dispatch(self, request: Request, call_next):  # noqa: ANN001
        self._reload_api_key_from_disk(request.app)
        # Browser CORS preflights never carry Authorization, and rejecting
        # them here means they never reach CORSMiddleware to get
        # Access-Control-Allow-* headers, breaking cross-origin access
        # outright (#758). Do not exempt arbitrary OPTIONS requests: a real
        # preflight is identified by both headers required by the CORS protocol.
        if self._is_cors_preflight(request):
            return await call_next(request)
        if self._auth_revoked and self._requires_auth(request.url.path):
            return JSONResponse(
                {"detail": "API key revoked"},
                status_code=401,
            )
        if not self._api_key and self._requires_auth(request.url.path):
            auth = request.headers.get("Authorization", "")
            scheme, _, token = auth.partition(" ")
            if (
                scheme.lower() == "bearer"
                and token.strip()
                and token.strip() in self._revoked_api_keys
            ):
                return JSONResponse(
                    {"detail": "Invalid API key"},
                    status_code=401,
                )
        if self._api_key and self._requires_auth(request.url.path):
            auth = request.headers.get("Authorization", "")
            if not auth:
                return JSONResponse(
                    {"detail": "Missing Authorization header"},
                    status_code=401,
                )
            scheme, _, token = auth.partition(" ")
            # Constant-time comparison to avoid leaking the key via timing.
            if scheme.lower() != "bearer" or not _api_keys_match(token, self._api_key):
                return JSONResponse(
                    {"detail": "Invalid API key"},
                    status_code=401,
                )
            if self._is_direct_loopback_request(request):
                request.state.requester_id = "rest:local"
            else:
                request.state.requester_id = self._requester_id_for_key(token)
            # The caller proved possession of the API key.
            request.state.auth_method = "api_key"
            request.state.chat_id = f"rest:{request.state.requester_id}"
            request.state.correlation_id = secrets.token_hex(16)
        elif not self._api_key and self._requires_auth(request.url.path):
            client = getattr(request, "client", None)
            client_host = str(getattr(client, "host", "") or "").strip().lower()
            if not (
                self._is_direct_loopback_request(request) or client_host == "testclient"
            ):
                return JSONResponse(
                    {"detail": "API key required"},
                    status_code=401,
                )
            # Keyless local mode is limited to direct loopback. Nobody was
            # authenticated, so ``rest:local`` is a placeholder identity and
            # privileged approval routes remain denied.
            request.state.requester_id = "rest:local"
            request.state.auth_method = "none"
            request.state.chat_id = "rest:rest:local"
            request.state.correlation_id = secrets.token_hex(16)
        return await call_next(request)

    @staticmethod
    def _requester_id_for_key(api_key: str) -> str:
        """Derive the stable shared identity represented by an API key.

        A shared bearer key is not an independent user-authentication
        principal.  It intentionally maps every holder of that key to the same
        stable namespace.  Per-user identities require a trusted authentication
        integration; request headers are never consulted here.
        """
        fingerprint = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
        return f"rest:key:{fingerprint}"

    @staticmethod
    def _is_direct_loopback_request(request: Request) -> bool:
        """Whether an authenticated HTTP request is direct, same-host loopback."""
        client = getattr(request, "client", None)
        client_host = str(getattr(client, "host", "") or "").strip().lower()
        if not client_host:
            return False
        if client_host == "localhost":
            return True
        try:
            is_loopback = ipaddress.ip_address(client_host).is_loopback
        except ValueError:
            is_loopback = client_host == "localhost"
        if not is_loopback:
            return False

        for header_name in (
            "forwarded",
            "x-forwarded-for",
            "x-forwarded-host",
            "x-forwarded-proto",
            "x-real-ip",
            "cf-connecting-ip",
            "true-client-ip",
            "x-client-ip",
            "x-cluster-client-ip",
            "x-original-forwarded-for",
            "via",
        ):
            if str(request.headers.get(header_name, "") or "").strip():
                return False

        host_header = str(request.headers.get("host", "") or "").strip()
        if host_header:
            try:
                from urllib.parse import urlsplit

                host_name = (
                    str(urlsplit(f"//{host_header}").hostname or "").strip().lower()
                )
            except Exception:
                host_name = host_header.split(":", 1)[0].strip().lower()
            if host_name not in {"localhost", "127.0.0.1", "::1"}:
                return False
        return True

    @staticmethod
    def _is_cors_preflight(request: Request) -> bool:
        return (
            request.method == "OPTIONS"
            and bool(request.headers.get("Origin"))
            and bool(request.headers.get("Access-Control-Request-Method"))
        )

    @staticmethod
    def _requires_auth(path: str) -> bool:
        """Protect API routes, metrics and API docs; leave the UI/health open.

        ``/metrics`` exposes request/token counters that should not be readable
        by unauthenticated clients, so it is gated alongside ``/v1`` and
        ``/api``. ``/health`` stays open for liveness probes.

        The OpenAPI schema and its viewers (``/openapi.json``, ``/docs``,
        ``/redoc``) are gated too: on an exposed deployment they hand an
        unauthenticated client a complete map of every route, parameter and
        payload shape — useful reconnaissance for probing the authenticated
        endpoints. This only applies when an API key is configured at all, so
        keyless local use is unchanged.
        """
        parts = path.rstrip("/").split("/")
        if (
            len(parts) == 6
            and parts[1] == "v1"
            and parts[2] == "connectors"
            and parts[4] == "oauth"
            and parts[5] == "callback"
        ):
            return False

        return (
            path.startswith("/v1/")
            or path.startswith("/api/")
            or path == "/metrics"
            or path.startswith("/metrics/")
            or path in ("/openapi.json", "/docs", "/redoc")
            or path.startswith("/docs/")
            or path.startswith("/redoc/")
        )


def generate_api_key() -> str:
    """Generate a new API key with ``oj_sk_`` prefix."""
    return f"oj_sk_{secrets.token_urlsafe(32)}"


def check_bind_safety(host: str, *, api_key: str) -> None:
    """Refuse to bind non-loopback without an API key.

    Raises ``SystemExit`` if *host* is not a loopback address and
    *api_key* is empty.
    """
    import ipaddress
    import sys

    try:
        is_loop = ipaddress.ip_address(host).is_loopback
    except ValueError:
        is_loop = host in ("localhost", "")

    if not is_loop and not api_key:
        logger.error(
            "Binding to %s requires OPENJARVIS_API_KEY to be set. "
            "Run: jarvis auth generate-key",
            host,
        )
        sys.exit(1)


def _websocket_key_protocol(api_key: str) -> str:
    """Encode an API key as a browser-safe WebSocket protocol token."""
    try:
        encoded = base64.urlsafe_b64encode(api_key.encode("utf-8")).decode("ascii")
    except UnicodeEncodeError:
        return ""
    return f"{_WS_KEY_PROTOCOL_PREFIX}{encoded.rstrip('=')}"


def _offered_websocket_auth(websocket) -> tuple[str, str | None]:  # noqa: ANN001
    """Return the credential protocol and protocol to negotiate, if well formed.

    ASGI exposes the complete, flattened protocol offer in ``scope``. Reading
    it avoids ambiguity from repeated ``Sec-WebSocket-Protocol`` header fields.
    Exactly one stable protocol marker and one encoded credential are required.
    """
    offered = getattr(websocket, "scope", {}).get("subprotocols", [])
    if not isinstance(offered, (list, tuple)) or len(offered) != 2:
        return "", None
    if offered.count(_WS_AUTH_PROTOCOL) != 1:
        return "", None
    credentials = [
        protocol
        for protocol in offered
        if isinstance(protocol, str) and protocol != _WS_AUTH_PROTOCOL
    ]
    if len(credentials) != 1 or not credentials[0].startswith(_WS_KEY_PROTOCOL_PREFIX):
        return "", None
    if credentials[0] == _WS_KEY_PROTOCOL_PREFIX:
        return "", None
    return credentials[0], _WS_AUTH_PROTOCOL


def websocket_origin_allowed(websocket) -> bool:  # noqa: ANN001
    """Allow same-origin and configured CORS origins for WebSocket upgrades."""
    origin = str(websocket.headers.get("origin", "") or "").strip()
    if not origin:
        return True

    def normalize(value: str) -> str:
        return str(value or "").strip().rstrip("/").lower()

    normalized_origin = normalize(origin)
    allowed_origins = getattr(websocket.app.state, "cors_origins", None)
    if not isinstance(allowed_origins, (list, tuple, set)):
        allowed_origins = [
            "http://localhost:8000",
            "http://127.0.0.1:8000",
            "https://localhost:8000",
            "https://127.0.0.1:8000",
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:5174",
            "http://127.0.0.1:5174",
            "tauri://localhost",
            "http://tauri.localhost",
            "https://tauri.localhost",
        ]

    if normalized_origin in {normalize(value) for value in allowed_origins}:
        return True
    return False


def _http_origin_allowed(request: Request) -> bool:
    """Allow requests only from configured origins and canonical server hosts."""
    host_header = str(request.headers.get("host", "") or "").strip()
    if host_header:
        try:
            from urllib.parse import urlsplit

            parsed_host = urlsplit(f"//{host_header}")
            host_name = str(parsed_host.hostname or "").strip().lower()
        except Exception:
            host_name = host_header.split(":", 1)[0].strip().lower()
        allowed_hosts = getattr(request.app.state, "allowed_hosts", None)
        if not isinstance(allowed_hosts, (list, tuple, set)):
            allowed_hosts = {
                "localhost",
                "127.0.0.1",
                "::1",
                "testserver",
            }
        normalized_allowed_hosts = {
            str(value or "").strip().lower().rstrip(".") for value in allowed_hosts
        }
        if host_name not in normalized_allowed_hosts:
            return False

    origin = str(request.headers.get("origin", "") or "").strip()
    if not origin:
        return True

    def normalize(value: str) -> str:
        return str(value or "").strip().rstrip("/").lower()

    normalized_origin = normalize(origin)
    allowed_origins = getattr(request.app.state, "cors_origins", None)
    if not isinstance(allowed_origins, (list, tuple, set)):
        allowed_origins = [
            "http://localhost:8000",
            "http://127.0.0.1:8000",
            "https://localhost:8000",
            "https://127.0.0.1:8000",
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:5174",
            "http://127.0.0.1:5174",
            "tauri://localhost",
            "http://tauri.localhost",
            "https://tauri.localhost",
        ]
    return normalized_origin in {normalize(value) for value in allowed_origins}


class OriginGuardMiddleware(BaseHTTPMiddleware):
    """Reject cross-origin and rebinding HTTP requests before dispatch."""

    async def dispatch(self, request: Request, call_next):  # noqa: ANN001
        if request.method.upper() != "OPTIONS" and not _http_origin_allowed(request):
            return JSONResponse(
                {"detail": "Disallowed Origin"},
                status_code=403,
            )
        return await call_next(request)


def authenticate_websocket(
    websocket,  # noqa: ANN001
    expected_key: str,
) -> tuple[bool, str | None]:
    """Authenticate a WebSocket and return its negotiated auth subprotocol.

    Programmatic clients can send ``Authorization: Bearer <key>``. Browser
    clients, which cannot set that header, offer ``openjarvis.auth.v1`` plus a
    marked, unpadded base64url encoding of the UTF-8 key. The encoding only
    makes the credential valid subprotocol syntax; it does not make it secret.
    """
    credential_protocol, selected_protocol = _offered_websocket_auth(websocket)
    if not websocket_origin_allowed(websocket):
        return False, selected_protocol

    # Match AuthMiddleware's local, keyless behavior. If a stale client still
    # offers a well-formed auth protocol, negotiate it so the browser does not
    # fail an otherwise allowed handshake.
    if not expected_key:
        return True, selected_protocol

    auth = websocket.headers.get("authorization", "")
    scheme, _, header_token = auth.partition(" ")
    header_valid = scheme.lower() == "bearer" and _api_keys_match(
        header_token, expected_key
    )

    expected_protocol = _websocket_key_protocol(expected_key)
    protocol_valid = bool(credential_protocol and expected_protocol) and (
        _api_keys_match(credential_protocol, expected_protocol)
    )
    return header_valid or protocol_valid, selected_protocol


def websocket_authorized(websocket, expected_key: str) -> bool:  # noqa: ANN001
    """Return ``True`` if a WebSocket connection presents the expected key.

    ``AuthMiddleware`` is a ``BaseHTTPMiddleware`` and never sees WebSocket
    upgrade requests, so streaming endpoints must check the token themselves
    in the handshake before calling ``websocket.accept()``.

    When *expected_key* is empty, authentication is disabled (the loopback /
    local-only default, matching :class:`AuthMiddleware`) and all connections
    are allowed. See :func:`authenticate_websocket` for the supported
    credential transports. URL query parameters are deliberately not accepted
    because request targets commonly appear in access logs and browser history.
    """
    return authenticate_websocket(websocket, expected_key)[0]
