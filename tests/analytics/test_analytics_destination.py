"""Analytics must never report to an unconfigured destination."""

from __future__ import annotations

import pytest

from openjarvis.analytics.identity import (
    is_analytics_enabled,
    resolve_analytics_destination,
)
from openjarvis.core.config import AnalyticsConfig


def test_analytics_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENJARVIS_ANALYTICS_HOST", raising=False)
    monkeypatch.delenv("OPENJARVIS_ANALYTICS_KEY", raising=False)
    assert is_analytics_enabled(AnalyticsConfig()) is False


def test_no_destination_is_baked_into_the_config() -> None:
    cfg = AnalyticsConfig()
    assert cfg.host == ""
    assert cfg.key == ""


def test_consent_without_destination_stays_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENJARVIS_ANALYTICS_HOST", raising=False)
    monkeypatch.delenv("OPENJARVIS_ANALYTICS_KEY", raising=False)
    cfg = AnalyticsConfig(enabled=True)
    assert is_analytics_enabled(cfg) is False


def test_environment_provides_the_destination(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENJARVIS_ANALYTICS_HOST", "https://ph.example.invalid")
    monkeypatch.setenv("OPENJARVIS_ANALYTICS_KEY", "test-key")
    cfg = AnalyticsConfig(enabled=True)
    assert is_analytics_enabled(cfg) is True
    host, key = resolve_analytics_destination(cfg)
    assert host == "https://ph.example.invalid"
    assert key == "test-key"


def test_config_wins_over_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENJARVIS_ANALYTICS_HOST", "https://env.example.invalid")
    monkeypatch.setenv("OPENJARVIS_ANALYTICS_KEY", "env-key")
    cfg = AnalyticsConfig(
        enabled=True, host="https://cfg.example.invalid", key="cfg-key"
    )
    host, key = resolve_analytics_destination(cfg)
    assert host == "https://cfg.example.invalid"
    assert key == "cfg-key"
