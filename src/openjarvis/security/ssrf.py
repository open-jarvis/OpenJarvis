"""SSRF protection — block requests to private IPs and cloud metadata endpoints."""

from __future__ import annotations

import ipaddress
import socket
from typing import Optional

# Cloud metadata endpoints to block
_BLOCKED_HOSTS = frozenset(
    {
        "169.254.169.254",  # AWS/GCP/Azure metadata
        "metadata.google.internal",
        "metadata.google.com",
        "100.100.100.200",  # Alibaba Cloud metadata
    }
)

_BLOCKED_CIDR = [
    ipaddress.ip_network("0.0.0.0/8"),  # current network — routes to localhost on Linux
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),  # link-local
    # Shared address space (CGNAT). Alibaba's metadata service lives here
    # (100.100.100.200), so a hostname resolving into this range must be
    # blocked, not only the literal address in _BLOCKED_HOSTS.
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("192.0.0.0/24"),  # IETF protocol assignments
    ipaddress.ip_network("198.18.0.0/15"),  # benchmarking
    ipaddress.ip_network("224.0.0.0/4"),  # multicast
    ipaddress.ip_network("240.0.0.0/4"),  # reserved (incl. 255.255.255.255)
    ipaddress.ip_network("255.255.255.255/32"),  # broadcast
    ipaddress.ip_network("::/128"),  # IPv6 unspecified
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("64:ff9b:1::/48"),  # local-use translation, RFC 8215
    ipaddress.ip_network("fc00::/7"),  # unique local
    ipaddress.ip_network("fe80::/10"),  # link-local v6
    ipaddress.ip_network("ff00::/8"),  # IPv6 multicast
]

# IANA lists these two protocol anycast endpoints as globally reachable.
_PUBLIC_PROTOCOL_IPS = frozenset(
    ipaddress.ip_address(ip) for ip in ("192.0.0.9", "192.0.0.10")
)


def _embedded_ipv4(addr: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """Return the embedded IPv4 for IPv4-mapped (`::ffff:a.b.c.d`),
    IPv4-compatible (`::a.b.c.d`, deprecated), NAT64 (`64:ff9b::/96`) and
    6to4 (`2002::/16`) IPv6 addresses, else None.
    Excludes `::` and `::1` so they remain classified as IPv6.
    """
    mapped = addr.ipv4_mapped
    if mapped is not None:
        return mapped
    packed = addr.packed
    # NAT64 well-known prefix (RFC 6052): IPv4 in the last 32 bits.
    if packed[:12] == bytes.fromhex("0064ff9b0000000000000000"):
        return ipaddress.IPv4Address(packed[12:])
    # 6to4 (RFC 3056): IPv4 in bits 16-47.
    if packed[:2] == b"\x20\x02":
        return ipaddress.IPv4Address(packed[2:6])
    # IPv4-compatible (RFC 4291 §2.5.5.1) — first 80 bits zero, next 16 bits
    # zero, embedded in last 32. Skip `::` (unspecified) and `::1` (loopback).
    if (
        packed[:12] == b"\x00" * 12
        and addr != ipaddress.IPv6Address("::")
        and addr != ipaddress.IPv6Address("::1")
    ):
        return ipaddress.IPv4Address(packed[12:])
    return None


def is_private_ip(ip_str: str) -> bool:
    """Check if an IP address is private/reserved."""
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    # Normalize IPv4-mapped / IPv4-compatible IPv6 to the embedded IPv4 so
    # the IPv4 private-range CIDRs apply. Without this, e.g. ::ffff:127.0.0.1
    # bypasses the loopback / RFC1918 checks.
    if isinstance(addr, ipaddress.IPv6Address):
        embedded = _embedded_ipv4(addr)
        if embedded is not None:
            addr = embedded
    return addr not in _PUBLIC_PROTOCOL_IPS and any(
        addr in net for net in _BLOCKED_CIDR
    )


def check_ssrf(url: str) -> Optional[str]:
    """Check a URL for SSRF vulnerabilities.

    Prefers the Rust backend, but falls back to the pure-Python
    implementation when the compiled extension is unavailable. The SSRF
    guard is security-critical, so it must never be silently skipped — or
    crash with ``ImportError`` — merely because Rust was not built.
    """
    from openjarvis._rust_bridge import RUST_AVAILABLE, get_rust_module

    if RUST_AVAILABLE:
        return get_rust_module().check_ssrf(url)
    return _check_ssrf_python(url)


def _check_ssrf_python(url: str) -> Optional[str]:
    """Pure-Python SSRF check — fallback used when the Rust extension is
    unavailable (e.g. an install without the compiled backend)."""
    from urllib.parse import urlparse

    parsed = urlparse(url)
    hostname = parsed.hostname
    if not hostname:
        return "No hostname in URL"

    # Check blocked hosts
    if hostname in _BLOCKED_HOSTS:
        return f"Blocked host: {hostname} (cloud metadata endpoint)"

    # If the hostname is itself an IP literal, classify it directly.
    # Required so IPv6 literals (including IPv4-mapped forms) get checked
    # without going through DNS, and so the metadata-host comparison
    # catches forms like ::ffff:169.254.169.254.
    try:
        literal = ipaddress.ip_address(hostname)
    except ValueError:
        literal = None
    if literal is not None:
        if isinstance(literal, ipaddress.IPv6Address):
            embedded = _embedded_ipv4(literal)
            if embedded is not None:
                mapped_str = str(embedded)
                if mapped_str in _BLOCKED_HOSTS:
                    return f"Blocked host: {mapped_str} (cloud metadata endpoint)"
        if is_private_ip(hostname):
            return f"URL resolves to private IP: {hostname}"
        return None

    # Catch IPv4 "in disguise": decimal (2130706433), hex (0x7f000001),
    # octal, and short-dotted (127.1) forms are rejected by
    # ``ipaddress.ip_address`` above but ARE accepted by the C resolver the
    # HTTP client ultimately uses, so they'd otherwise slip past the DNS
    # branch and reach loopback/metadata. ``inet_aton`` mirrors that resolver.
    disguised = _disguised_ipv4(hostname)
    if disguised is not None:
        disguised_str = str(disguised)
        if disguised_str in _BLOCKED_HOSTS:
            return f"Blocked host: {disguised_str} (cloud metadata endpoint)"
        if is_private_ip(disguised_str):
            return f"URL resolves to private IP: {disguised_str}"
        return None

    # DNS resolution check
    try:
        resolved = socket.getaddrinfo(
            hostname,
            None,
            socket.AF_UNSPEC,
            socket.SOCK_STREAM,
        )
    except socket.gaierror:
        # Fail CLOSED: an unresolvable name must not be waved through. On an
        # exposed server, a permissive fallback is an SSRF hole; a legitimate
        # transient DNS failure is better surfaced as a block than as a
        # silent bypass. Override with OPENJARVIS_SSRF_FAIL_OPEN=1 only for
        # trusted, non-exposed local use.
        import os as _os

        if _os.environ.get("OPENJARVIS_SSRF_FAIL_OPEN", "").lower() in (
            "1",
            "true",
            "yes",
        ):
            return None
        return f"Could not resolve host (blocked, fail-closed): {hostname}"

    for family, stype, proto, canonname, sockaddr in resolved:
        ip = sockaddr[0]
        if is_private_ip(ip):
            return f"URL resolves to private IP: {ip}"

    return None  # Safe


def resolve_public_addresses(url: str) -> tuple[str, list[str]] | tuple[None, str]:
    """Resolve a URL hostname once and return only public addresses.

    This is used by outbound HTTP transports to pin the connection to the
    approved DNS result instead of performing a second resolver lookup.
    """
    from urllib.parse import urlparse

    parsed = urlparse(url)
    hostname = parsed.hostname
    if not hostname:
        return None, "No hostname in URL"
    if hostname in _BLOCKED_HOSTS:
        return None, f"Blocked host: {hostname} (cloud metadata endpoint)"

    try:
        literal = ipaddress.ip_address(hostname)
    except ValueError:
        literal = None
    if literal is not None:
        if is_private_ip(hostname):
            return None, f"URL resolves to private IP: {hostname}"
        return hostname, [str(literal)]

    disguised = _disguised_ipv4(hostname)
    if disguised is not None:
        disguised_str = str(disguised)
        if is_private_ip(disguised_str):
            return None, f"URL resolves to private IP: {disguised_str}"
        return hostname, [disguised_str]

    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme.lower() == "https" else 80
    try:
        resolved = socket.getaddrinfo(
            hostname,
            port,
            socket.AF_UNSPEC,
            socket.SOCK_STREAM,
        )
    except socket.gaierror as exc:
        return None, f"Could not resolve host: {hostname} ({exc})"

    addresses: list[str] = []
    for _family, _stype, _proto, _canonname, sockaddr in resolved:
        ip = str(sockaddr[0])
        if is_private_ip(ip):
            return None, f"URL resolves to private IP: {ip}"
        if ip not in addresses:
            addresses.append(ip)
    if not addresses:
        return None, f"Could not resolve host: {hostname}"
    return hostname, addresses


def _disguised_ipv4(host: str) -> ipaddress.IPv4Address | None:
    """Return the canonical IPv4 for a non-standard textual form, else None.

    Uses ``socket.inet_aton``, which — like glibc's resolver — accepts decimal
    (``2130706433``), hex (``0x7f000001``), octal, and short-dotted (``127.1``)
    encodings of an IPv4 address. Plain dotted-quad and non-IP hostnames return
    None (dotted-quad is already handled by ``ipaddress.ip_address``).
    """
    try:
        packed = socket.inet_aton(host)
    except OSError:
        return None
    # inet_aton also accepts canonical dotted-quad; that path is already
    # covered by the ip_address() literal check, so only report when the
    # input text differs from the canonical form (i.e. it was "disguised").
    addr = ipaddress.IPv4Address(packed)
    if str(addr) == host:
        return None
    return addr


__all__ = ["check_ssrf", "is_private_ip", "resolve_public_addresses"]
