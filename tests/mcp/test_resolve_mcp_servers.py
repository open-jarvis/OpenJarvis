"""Tests for resolve_mcp_servers in openjarvis.core.config."""

from pathlib import Path

import pytest

from openjarvis.core.config import resolve_mcp_servers


class TestResolveMcpServers:
    """Unit tests for resolve_mcp_servers."""

    def test_inline_json_backwards_compat(self, tmp_path: Path) -> None:
        raw = '[{"name": "test", "url": "http://localhost"}]'
        result = resolve_mcp_servers(raw, tmp_path)
        assert result == [{"name": "test", "url": "http://localhost"}]

    def test_empty_string(self, tmp_path: Path) -> None:
        assert resolve_mcp_servers("", tmp_path) == []

    def test_single_object_inline(self, tmp_path: Path) -> None:
        raw = '{"name": "ha", "url": "http://localhost"}'
        result = resolve_mcp_servers(raw, tmp_path)
        assert result == [{"name": "ha", "url": "http://localhost"}]

    def test_non_list_result_raises(self, tmp_path: Path) -> None:
        string_file = tmp_path / "bad.json"
        string_file.write_text('"just a string"', encoding="utf-8")

        with pytest.raises(ValueError, match="must be a JSON array or object"):
            resolve_mcp_servers("bad.json", tmp_path)

    def test_file_path_loads_array(self, tmp_path: Path) -> None:
        servers_file = tmp_path / "servers.json"
        servers_file.write_text(
            '[{"name": "s1", "url": "http://a"}, {"name": "s2", "url": "http://b"}]',
            encoding="utf-8",
        )

        result = resolve_mcp_servers("servers.json", tmp_path)
        assert len(result) == 2
        assert result[0]["name"] == "s1"
        assert result[1]["name"] == "s2"

    def test_legacy_json_string_entries_are_normalized(self, tmp_path: Path) -> None:
        raw = '["{\\"name\\": \\"legacy\\", \\"url\\": \\"http://a\\"}"]'

        assert resolve_mcp_servers(raw, tmp_path) == [
            {"name": "legacy", "url": "http://a"}
        ]

    @pytest.mark.parametrize("raw", ["[1]", "[null]", '["not-json"]'])
    def test_non_object_entries_are_rejected(self, raw: str, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="entry 0"):
            resolve_mcp_servers(raw, tmp_path)

    def test_inline_environment_placeholder_expands(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.setenv("HA_MCP_URL", "http://127.0.0.1:9584/private_test")

        result = resolve_mcp_servers(
            '[{"name": "ha", "url": "${HA_MCP_URL}"}]',
            tmp_path,
        )

        assert result == [{"name": "ha", "url": "http://127.0.0.1:9584/private_test"}]

    def test_missing_environment_placeholder_fails_closed(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        monkeypatch.delenv("HA_MCP_URL", raising=False)

        with pytest.raises(ValueError, match="HA_MCP_URL"):
            resolve_mcp_servers(
                '[{"name": "ha", "url": "${HA_MCP_URL}"}]',
                tmp_path,
            )

    def test_env_file_resolves_url_command_args_and_env(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        env_file = tmp_path / "ha-mcp.env"
        env_file.write_text(
            'HA_MCP_URL="http://127.0.0.1:9584/private_test"\n'
            "HANLP_PYTHON=/opt/venv/bin/python\n"
            "HANLP_SERVER=/opt/hanlp/server.py\n"
            "HANLP_MODEL=https://example.invalid/model.zip\n",
            encoding="utf-8",
        )
        env_file.chmod(0o600)
        monkeypatch.delenv("HA_MCP_URL", raising=False)

        result = resolve_mcp_servers(
            (
                '[{"name":"ha","env_file":"ha-mcp.env","url_env":"HA_MCP_URL"},'
                '{"name":"hanlp","env_file":"ha-mcp.env",'
                '"command_env":"HANLP_PYTHON","args":["${HANLP_SERVER}"],'
                '"env":{"HANLP_MODEL":"${HANLP_MODEL}"}}]'
            ),
            tmp_path,
        )

        assert result[0] == {
            "name": "ha",
            "url": "http://127.0.0.1:9584/private_test",
        }
        assert result[1] == {
            "name": "hanlp",
            "command": "/opt/venv/bin/python",
            "args": ["/opt/hanlp/server.py"],
            "env": {"HANLP_MODEL": "https://example.invalid/model.zip"},
        }

    def test_process_environment_overrides_env_file(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        env_file = tmp_path / "ha-mcp.env"
        env_file.write_text(
            "HA_MCP_URL=http://file.invalid/private\n", encoding="utf-8"
        )
        env_file.chmod(0o600)
        monkeypatch.setenv("HA_MCP_URL", "http://process.invalid/private")

        result = resolve_mcp_servers(
            '[{"name":"ha","env_file":"ha-mcp.env","url_env":"HA_MCP_URL"}]',
            tmp_path,
        )

        assert result[0]["url"] == "http://process.invalid/private"

    def test_env_file_must_be_owner_readable(self, tmp_path: Path) -> None:
        env_file = tmp_path / "ha-mcp.env"
        env_file.write_text("HA_MCP_URL=http://localhost/private\n", encoding="utf-8")
        env_file.chmod(0o644)

        with pytest.raises(ValueError, match="owner-readable"):
            resolve_mcp_servers(
                '[{"name":"ha","env_file":"ha-mcp.env","url_env":"HA_MCP_URL"}]',
                tmp_path,
            )
