"""Tests for ``jarvis harness2`` CLI."""

from __future__ import annotations

import pytest
from click.testing import CliRunner


@pytest.fixture()
def home(tmp_path, monkeypatch):
    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("OPENJARVIS_HOME", str(path))
    from openjarvis.core.config import load_config

    load_config.cache_clear()
    yield path
    load_config.cache_clear()


def test_harness2_command_registered():
    from openjarvis.cli import cli

    result = CliRunner().invoke(cli, ["harness2", "--help"])
    assert result.exit_code == 0
    for name in ("run", "status", "rollback", "enable-schedule"):
        assert name in result.output


def test_harness2_run_refused_when_disabled(home):
    from openjarvis.cli import cli

    result = CliRunner().invoke(cli, ["harness2", "run"])
    assert result.exit_code == 1
    assert "disabled" in result.output.casefold()


def test_harness2_run_force_when_disabled(home, monkeypatch):
    from unittest.mock import patch

    from openjarvis.cli import cli
    from openjarvis.learning.harness2.night import NightResult

    with patch("openjarvis.cli.harness2_cmd.Harness2NightRunner") as runner_cls:
        runner_cls.return_value.run_night.return_value = NightResult(
            outcome="skipped",
            detail="skipped:no_task",
        )
        result = CliRunner().invoke(cli, ["harness2", "run", "--force"])
    assert result.exit_code == 0
    runner_cls.return_value.run_night.assert_called_once_with(dry_night=False, force=True)


def test_harness2_status_empty_home(home):
    from openjarvis.cli import cli

    result = CliRunner().invoke(cli, ["harness2", "status"])
    assert result.exit_code == 0
    assert "disabled" in result.output.casefold() or "enabled" in result.output.casefold()
    assert "0 2 * * *" in result.output or "schedule" in result.output.casefold()