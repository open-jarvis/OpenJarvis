"""jarvis doctor warns when WhatsApp desktop data is stale or unreadable."""

from __future__ import annotations

import os
import sqlite3
import sys

import pytest

from openjarvis.cli.doctor_cmd import (
    CheckResult,
    _check_whatsapp_desktop,
    _run_all_checks,
)
from openjarvis.core.config import JarvisConfig


class _Connector:
    def __init__(self, *, connected: bool, age, error: BaseException | None):
        self._connected = connected
        self._age = age
        self._error = error

    def is_connected(self) -> bool:
        return self._connected

    def newest_message_age_hours(self):
        if self._error is not None:
            raise self._error
        return self._age


def _install(
    monkeypatch: pytest.MonkeyPatch,
    *,
    connected: bool,
    age=1.0,
    error: BaseException | None = None,
    config: JarvisConfig | None = None,
) -> None:
    holder = {"connected": connected, "age": age, "error": error}

    class _Bound(_Connector):
        def __init__(self, *args, **kwargs):
            del args, kwargs
            super().__init__(
                connected=holder["connected"],
                age=holder["age"],
                error=holder["error"],
            )

    monkeypatch.setattr(
        "openjarvis.connectors.whatsapp_desktop.WhatsAppDesktopConnector",
        _Bound,
    )
    monkeypatch.setattr(
        "openjarvis.cli.doctor_cmd._get_config",
        lambda: config if config is not None else JarvisConfig(),
    )


def _enabled_config() -> JarvisConfig:
    config = JarvisConfig()
    config.digest.enabled = True
    return config


def _text(result: CheckResult) -> str:
    return f"{result.message}\n{result.details or ''}"


def test_skips_when_root_is_absent_and_digest_is_off(monkeypatch):
    _install(monkeypatch, connected=False)
    assert _check_whatsapp_desktop() is None


def test_warns_when_newest_message_is_older_than_12_hours(monkeypatch):
    _install(monkeypatch, connected=True, age=12.01)
    result = _check_whatsapp_desktop()
    assert result is not None
    assert result.name == "WhatsApp desktop"
    assert result.status == "warn"
    assert "12" in result.message


def test_twelve_hours_is_not_stale(monkeypatch):
    _install(monkeypatch, connected=True, age=12)
    result = _check_whatsapp_desktop()
    assert result is not None
    assert result.status == "ok"


def test_recent_messages_are_ok(monkeypatch):
    _install(monkeypatch, connected=True, age=1.5)
    result = _check_whatsapp_desktop()
    assert result is not None
    assert result.status == "ok"


def test_empty_history_is_ok(monkeypatch):
    _install(monkeypatch, connected=True, age=None)
    result = _check_whatsapp_desktop()
    assert result is not None
    assert result.status == "ok"


def test_permission_error_names_the_interpreter_for_full_disk_access(monkeypatch):
    _install(monkeypatch, connected=True, error=PermissionError("denied"))
    result = _check_whatsapp_desktop()
    assert result is not None
    assert result.status == "warn"
    text = _text(result)
    assert os.path.realpath(sys.executable) in text
    assert "Full Disk Access" in text


def test_unable_to_open_database_names_the_interpreter(monkeypatch):
    _install(
        monkeypatch,
        connected=True,
        error=sqlite3.OperationalError("unable to open database file"),
    )
    result = _check_whatsapp_desktop()
    assert result is not None
    assert result.status == "warn"
    text = _text(result)
    assert os.path.realpath(sys.executable) in text
    assert "Full Disk Access" in text


def test_unrecognised_layout_warns_without_full_disk_access(monkeypatch):
    _install(
        monkeypatch,
        connected=True,
        error=sqlite3.OperationalError("no such column: ZMESSAGEDATE"),
    )
    result = _check_whatsapp_desktop()
    assert result is not None
    assert result.status == "warn"
    assert os.path.realpath(sys.executable) not in _text(result)
    assert "Full Disk Access" not in _text(result)


def test_configured_digest_checks_age_even_when_root_is_missing(monkeypatch):
    _install(monkeypatch, connected=False, age=20, config=_enabled_config())
    result = _check_whatsapp_desktop()
    assert result is not None
    assert result.status == "warn"
    assert "12" in result.message


def test_missing_database_for_a_configured_digest_is_not_a_permission_error(
    monkeypatch,
):
    _install(
        monkeypatch,
        connected=False,
        error=sqlite3.OperationalError("unable to open database file"),
        config=_enabled_config(),
    )
    result = _check_whatsapp_desktop()
    assert result is not None
    assert result.status == "warn"
    assert os.path.realpath(sys.executable) not in _text(result)


def test_run_all_checks_includes_the_stale_warning(monkeypatch):
    _install(monkeypatch, connected=True, age=13)
    monkeypatch.setattr("openjarvis.cli.doctor_cmd._probe_engines", lambda **kwargs: {})
    monkeypatch.setattr("openjarvis.cli.doctor_cmd._check_optional_deps", lambda: [])
    monkeypatch.setattr(
        "openjarvis.cli.doctor_cmd._check_speech_backend",
        lambda: CheckResult("Speech backend", "ok", "skipped"),
    )
    monkeypatch.setattr(
        "openjarvis.cli.doctor_cmd._check_nodejs",
        lambda: CheckResult("Node.js", "ok", "skipped"),
    )
    results = _run_all_checks()
    match = next(result for result in results if result.name == "WhatsApp desktop")
    assert match.status == "warn"


def test_run_all_checks_omits_whatsapp_when_it_is_not_in_use(monkeypatch):
    _install(monkeypatch, connected=False)
    monkeypatch.setattr("openjarvis.cli.doctor_cmd._probe_engines", lambda **kwargs: {})
    monkeypatch.setattr("openjarvis.cli.doctor_cmd._check_optional_deps", lambda: [])
    monkeypatch.setattr(
        "openjarvis.cli.doctor_cmd._check_speech_backend",
        lambda: CheckResult("Speech backend", "ok", "skipped"),
    )
    monkeypatch.setattr(
        "openjarvis.cli.doctor_cmd._check_nodejs",
        lambda: CheckResult("Node.js", "ok", "skipped"),
    )
    results = _run_all_checks()
    assert all(result.name != "WhatsApp desktop" for result in results)
