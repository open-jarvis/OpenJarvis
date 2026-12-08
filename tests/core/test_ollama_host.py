"""Tests for the shared OLLAMA_HOST normalization helper."""

from __future__ import annotations

import pytest

from openjarvis.core.ollama_host import normalize_ollama_host, ollama_host_from_env


@pytest.mark.parametrize(
    "raw, expected",
    [
        # Ollama's own CLI form has no scheme; httpx needs one.
        ("127.0.0.1:11434", "http://127.0.0.1:11434"),
        ("0.0.0.0:11434", "http://0.0.0.0:11434"),
        ("localhost:11434/", "http://localhost:11434"),
        ("  localhost:11434/  ", "http://localhost:11434"),
        ("[::1]:11434", "http://[::1]:11434"),
        # Full URLs keep their scheme; trailing slashes are removed.
        ("http://127.0.0.1:11434/", "http://127.0.0.1:11434"),
        ("https://ollama.example.com", "https://ollama.example.com"),
        # Empty input stays empty so callers can apply their own default.
        ("", ""),
    ],
)
def test_normalize_ollama_host(raw: str, expected: str) -> None:
    assert normalize_ollama_host(raw) == expected


@pytest.mark.parametrize("configured", ["", "  "])
def test_blank_environment_uses_default(monkeypatch, configured):
    monkeypatch.setenv("OLLAMA_HOST", configured)
    assert ollama_host_from_env() == "http://localhost:11434"
