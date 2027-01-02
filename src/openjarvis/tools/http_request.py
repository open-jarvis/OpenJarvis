"""HTTP request tool — make HTTP requests with SSRF protection."""

from __future__ import annotations

import ipaddress
import socket
import time
from typing import Any

import httpx

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.security.ssrf import check_ssrf, is_private_ip
from openjarvis.tools._stubs import BaseTool, ToolSpec

# Maximum response body size: 1 MB
_MAX_RESPONSE_BYTES = 1_048_576

_ALLOWED_METHODS = frozenset({"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"})

# Cap redirect chains so a malicious server cannot loop us indefinitely.
_MAX_REDIRECTS = 5


class _BlockedDestination(Exception):
    """The HTTP transport could not verify a public destination."""


def _public_addresses(target: httpx.URL) -> list[str]:
    """Validate the complete answer set used by the connection, even after preflight."""
    if target.scheme not in ("http", "https") or not target.host or target.userinfo:
        raise _BlockedDestination("Expected an HTTP(S) URL without credentials")
    port = target.port or (443 if target.scheme == "https" else 80)
    try:
        answers = socket.getaddrinfo(
            target.raw_host.decode("ascii"), port, type=socket.SOCK_STREAM
        )
        addresses = []
        for *_, sockaddr in answers:
            ip = ipaddress.ip_address(sockaddr[0])
            if not ip.is_global or is_private_ip(str(ip)):
                raise _BlockedDestination("Non-public address")
            if str(ip) not in addresses:
                addresses.append(str(ip))
    except (OSError, ValueError) as exc:
        raise _BlockedDestination("Could not resolve destination") from exc
    if not addresses:
        raise _BlockedDestination("No addresses returned for destination")
    return addresses


def _send_pinned(
    method: str, target: httpx.URL, *, headers: dict, content: Any, timeout: float
) -> httpx.Response:
    addresses = _public_addresses(target)
    # Connect to a checked IP. Keep the URL's authority for HTTP routing and
    # original hostname for TLS certificate verification, including IDNA.
    outbound = httpx.Headers(headers)
    outbound["Host"] = target.netloc.decode("ascii")
    with httpx.Client(
        trust_env=False, follow_redirects=False, timeout=timeout
    ) as client:
        for pos, ip in enumerate(addresses):
            try:
                return client.request(
                    method,
                    target.copy_with(host=ip),
                    headers=outbound,
                    content=content,
                    extensions={"sni_hostname": target.raw_host.decode("ascii")},
                )
            except (httpx.ConnectError, httpx.ConnectTimeout):
                # Only try another checked address if connection setup failed.
                if pos + 1 == len(addresses):
                    raise
    raise _BlockedDestination("No usable public address")


@ToolRegistry.register("http_request")
class HttpRequestTool(BaseTool):
    """Make HTTP requests to external APIs with SSRF protection."""

    tool_id = "http_request"
    is_local = False

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="http_request",
            description=(
                "Make an HTTP request to a URL."
                " Supports GET, POST, PUT, DELETE, PATCH,"
                " and HEAD methods. Includes SSRF protection"
                " against private IPs and cloud metadata."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "The URL to send the request to.",
                    },
                    "method": {
                        "type": "string",
                        "description": (
                            "HTTP method (GET, POST, PUT, DELETE, PATCH, HEAD)."
                            " Defaults to GET."
                        ),
                    },
                    "headers": {
                        "type": "object",
                        "description": "Optional HTTP headers with literal values.",
                    },
                    "body": {
                        "type": "string",
                        "description": "Optional request body (for POST, PUT, PATCH).",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "Request timeout in seconds. Defaults to 30.",
                    },
                },
                "required": ["url"],
            },
            category="network",
            required_capabilities=["network:fetch"],
        )

    def execute(self, **params: Any) -> ToolResult:
        url = params.get("url", "")
        if not url:
            return ToolResult(
                tool_name="http_request",
                content="No URL provided.",
                success=False,
            )

        method = params.get("method", "GET").upper()
        if method not in _ALLOWED_METHODS:
            return ToolResult(
                tool_name="http_request",
                content=(
                    f"Unsupported HTTP method: {method}."
                    f" Allowed: {', '.join(sorted(_ALLOWED_METHODS))}."
                ),
                success=False,
            )

        # Apply the URL policy before transport-level address checks.
        try:
            ssrf_error = check_ssrf(url)
        except (ValueError, OSError):
            ssrf_error = "Could not validate URL"
        if ssrf_error:
            return ToolResult(
                tool_name="http_request",
                content=f"SSRF protection blocked request: {ssrf_error}",
                success=False,
            )

        # Tool arguments have already passed outbound checks. Keep header
        # values literal and use the same redirect checks on every install.
        headers = dict(params.get("headers") or {})
        body = params.get("body")
        timeout = params.get("timeout", 30)

        try:
            t0 = time.time()
            # Follow redirects manually so each hop is re-checked for SSRF — an
            # allowed public URL must not be able to 30x-redirect us to an
            # internal/metadata address.
            response = self._request_following_redirects(
                method, url, headers=headers, content=body, timeout=float(timeout)
            )
            elapsed_ms = (time.time() - t0) * 1000

            content_type = response.headers.get("content-type", "")
            response_headers = dict(response.headers)

            # Truncate response body if larger than 1 MB
            raw_body = response.text
            truncated = False
            if len(raw_body) > _MAX_RESPONSE_BYTES:
                raw_body = raw_body[:_MAX_RESPONSE_BYTES]
                truncated = True

            content = raw_body
            if truncated:
                content += "\n\n[Response truncated at 1 MB]"

            return ToolResult(
                tool_name="http_request",
                content=content,
                success=True,
                metadata={
                    "status_code": response.status_code,
                    "headers": response_headers,
                    "content_type": content_type,
                    "elapsed_ms": round(elapsed_ms, 2),
                    "truncated": truncated,
                },
            )
        except httpx.TimeoutException as exc:
            return ToolResult(
                tool_name="http_request",
                content=f"Request timed out after {timeout}s: {exc}",
                success=False,
            )
        except _BlockedDestination as exc:
            return ToolResult(
                tool_name="http_request",
                content=f"SSRF protection blocked {exc}",
                success=False,
            )
        except httpx.RequestError as exc:
            return ToolResult(
                tool_name="http_request",
                content=f"Request error: {exc}",
                success=False,
            )
        except Exception as exc:
            return ToolResult(
                tool_name="http_request",
                content=f"Unexpected error: {exc}",
                success=False,
            )

    @staticmethod
    def _request_following_redirects(
        method: str,
        url: str,
        *,
        headers: dict,
        content: Any,
        timeout: float,
    ) -> httpx.Response:
        """Validate each redirect against the logical URL, never the pinned IP."""
        target = httpx.URL(url)
        for hop in range(_MAX_REDIRECTS + 1):
            if hop:
                reason = check_ssrf(str(target))
                if reason:
                    raise _BlockedDestination(f"redirect: {reason}")
            try:
                response = _send_pinned(
                    method, target, headers=headers, content=content, timeout=timeout
                )
            except _BlockedDestination as exc:
                stage = "redirect" if hop else "request"
                raise _BlockedDestination(f"{stage}: {exc}") from exc
            if response.status_code not in (301, 302, 303, 307, 308):
                return response
            location = response.headers.get("location")
            if not location:
                return response
            if hop == _MAX_REDIRECTS:
                break
            next_target = target.join(location)
            if response.status_code in (301, 302, 303) and method != "HEAD":
                method, content = "GET", None
            if (target.scheme, target.netloc) != (
                next_target.scheme,
                next_target.netloc,
            ):
                # Never replay caller data or custom credentials to a new origin.
                if content:
                    raise _BlockedDestination("redirect with cross-origin body")
                headers = {}
            target = next_target
        raise _BlockedDestination(f"redirect: exceeded {_MAX_REDIRECTS} redirects")


__all__ = ["HttpRequestTool"]
