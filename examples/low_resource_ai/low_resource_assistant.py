#!/usr/bin/env python3
"""Run OpenJarvis on weak hardware with explicit local/cloud model routing.

See the example README for local, cloud, and LAN inference commands.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

try:
    from .routing import choose_route
except ImportError:  # direct execution as a script from this folder
    from routing import choose_route

DEFAULT_LOCAL_MODEL = "qwen3.5:2b"
DEFAULT_CLOUD_MODEL = "gpt-5-mini"


class HybridAssistant:
    """Lazy local/cloud Jarvis clients; only the selected engine is initialized."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self._clients: dict[str, Any] = {}

    def _client(self, route: str) -> Any:
        if route in self._clients:
            return self._clients[route]

        try:
            from openjarvis import Jarvis
        except ImportError as exc:
            raise RuntimeError(
                "OpenJarvis is not installed in this Python environment. "
                "Run this script from the OpenJarvis repository "
                "after syncing dependencies."
            ) from exc

        engine = self.args.local_engine if route == "local" else self.args.cloud_engine
        model = self.args.local_model if route == "local" else self.args.cloud_model
        kwargs: dict[str, Any] = {"engine_key": engine, "model": model}
        if self.args.config:
            kwargs["config_path"] = str(Path(self.args.config).expanduser())
        self._clients[route] = Jarvis(**kwargs)
        return self._clients[route]

    def ask(self, query: str) -> dict[str, Any]:
        from openjarvis.learning.routing.router import build_routing_context

        context = build_routing_context(query)
        decision = choose_route(
            context,
            requested_route=self.args.route,
            allow_cloud=self.args.allow_cloud,
        )

        if self.args.verbose:
            print(
                json.dumps(
                    {
                        "route": decision.route,
                        "reason": decision.reason,
                        "complexity_score": round(decision.complexity_score, 3),
                        "local_model": self.args.local_model,
                        "cloud_model": (
                            self.args.cloud_model if self.args.allow_cloud else None
                        ),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                file=sys.stderr,
            )

        try:
            return self._ask_on_route(query, decision.route)
        except Exception:
            # Fallback can only move an already-authorized cloud request down
            # to the local engine. A local-only request is never escalated.
            if decision.route != "cloud" or not self.args.fallback_local:
                raise
            print(
                "Remote request failed; falling back to the local model.",
                file=sys.stderr,
            )
            return self._ask_on_route(query, "local")

    def _ask_on_route(self, query: str, route: str) -> dict[str, Any]:
        if route == "cloud" and not self.args.allow_cloud:
            raise PermissionError("Refusing to send this prompt to a remote model.")

        client = self._client(route)
        kwargs: dict[str, Any] = {
            "max_tokens": (
                self.args.cloud_max_tokens
                if route == "cloud"
                else self.args.local_max_tokens
            ),
            "temperature": self.args.temperature,
            "context": False,
        }
        if self.args.agent:
            kwargs["agent"] = self.args.agent
            if self.args.tools:
                kwargs["tools"] = [
                    name.strip()
                    for name in self.args.tools.split(",")
                    if name.strip()
                ]
        return client.ask_full(query, **kwargs)

    def close(self) -> None:
        for client in self._clients.values():
            try:
                client.close()
            except Exception:
                pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run OpenJarvis on a low-resource computer with privacy-first "
            "model routing."
        )
    )
    parser.add_argument(
        "--query", required=True, help="Prompt to send to the assistant."
    )
    parser.add_argument("--config", help="Optional OpenJarvis config.toml path.")
    parser.add_argument("--route", choices=["auto", "local", "cloud"], default="auto")
    parser.add_argument(
        "--allow-cloud",
        action="store_true",
        help=(
            "Explicitly allow complex prompts to be sent to the configured "
            "remote model."
        ),
    )
    parser.add_argument(
        "--fallback-local",
        action="store_true",
        help=(
            "If an authorized cloud request fails, retry locally. "
            "Never escalates local to cloud."
        ),
    )
    parser.add_argument("--local-engine", default="ollama")
    parser.add_argument("--local-model", default=DEFAULT_LOCAL_MODEL)
    parser.add_argument("--cloud-engine", default="cloud")
    parser.add_argument("--cloud-model", default=DEFAULT_CLOUD_MODEL)
    parser.add_argument("--local-max-tokens", type=int, default=384)
    parser.add_argument("--cloud-max-tokens", type=int, default=1024)
    parser.add_argument("--temperature", type=float, default=0.2)
    parser.add_argument(
        "--agent",
        help=(
            "Optional OpenJarvis agent, e.g. orchestrator. Configure "
            "tools/MCP separately."
        ),
    )
    parser.add_argument(
        "--tools",
        help=(
            "Comma-separated tool names when --agent is set, "
            "e.g. calculator,web_search."
        ),
    )
    parser.add_argument("--verbose", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    for name in ("local_max_tokens", "cloud_max_tokens"):
        if getattr(args, name) <= 0:
            print(
                f"Error: --{name.replace('_', '-')} must be positive.",
                file=sys.stderr,
            )
            return 2
    if args.route == "cloud" and not args.allow_cloud:
        print("Error: --route cloud requires --allow-cloud.", file=sys.stderr)
        return 2

    assistant = HybridAssistant(args)
    try:
        result = assistant.ask(args.query)
        print(result.get("content", ""))
        if args.verbose:
            print(
                json.dumps(
                    {
                        "model": result.get("model"),
                        "engine": result.get("engine"),
                        "usage": result.get("usage", {}),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                file=sys.stderr,
            )
        return 0
    except Exception as exc:
        print(f"OpenJarvis request failed: {exc}", file=sys.stderr)
        return 1
    finally:
        assistant.close()


if __name__ == "__main__":
    raise SystemExit(main())
