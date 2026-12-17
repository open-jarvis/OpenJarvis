"""Serve the OpenJarvis MCP server over Streamable HTTP with an API key.

This makes OpenJarvis tools usable from MCP clients that connect over the
network, such as a custom connector on claude.ai (which the Claude mobile
apps also use). Claude connects from Anthropic's cloud, so the server has to
be reachable from the internet over HTTPS on port 443. The intended setup is:

    jarvis mcp-server --http           # listens on 127.0.0.1 only
    + an HTTPS tunnel to that port     # Tailscale Funnel, Cloudflare Tunnel

Security model:

- Every request must carry ``Authorization: Bearer <key>``. The key is 256
  bits of randomness, stored in ``<config dir>/mcp_http_key`` with mode
  0600, and compared in constant time. Without it the server answers 401
  and runs nothing.
- The server binds to 127.0.0.1 by default, so only the tunnel reaches it.
  Binding elsewhere is allowed but warned about.
- Requests that carry a browser ``Origin`` header are refused unless that
  origin is allowed, which blocks DNS-rebinding attacks from web pages.
- Request bodies are capped, and tool calls are serialized because tools
  are not assumed to be thread-safe.
- ``jarvis mcp-server --http`` exposes a read-mostly tool set by default
  (``SAFE_REMOTE_TOOLS``); tools that run code, drive a browser or send
  messages are only served when named with ``--tools``.

Transport: the Streamable HTTP transport of the MCP spec, in its simplest
form. ``POST /mcp`` carries one JSON-RPC message; requests get an
``application/json`` response and notifications get ``202 Accepted``.
The server offers no server-to-client stream, so ``GET`` returns 405.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import secrets
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Iterable, Optional

from openjarvis.mcp.server import MCPServer
from openjarvis.mcp.stdio import handle_message

logger = logging.getLogger(__name__)

MCP_PATH = "/mcp"
MAX_BODY_BYTES = 1_000_000
KEY_FILE_NAME = "mcp_http_key"

# Tools served by default over the network: they read personal data or
# store memories, but do not run code, drive a browser, send messages or
# write files. Anything else must be requested by name with --tools.
SAFE_REMOTE_TOOLS = (
    "calculator",
    "think",
    "web_search",
    "llm",
    "memory_store",
    "memory_retrieve",
    "memory_search",
    "retrieval",
    "knowledge_search",
    "knowledge_sql",
    "scan_chunks",
    "kg_query",
    "kg_neighbors",
    "calendar_upcoming",
    "calendar_search",
    "digest_collect",
)


# ----------------------------------------------------------------------
# API key storage
# ----------------------------------------------------------------------


def key_path(config_dir: Optional[Path] = None) -> Path:
    if config_dir is None:
        from openjarvis.core.config import DEFAULT_CONFIG_DIR

        config_dir = DEFAULT_CONFIG_DIR
    return Path(config_dir) / KEY_FILE_NAME


def _write_key(path: Path, key: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(key + "\n")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:  # pragma: no cover - e.g. some Windows filesystems
        pass


def new_key() -> str:
    return f"oj_mcp_{secrets.token_urlsafe(32)}"


def load_or_create_key(path: Optional[Path] = None) -> tuple[str, bool]:
    """Return ``(key, created)``, generating and saving a key if needed."""
    path = path or key_path()
    if path.exists():
        key = path.read_text(encoding="utf-8").strip()
        if len(key) >= 32:
            return key, False
        logger.warning("Ignoring too-short key in %s; generating a new one", path)
    key = new_key()
    _write_key(path, key)
    return key, True


def rotate_key(path: Optional[Path] = None) -> str:
    """Replace the stored key. Clients using the old key stop working."""
    key = new_key()
    _write_key(path or key_path(), key)
    return key


# ----------------------------------------------------------------------
# HTTP server
# ----------------------------------------------------------------------


def _is_loopback(host: str) -> bool:
    return host in {"127.0.0.1", "::1", "localhost"}


class _Handler(BaseHTTPRequestHandler):
    server: "MCPHTTPServer"
    server_version = "OpenJarvis-MCP"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    # -- helpers --------------------------------------------------------

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        logger.info("%s %s", self.address_string(), format % args)

    def _send(
        self,
        status: int,
        body: Optional[dict] = None,
        headers: Optional[dict] = None,
    ) -> None:
        data = b"" if body is None else json.dumps(body).encode("utf-8")
        self.send_response(status)
        if body is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def _authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token:
            return False
        return hmac.compare_digest(
            token.strip().encode("utf-8"), self.server.api_key.encode("utf-8")
        )

    def _check_request(self) -> bool:
        """Path, Origin and auth checks shared by every method."""
        path = self.path.split("?", 1)[0]
        if path.rstrip("/") != MCP_PATH:
            self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return False
        origin = self.headers.get("Origin")
        if origin and origin not in self.server.allowed_origins:
            logger.warning("Refused request with Origin %r", origin)
            self._send(HTTPStatus.FORBIDDEN, {"error": "origin not allowed"})
            return False
        if not self._authorized():
            logger.warning(
                "Rejected unauthenticated request from %s", self.client_address[0]
            )
            self._send(
                HTTPStatus.UNAUTHORIZED,
                {"error": "missing or invalid API key"},
                {"WWW-Authenticate": 'Bearer realm="openjarvis-mcp"'},
            )
            return False
        return True

    # -- methods --------------------------------------------------------

    def do_POST(self) -> None:  # noqa: N802
        if not self._check_request():
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send(HTTPStatus.LENGTH_REQUIRED, {"error": "Content-Length required"})
            return
        if length < 0 or length > MAX_BODY_BYTES:
            self._send(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "body too large"})
            self.close_connection = True
            return
        raw = self.rfile.read(length).decode("utf-8", errors="replace")

        with self.server.dispatch_lock:
            response = handle_message(self.server.mcp, raw)

        if response is None:
            self._send(HTTPStatus.ACCEPTED)
        else:
            self._send(HTTPStatus.OK, response)

    def do_GET(self) -> None:  # noqa: N802
        if self._check_request():
            # No server-initiated stream is offered (spec allows 405 here).
            self._send(HTTPStatus.METHOD_NOT_ALLOWED, None, {"Allow": "POST"})

    def do_DELETE(self) -> None:  # noqa: N802
        if self._check_request():
            self._send(HTTPStatus.METHOD_NOT_ALLOWED, None, {"Allow": "POST"})


class MCPHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        mcp: MCPServer,
        api_key: str,
        *,
        allowed_origins: Iterable[str] = (),
    ) -> None:
        if len(api_key) < 32:
            raise ValueError("API key must be at least 32 characters")
        self.mcp = mcp
        self.api_key = api_key
        self.allowed_origins = frozenset(allowed_origins)
        self.dispatch_lock = threading.Lock()
        if ":" in address[0]:
            import socket

            self.address_family = socket.AF_INET6
        super().__init__(address, _Handler)


def serve_http(
    mcp: MCPServer,
    api_key: str,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    allowed_origins: Iterable[str] = (),
    ready: Optional[threading.Event] = None,
) -> None:
    """Serve until interrupted."""
    if not _is_loopback(host):
        logger.warning(
            "Listening on %s, not only on this computer. The API key still "
            "protects every request, but prefer 127.0.0.1 behind a tunnel.",
            host,
        )
    httpd = MCPHTTPServer((host, port), mcp, api_key, allowed_origins=allowed_origins)
    if ready is not None:
        ready.set()
    try:
        httpd.serve_forever()
    finally:
        httpd.server_close()


__all__ = [
    "MAX_BODY_BYTES",
    "MCPHTTPServer",
    "MCP_PATH",
    "SAFE_REMOTE_TOOLS",
    "key_path",
    "load_or_create_key",
    "new_key",
    "rotate_key",
    "serve_http",
]
