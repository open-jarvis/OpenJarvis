#!/usr/bin/env python3
"""Desktop launcher for the OpenJarvis J.A.R.V.I.S. Holographic HUD.

Starts the local FastAPI bridge (``hud_server.py``) and opens the HUD in a
dedicated desktop window via ``pywebview`` when installed, or falls back cleanly
to the system's default web browser.
"""

from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

import uvicorn

from hud_server import app


def _find_available_port(host: str, preferred_port: int, max_tries: int = 20) -> int:
    for candidate in range(preferred_port, preferred_port + max_tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, candidate))
                return candidate
            except OSError:
                continue
    return preferred_port


def _wait_for_server(url: str, timeout: float = 12.0) -> bool:
    deadline = time.monotonic() + timeout
    health_url = f"{url.rstrip('/')}/api/health"
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=1.0) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.15)
    return False


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Launch the OpenJarvis J.A.R.V.I.S. Holographic HUD."
    )
    parser.add_argument(
        "--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)"
    )
    parser.add_argument(
        "--port", type=int, default=8765, help="Preferred port (default: 8765)"
    )
    parser.add_argument(
        "--browser",
        action="store_true",
        help="Open in the default web browser even if pywebview is installed.",
    )
    parser.add_argument(
        "--frameless",
        action="store_true",
        help="Launch pywebview in borderless frameless HUD window mode.",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="Start the HUD backend without launching a window or browser.",
    )
    args = parser.parse_args()

    port = _find_available_port(args.host, args.port)
    url = f"http://{args.host}:{port}"

    config = uvicorn.Config(app, host=args.host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    server_thread = threading.Thread(target=server.run, name="jarvis-hud-server", daemon=True)
    server_thread.start()

    if not _wait_for_server(url):
        print(f"[J.A.R.V.I.S. HUD] Timed out waiting for server on {url}", file=sys.stderr)
        return 1

    print(f"[J.A.R.V.I.S. HUD] Online at {url}")

    if args.no_open:
        try:
            while server_thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            server.should_exit = True
        return 0

    if not args.browser:
        try:
            import webview  # type: ignore[import-not-found]

            webview.create_window(
                "J.A.R.V.I.S. — OpenJarvis HUD",
                url,
                width=1440,
                height=860,
                min_size=(960, 640),
                background_color="#030812",
                frameless=args.frameless,
                easy_drag=args.frameless,
            )
            webview.start()
            server.should_exit = True
            return 0
        except ImportError:
            print(
                "[J.A.R.V.I.S. HUD] pywebview not installed — opening in default browser "
                "(install with: uv pip install pywebview)"
            )

    webbrowser.open(url)
    print("[J.A.R.V.I.S. HUD] Press Ctrl+C to shut down.")
    try:
        while server_thread.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n[J.A.R.V.I.S. HUD] Shutting down.")
    finally:
        server.should_exit = True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
