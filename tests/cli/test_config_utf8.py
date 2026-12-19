"""CLI commands that edit ``config.toml`` must read and write it as UTF-8.

``Path.read_text()`` / ``write_text()`` without ``encoding=`` use the locale
codec, which is cp1252 on a default Windows install. ``core.config`` loads the
file as UTF-8, so a non-UTF-8 default either crashes the command on read or
leaves a file the loader cannot parse after a write.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from openjarvis.cli import cli

_READ_TEXT = Path.read_text
_WRITE_TEXT = Path.write_text

# U+2764 encodes to E2 9D A4 in UTF-8; 0x9D is undefined in cp1252.
_NON_CP1252_COMMENT = "# my assistant ❤\n"


def _read_utf8(path: Path) -> str:
    """Decode as strict UTF-8, ignoring platform newline translation."""
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


@pytest.fixture(autouse=True)
def _cp1252_locale(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make ``Path.read_text`` / ``write_text`` default to cp1252."""

    def read_text(path, encoding=None, errors=None, newline=None):
        return _READ_TEXT(path, encoding=encoding or "cp1252", errors=errors)

    def write_text(path, data, encoding=None, errors=None, newline=None):
        return _WRITE_TEXT(
            path, data, encoding=encoding or "cp1252", errors=errors, newline=newline
        )

    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(Path, "write_text", write_text)


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_bytes(
        (_NON_CP1252_COMMENT + '[server.auth]\napi_key = "old"\n').encode("utf-8")
    )
    return path


def test_auth_create_key_preserves_utf8_config(config_path: Path) -> None:
    with (
        patch("openjarvis.cli.auth_cmd.get_config_path", return_value=config_path),
        patch(
            "openjarvis.cli.auth_cmd.get_config_dir",
            return_value=config_path.parent,
        ),
    ):
        result = CliRunner().invoke(cli, ["auth", "create-key"])

    assert result.exit_code == 0, result.output
    text = _read_utf8(config_path)
    assert text.startswith(_NON_CP1252_COMMENT)
    assert 'api_key = "old"' not in text


def test_auth_revoke_updates_single_quoted_toml_key(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        "[server.auth]\napi_key = 'oj_sk_single_quoted'\n",
        encoding="utf-8",
    )
    with patch("openjarvis.cli.auth_cmd.get_config_path", return_value=config_path):
        result = CliRunner().invoke(cli, ["auth", "revoke-key"])

    assert result.exit_code == 0, result.output
    import tomlkit

    document = tomlkit.parse(config_path.read_text(encoding="utf-8"))
    assert document["server"]["auth"]["api_key"] == ""
    assert "oj_sk_single_quoted" not in config_path.read_text(encoding="utf-8")


def test_auth_revoke_without_config_warns_about_environment_key(
    tmp_path: Path,
    monkeypatch,
) -> None:
    missing = tmp_path / "missing.toml"
    monkeypatch.setenv("OPENJARVIS_CONFIG", str(missing))
    monkeypatch.setenv("OPENJARVIS_API_KEY", "oj_sk_env_active")

    result = CliRunner().invoke(cli, ["auth", "revoke-key"])

    assert result.exit_code == 0, result.output
    assert "No config file found" in result.output
    assert "OPENJARVIS_API_KEY" in result.output
    assert "restart" in result.output.lower()


def test_auth_revoke_without_auth_section_warns_about_environment_key(
    tmp_path: Path,
    monkeypatch,
) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text("[server]\nport = 8000\n", encoding="utf-8")
    monkeypatch.setenv("OPENJARVIS_CONFIG", str(config_path))
    monkeypatch.setenv("OPENJARVIS_API_KEY", "oj_sk_env_active")

    result = CliRunner().invoke(cli, ["auth", "revoke-key"])

    assert result.exit_code == 0, result.output
    assert "No API key found in config" in result.output
    assert "OPENJARVIS_API_KEY" in result.output
    assert "restart" in result.output.lower()


def test_auth_revoke_malformed_toml_fails_closed(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        "[server.auth\napi_key = 'unterminated'\n",
        encoding="utf-8",
    )
    with patch("openjarvis.cli.auth_cmd.get_config_path", return_value=config_path):
        result = CliRunner().invoke(cli, ["auth", "revoke-key"])

    assert result.exit_code != 0
    assert "Could not parse config TOML" in result.output
    assert "unterminated" not in result.output


def test_auth_create_updates_single_quoted_toml_key(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        "[server.auth]\napi_key = 'oj_sk_old'\n",
        encoding="utf-8",
    )
    with (
        patch("openjarvis.cli.auth_cmd.get_config_path", return_value=config_path),
        patch("openjarvis.cli.auth_cmd.get_config_dir", return_value=tmp_path),
    ):
        result = CliRunner().invoke(cli, ["auth", "create-key"])

    assert result.exit_code == 0, result.output
    import tomlkit

    document = tomlkit.parse(config_path.read_text(encoding="utf-8"))
    value = str(document["server"]["auth"]["api_key"])
    assert value.startswith("oj_sk_")
    assert value != "oj_sk_old"


def test_auth_revoke_key_preserves_utf8_config(config_path: Path) -> None:
    with patch("openjarvis.cli.auth_cmd.get_config_path", return_value=config_path):
        result = CliRunner().invoke(cli, ["auth", "revoke-key"])

    assert result.exit_code == 0, result.output
    text = _read_utf8(config_path)
    assert text.startswith(_NON_CP1252_COMMENT)
    assert 'api_key = ""' in text


def test_auth_revoke_is_explicit_when_environment_key_overrides(
    config_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("OPENJARVIS_API_KEY", "oj_sk_env_still_active")
    with patch("openjarvis.cli.auth_cmd.get_config_path", return_value=config_path):
        result = CliRunner().invoke(cli, ["auth", "revoke-key"])

    assert result.exit_code == 0, result.output
    assert "running server does not reload" in result.output
    assert "environment key" in result.output.lower()
    assert "restart" in result.output.lower()


def test_auth_commands_honor_openjarvis_config(
    tmp_path: Path,
    monkeypatch,
) -> None:
    custom = tmp_path / "custom.toml"
    custom.write_text('[server.auth]\napi_key = "oj_sk_old"\n', encoding="utf-8")
    monkeypatch.setenv("OPENJARVIS_CONFIG", str(custom))

    created = CliRunner().invoke(cli, ["auth", "create-key"])
    assert created.exit_code == 0, created.output
    assert 'api_key = "oj_sk_' in custom.read_text(encoding="utf-8")

    revoked = CliRunner().invoke(cli, ["auth", "revoke-key"])
    assert revoked.exit_code == 0, revoked.output
    assert 'api_key = ""' in custom.read_text(encoding="utf-8")


def test_auth_create_key_warns_when_environment_key_overrides(
    config_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("OPENJARVIS_API_KEY", "oj_sk_env_old")
    with (
        patch("openjarvis.cli.auth_cmd.get_config_path", return_value=config_path),
        patch(
            "openjarvis.cli.auth_cmd.get_config_dir",
            return_value=config_path.parent,
        ),
    ):
        result = CliRunner().invoke(cli, ["auth", "create-key"])

    assert result.exit_code == 0, result.output
    assert "OPENJARVIS_API_KEY" in result.output
    assert "overrides" in result.output
    assert "Restart Jarvis" in result.output


def test_tunnel_status_reads_utf8_config(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_bytes(
        (_NON_CP1252_COMMENT + 'public_url = "https://example.test"\n').encode("utf-8")
    )

    with patch("openjarvis.cli.tunnel_cmd.DEFAULT_CONFIG_PATH", config_path):
        result = CliRunner().invoke(cli, ["tunnel", "status"])

    assert result.exit_code == 0, result.output
    assert "https://example.test" in result.output


def test_mine_init_appends_to_utf8_config(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_bytes(_NON_CP1252_COMMENT.encode("utf-8"))

    result = CliRunner().invoke(
        cli,
        [
            "mine",
            "init",
            "--provider",
            "cpu-pearl",
            "--wallet-address",
            "prl1qtestingaddr",
            "--pearld-rpc-url",
            "http://127.0.0.1:44107",
            "--pearld-rpc-user",
            "rpcuser",
            "--pearld-rpc-password-env",
            "TEST_PEARLD_PASSWORD",
        ],
        env={"OPENJARVIS_CONFIG": str(config_path)},
    )

    assert result.exit_code == 0, result.output
    text = _read_utf8(config_path)
    assert text.startswith(_NON_CP1252_COMMENT)
    assert "[mining]" in text


def test_quickstart_writes_utf8_config(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    hw = MagicMock()
    hw.platform = "linux"
    hw.cpu_brand = "Test CPU"
    hw.cpu_count = 8
    hw.ram_gb = 32
    hw.gpu = None

    with (
        patch("openjarvis.cli.quickstart_cmd.detect_hardware", return_value=hw),
        patch("openjarvis.cli.quickstart_cmd.DEFAULT_CONFIG_PATH", config_path),
        patch("openjarvis.cli.quickstart_cmd.DEFAULT_CONFIG_DIR", tmp_path),
        patch(
            "openjarvis.cli.quickstart_cmd.generate_default_toml",
            return_value=_NON_CP1252_COMMENT + "[engine]\n",
        ),
        patch("openjarvis.cli.quickstart_cmd.recommend_engine", return_value="ollama"),
        patch("openjarvis.cli.quickstart_cmd._check_engine_health", return_value=True),
        patch(
            "openjarvis.cli.quickstart_cmd._check_model_available", return_value=True
        ),
        patch("openjarvis.cli.quickstart_cmd._test_query", return_value="Hello!"),
    ):
        result = CliRunner().invoke(cli, ["quickstart"])

    assert result.exit_code == 0, result.output
    assert _read_utf8(config_path).startswith(_NON_CP1252_COMMENT)


def test_digest_schedule_preserves_utf8_config(config_path: Path) -> None:
    from openjarvis.cli.digest_cmd import _save_digest_schedule

    with patch("openjarvis.cli.digest_cmd.DEFAULT_CONFIG_PATH", config_path):
        _save_digest_schedule(enabled=True, cron="0 8 * * *")

    text = _read_utf8(config_path)
    assert text.startswith(_NON_CP1252_COMMENT)
    assert '[digest]\nenabled = true\nschedule = "0 8 * * *"' in text
