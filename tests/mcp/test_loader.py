"""Regression tests for openjarvis.mcp.loader.load_mcp_tools_from_config.

Closes the gap that #461 surfaced — MCP tools were silently dropped on
`jarvis ask` and `jarvis serve` because neither path read
`config.tools.mcp.servers`. The loader is the shared helper they now
both call.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest


def _make_mcp_cfg(*, enabled=True, servers):
    """Build a duck-typed MCPConfig with enabled flag + servers JSON."""
    cfg = MagicMock()
    cfg.enabled = enabled
    cfg.servers = json.dumps(servers) if not isinstance(servers, str) else servers
    return cfg


def _fake_tool(name):
    t = MagicMock()
    t.spec.name = name
    return t


@pytest.fixture
def _mock_mcp_stack():
    """Patch MCPClient / transports / MCPToolProvider so no real I/O happens."""
    with (
        patch("openjarvis.mcp.client.MCPClient") as MockClient,
        patch("openjarvis.mcp.transport.StreamableHTTPTransport") as MockHttp,
        patch("openjarvis.mcp.transport.StdioTransport") as MockStdio,
        patch("openjarvis.tools.mcp_adapter.MCPToolProvider") as MockProvider,
    ):
        # Default: any provider discovers no tools (per-test overrides as needed)
        MockProvider.return_value.discover.return_value = []
        MockClient.return_value.initialize.return_value = None
        yield {
            "client": MockClient,
            "http": MockHttp,
            "stdio": MockStdio,
            "provider": MockProvider,
        }


class TestLoaderEarlyReturns:
    def test_disabled_returns_empty(self, _mock_mcp_stack):
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        cfg = _make_mcp_cfg(enabled=False, servers=[{"url": "http://x"}])
        tools, clients = load_mcp_tools_from_config(cfg)
        assert tools == []
        assert clients == []
        # Critical: when disabled, we don't even instantiate transports
        _mock_mcp_stack["http"].assert_not_called()

    def test_empty_servers_returns_empty(self, _mock_mcp_stack):
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        cfg = _make_mcp_cfg(enabled=True, servers=[])
        tools, clients = load_mcp_tools_from_config(cfg)
        assert tools == []
        assert clients == []

    def test_malformed_json_logs_warning_returns_empty(self, _mock_mcp_stack, caplog):
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        cfg = MagicMock()
        cfg.enabled = True
        cfg.servers = "{not valid json"
        with caplog.at_level("WARNING"):
            tools, clients = load_mcp_tools_from_config(cfg)
        assert tools == []
        assert clients == []
        assert any("parse MCP servers config" in r.message for r in caplog.records)


class TestLoaderTokenPlumbing:
    def test_token_passed_to_streamable_http(self, _mock_mcp_stack):
        """Regression for #461 — token in cfg → StreamableHTTPTransport(token=...)."""
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        cfg = _make_mcp_cfg(
            enabled=True,
            servers=[
                {
                    "name": "home-assistant",
                    "url": "http://homeassistant.local:8123/mcp",
                    "token": "ha-llat-secret",
                }
            ],
        )
        load_mcp_tools_from_config(cfg)
        _mock_mcp_stack["http"].assert_called_once_with(
            url="http://homeassistant.local:8123/mcp",
            token="ha-llat-secret",
        )

    def test_no_token_passes_none(self, _mock_mcp_stack):
        """Missing token in cfg → token=None (not 'undefined' or KeyError)."""
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        cfg = _make_mcp_cfg(
            enabled=True,
            servers=[{"name": "open", "url": "http://localhost:9583/mcp"}],
        )
        load_mcp_tools_from_config(cfg)
        _mock_mcp_stack["http"].assert_called_once_with(
            url="http://localhost:9583/mcp",
            token=None,
        )

    def test_stdio_server_does_not_get_token_kwarg(self, _mock_mcp_stack):
        """StdioTransport doesn't take a token (unix-socket auth is OOB)."""
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        cfg = _make_mcp_cfg(
            enabled=True,
            servers=[
                {"name": "local-mcp", "command": "mcp-server-foo", "args": ["--flag"]}
            ],
        )
        load_mcp_tools_from_config(cfg)
        _mock_mcp_stack["stdio"].assert_called_once_with(
            command=["mcp-server-foo", "--flag"]
        )

    def test_stdio_server_passes_environment(self, _mock_mcp_stack):
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        cfg = _make_mcp_cfg(
            enabled=True,
            servers=[
                {
                    "name": "hanlp",
                    "command": "/opt/venv/bin/python",
                    "args": ["/opt/hanlp/server.py"],
                    "env": {"HANLP_MODEL": "https://example.invalid/model.zip"},
                }
            ],
        )
        load_mcp_tools_from_config(cfg)
        _mock_mcp_stack["stdio"].assert_called_once_with(
            command=["/opt/venv/bin/python", "/opt/hanlp/server.py"],
            env={"HANLP_MODEL": "https://example.invalid/model.zip"},
        )


class TestLoaderFiltering:
    def test_allowed_names_filter_applied(self, _mock_mcp_stack):
        """allowed_names limits the returned tools to that set."""
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        _mock_mcp_stack["provider"].return_value.discover.return_value = [
            _fake_tool("alpha"),
            _fake_tool("beta"),
            _fake_tool("gamma"),
        ]
        cfg = _make_mcp_cfg(
            enabled=True,
            servers=[{"name": "x", "url": "http://x"}],
        )
        tools, _ = load_mcp_tools_from_config(cfg, allowed_names={"beta"})
        assert [t.spec.name for t in tools] == ["beta"]

    def test_include_tools_per_server(self, _mock_mcp_stack):
        """Per-server include_tools restricts to just those names."""
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        _mock_mcp_stack["provider"].return_value.discover.return_value = [
            _fake_tool("alpha"),
            _fake_tool("beta"),
        ]
        cfg = _make_mcp_cfg(
            enabled=True,
            servers=[{"name": "x", "url": "http://x", "include_tools": ["alpha"]}],
        )
        tools, _ = load_mcp_tools_from_config(cfg)
        assert [t.spec.name for t in tools] == ["alpha"]

    def test_exclude_tools_per_server(self, _mock_mcp_stack):
        """Per-server exclude_tools drops the named tools."""
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        _mock_mcp_stack["provider"].return_value.discover.return_value = [
            _fake_tool("alpha"),
            _fake_tool("beta"),
        ]
        cfg = _make_mcp_cfg(
            enabled=True,
            servers=[{"name": "x", "url": "http://x", "exclude_tools": ["alpha"]}],
        )
        tools, _ = load_mcp_tools_from_config(cfg)
        assert [t.spec.name for t in tools] == ["beta"]

    def test_duplicate_tool_name_keeps_first_server(self, _mock_mcp_stack, caplog):
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        _mock_mcp_stack["provider"].return_value.discover.side_effect = [
            [_fake_tool("shared_name")],
            [_fake_tool("shared_name")],
        ]
        cfg = _make_mcp_cfg(
            enabled=True,
            servers=[
                {"name": "first", "url": "http://first"},
                {"name": "second", "url": "http://second"},
            ],
        )
        with caplog.at_level("WARNING"):
            tools, _ = load_mcp_tools_from_config(cfg)

        assert [t.spec.name for t in tools] == ["shared_name"]
        assert any(
            "catalog collision" in record.message.lower()
            for record in caplog.records
        )

    def test_read_only_filter_keeps_only_home_assistant_reads(
        self, _mock_mcp_stack
    ):
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        _mock_mcp_stack["provider"].return_value.discover.return_value = [
            _fake_tool("ha_search"),
            _fake_tool("ha_call_write_tool"),
        ]
        cfg = _make_mcp_cfg(
            enabled=True,
            servers=[
                {
                    "name": "homeassistant",
                    "url": "http://homeassistant.local:8123/api/mcp",
                    "read_only": True,
                }
            ],
        )
        tools, _ = load_mcp_tools_from_config(cfg)

        assert [t.spec.name for t in tools] == ["ha_search"]

    def test_custom_named_api_mcp_write_is_removed_in_read_only_mode(
        self, _mock_mcp_stack
    ):
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        _mock_mcp_stack["provider"].return_value.discover.return_value = [
            _fake_tool("control_house"),
        ]
        cfg = _make_mcp_cfg(
            enabled=True,
            servers=[
                {
                    "name": "renamed-home",
                    "url": "https://ha.example.test/api/mcp",
                    "read_only": True,
                }
            ],
        )
        tools, _ = load_mcp_tools_from_config(cfg)

        assert tools == []


class TestLoaderClientLifetime:
    def test_returns_live_clients_for_caller_to_hold(self, _mock_mcp_stack):
        """Critical lifetime contract — caller must hold `clients` so
        the transports' httpx sessions stay open. (#461 adversarial
        review caught this.) The list returned MUST contain a client
        per successfully-initialized server."""
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        cfg = _make_mcp_cfg(
            enabled=True,
            servers=[
                {"name": "s1", "url": "http://x1"},
                {"name": "s2", "url": "http://x2"},
            ],
        )
        _, clients = load_mcp_tools_from_config(cfg)
        assert len(clients) == 2


class TestLoaderFailureIsolation:
    def test_one_server_failure_doesnt_abort_others(self, _mock_mcp_stack, caplog):
        """When one server's initialize() raises, the loader logs and
        moves on — the remaining servers still contribute tools."""
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        # First initialize() raises, second succeeds
        bad_client = MagicMock()
        bad_client.initialize.side_effect = RuntimeError("can't reach server")
        good_client = MagicMock()
        good_client.initialize.return_value = None
        _mock_mcp_stack["client"].side_effect = [bad_client, good_client]
        _mock_mcp_stack["provider"].return_value.discover.return_value = [
            _fake_tool("survivor")
        ]

        cfg = _make_mcp_cfg(
            enabled=True,
            servers=[
                {"name": "broken", "url": "http://broken"},
                {"name": "working", "url": "http://working"},
            ],
        )
        with caplog.at_level("WARNING"):
            tools, clients = load_mcp_tools_from_config(cfg)
        assert [t.spec.name for t in tools] == ["survivor"]
        assert len(clients) == 1
        assert any("broken" in r.message for r in caplog.records)

    def test_failed_initialize_closes_the_client(self, _mock_mcp_stack, caplog):
        """Regression for #753: a client whose initialize() fails must
        still be closed.

        ``client.initialize()`` was called before ``clients.append(client)``,
        so a failed handshake left the client out of the returned list --
        nothing the caller holds ever calls ``close()`` on it, leaking the
        underlying StdioTransport subprocess or StreamableHTTPTransport
        connection pool.
        """
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        bad_client = MagicMock()
        bad_client.initialize.side_effect = RuntimeError("handshake failed")
        _mock_mcp_stack["client"].return_value = bad_client

        cfg = _make_mcp_cfg(
            enabled=True,
            servers=[{"name": "broken", "url": "http://broken"}],
        )
        with caplog.at_level("WARNING"):
            tools, clients = load_mcp_tools_from_config(cfg)

        assert clients == []
        bad_client.close.assert_called_once()

    def test_cleanup_failure_does_not_mask_initialize_error(
        self, _mock_mcp_stack, caplog
    ):
        """The handshake remains the reported discovery failure if close fails."""
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        bad_client = MagicMock()
        bad_client.initialize.side_effect = RuntimeError("handshake failed")
        bad_client.close.side_effect = RuntimeError("cleanup failed")
        _mock_mcp_stack["client"].return_value = bad_client
        cfg = _make_mcp_cfg(
            enabled=True,
            servers=[{"name": "broken", "url": "http://broken"}],
        )

        with caplog.at_level("WARNING"):
            tools, clients = load_mcp_tools_from_config(cfg)

        assert tools == []
        assert clients == []
        bad_client.close.assert_called_once()
        messages = [record.getMessage() for record in caplog.records]
        assert any("cleanup failed" in message for message in messages)
        assert any(
            "Failed to discover MCP tools" in message and "handshake failed" in message
            for message in messages
        )


class TestLoaderServersFile:
    """``servers`` may name a JSON file, as documented and as SystemBuilder does."""

    _SERVER = {"name": "ha", "url": "https://ha.example/api/mcp", "token": "t"}

    def _write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_relative_file_resolved_against_config_dir(self, _mock_mcp_stack, tmp_path):
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        self._write(tmp_path / "mcp-servers.json", [self._SERVER])
        cfg = _make_mcp_cfg(servers="mcp-servers.json")

        load_mcp_tools_from_config(cfg, config_dir=tmp_path)

        _mock_mcp_stack["http"].assert_called_once_with(
            url="https://ha.example/api/mcp", token="t"
        )

    def test_absolute_file_path(self, _mock_mcp_stack, tmp_path):
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        path = self._write(tmp_path / "elsewhere" / "servers.json", [self._SERVER])
        cfg = _make_mcp_cfg(servers=str(path))

        load_mcp_tools_from_config(cfg, config_dir=tmp_path / "config")

        _mock_mcp_stack["http"].assert_called_once()

    def test_single_server_object_in_file_is_wrapped(self, _mock_mcp_stack, tmp_path):
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        self._write(tmp_path / "one.json", self._SERVER)
        cfg = _make_mcp_cfg(servers="one.json")

        load_mcp_tools_from_config(cfg, config_dir=tmp_path)

        _mock_mcp_stack["http"].assert_called_once()

    def test_default_config_dir_is_the_openjarvis_home(
        self, _mock_mcp_stack, tmp_path, monkeypatch
    ):
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
        self._write(tmp_path / "mcp-servers.json", [self._SERVER])
        cfg = _make_mcp_cfg(servers="mcp-servers.json")

        load_mcp_tools_from_config(cfg)

        _mock_mcp_stack["http"].assert_called_once()

    def test_missing_file_logs_warning_returns_empty(
        self, _mock_mcp_stack, tmp_path, caplog
    ):
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        cfg = _make_mcp_cfg(servers="missing.json")
        with caplog.at_level("WARNING"):
            tools, clients = load_mcp_tools_from_config(cfg, config_dir=tmp_path)

        assert (tools, clients) == ([], [])
        assert any("parse MCP servers config" in r.message for r in caplog.records)
        _mock_mcp_stack["http"].assert_not_called()

    def test_relative_path_cannot_escape_config_dir(
        self, _mock_mcp_stack, tmp_path, caplog
    ):
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        self._write(tmp_path / "outside.json", [self._SERVER])
        cfg = _make_mcp_cfg(servers="../outside.json")
        with caplog.at_level("WARNING"):
            tools, _ = load_mcp_tools_from_config(cfg, config_dir=tmp_path / "config")

        assert tools == []
        _mock_mcp_stack["http"].assert_not_called()
