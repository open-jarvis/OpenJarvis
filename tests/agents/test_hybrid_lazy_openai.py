"""Startup must not import the OpenAI SDK (it costs ~0.5 s on every start)."""

from __future__ import annotations

import subprocess
import sys


def _imports_openai(module: str) -> bool:
    code = f"import sys, {module}; print('openai' in sys.modules)"
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    return out.stdout.strip().endswith("True")


def test_cli_import_does_not_load_openai() -> None:
    assert not _imports_openai("openjarvis.cli")


def test_server_import_does_not_load_openai() -> None:
    assert not _imports_openai("openjarvis.server.app")


def test_hybrid_agents_still_registered() -> None:
    code = (
        "import openjarvis.agents; from openjarvis.core.registry import "
        "AgentRegistry; print(AgentRegistry.contains('advisors'))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip().endswith("True")
