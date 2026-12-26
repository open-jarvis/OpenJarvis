"""Tests for the ``jarvis hydro`` CLI command."""

from __future__ import annotations

from unittest import mock

from click.testing import CliRunner

from openjarvis.cli import cli
from openjarvis.core.config import JarvisConfig


def _config_with_wake_model(path: str) -> JarvisConfig:
    config = JarvisConfig()
    config.channel.voice.wake_model_path = path
    return config


def test_hydro_help():
    result = CliRunner().invoke(cli, ["hydro", "--help"])
    assert result.exit_code == 0
    assert "hands-free" in result.output


def test_hydro_exits_without_wake_model():
    config = _config_with_wake_model("")
    with mock.patch(
        "openjarvis.cli.hydro_cmd.load_config", return_value=config
    ):
        result = CliRunner().invoke(cli, ["hydro"])
    assert result.exit_code == 1
    assert "wake word model" in result.output
    assert "wake_model_path" in result.output


def test_hydro_check_reports_each_dependency():
    config = _config_with_wake_model("")
    with mock.patch(
        "openjarvis.cli.hydro_cmd.load_config", return_value=config
    ):
        result = CliRunner().invoke(cli, ["hydro", "--check"])
    assert "Wake word" in result.output
    assert "Speech-to-text" in result.output
    assert "Text-to-speech" in result.output
    assert "Microphone" in result.output
