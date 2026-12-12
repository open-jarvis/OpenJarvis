"""Tests for ``jarvis model pull`` multi-engine support."""

from __future__ import annotations

import io
from contextlib import closing
from unittest import mock

import httpx
import pytest
from click.testing import CliRunner
from rich.console import Console

from openjarvis.cli.model import ollama_pull
from openjarvis.core.config import JarvisConfig


class TestOllamaPull:
    """Test the extracted ollama_pull helper."""

    def test_ollama_pull_stream_error(self) -> None:
        output = io.StringIO()
        response = httpx.Response(
            200,
            request=httpx.Request("POST", "http://localhost:11434/api/pull"),
            content=(
                b'{"status":"pulling manifest"}\n'
                b'{"error":"download failed [red]disk full[/red]"}\n'
            ),
        )
        with mock.patch("httpx.stream", return_value=closing(response)):
            result = ollama_pull(
                "http://localhost:11434", "qwen3.5:2b", Console(file=output)
            )

        assert result is False
        assert "download failed [red]disk full[/red]" in output.getvalue()
        assert "Successfully pulled" not in output.getvalue()
        assert response.is_closed

    def test_ollama_pull_success(self) -> None:
        import io

        console = Console(file=io.StringIO())
        mock_lines = [
            '{"status": "pulling manifest"}',
            '{"status": "downloading", "total": 100, "completed": 100}',
            '{"status": "success"}',
        ]
        mock_resp = mock.MagicMock()
        mock_resp.raise_for_status = mock.MagicMock()
        mock_resp.iter_lines.return_value = iter(mock_lines)
        mock_resp.__enter__ = mock.MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = mock.MagicMock(return_value=False)

        with mock.patch("httpx.stream", return_value=mock_resp):
            result = ollama_pull("http://localhost:11434", "qwen3.5:2b", console)
        assert result is True

    def test_ollama_pull_connect_error(self) -> None:
        import io

        import httpx

        console = Console(file=io.StringIO())
        with mock.patch("httpx.stream", side_effect=httpx.ConnectError("refused")):
            result = ollama_pull("http://localhost:11434", "qwen3.5:2b", console)
        assert result is False


class TestPullCliMultiEngine:
    """Test the pull CLI command dispatches to correct engine."""

    def test_pull_ollama_stream_error_exits_unsuccessfully(self) -> None:
        from openjarvis.cli import cli

        response = httpx.Response(
            200,
            request=httpx.Request("POST", "http://localhost:11434/api/pull"),
            content=b'{"status":"pulling manifest"}\n{"error":"disk full"}\n',
        )
        with (
            mock.patch("openjarvis.cli.model.load_config", return_value=JarvisConfig()),
            mock.patch("httpx.stream", return_value=closing(response)),
        ):
            result = CliRunner().invoke(
                cli, ["model", "pull", "qwen3.5:2b", "--engine", "ollama"]
            )

        assert result.exit_code == 1
        assert "disk full" in result.output
        assert "Successfully pulled" not in result.output

    def test_pull_llamacpp_uses_huggingface_cli(self) -> None:
        from openjarvis.cli import cli
        from openjarvis.intelligence.model_catalog import BUILTIN_MODELS

        runner = CliRunner()
        with (
            mock.patch("openjarvis.cli.model.load_config") as mock_cfg,
            mock.patch("subprocess.run") as mock_run,
        ):
            mock_cfg.return_value.engine.default = "llamacpp"
            mock_cfg.return_value.engine.ollama_host = None
            mock_run.return_value = mock.MagicMock(returncode=0)

            result = runner.invoke(
                cli, ["model", "pull", "qwen3.5:9b", "--engine", "llamacpp"]
            )

        assert result.exit_code == 0
        assert mock_run.call_count == 2
        calls = [call.args[0] for call in mock_run.call_args_list]
        assert all("huggingface-cli" in call_args for call_args in calls)
        assert all("unsloth/Qwen3.5-9B-GGUF" in call_args for call_args in calls)
        assert any("Qwen3.5-9B-Q4_K_M.gguf" in call_args for call_args in calls)
        assert any("mmproj-F16.gguf" in call_args for call_args in calls)
        spec = next(spec for spec in BUILTIN_MODELS if spec.model_id == "qwen3.5:9b")
        assert spec.metadata["gguf_size_gb"] == 5.7
        assert spec.metadata["mmproj_size_gb"] == 0.9
        assert spec.metadata["modalities"] == ["text", "image"]

    def test_pull_mlx_uses_huggingface_cli(self) -> None:
        from openjarvis.cli import cli

        runner = CliRunner()
        with (
            mock.patch("openjarvis.cli.model.load_config") as mock_cfg,
            mock.patch("subprocess.run") as mock_run,
        ):
            mock_cfg.return_value.engine.default = "mlx"
            mock_cfg.return_value.engine.ollama_host = None
            mock_run.return_value = mock.MagicMock(returncode=0)

            result = runner.invoke(
                cli, ["model", "pull", "qwen3.5:9b", "--engine", "mlx"]
            )

        assert result.exit_code == 0
        mock_run.assert_called_once()
        call_args = mock_run.call_args[0][0]
        assert "huggingface-cli" in call_args
        assert "mlx-community/Qwen3.5-9B-MLX-4bit" in call_args

    def test_pull_llamacpp_huggingface_cli_not_found(self) -> None:
        from openjarvis.cli import cli

        runner = CliRunner()
        with (
            mock.patch("openjarvis.cli.model.load_config") as mock_cfg,
            mock.patch("subprocess.run", side_effect=FileNotFoundError),
        ):
            mock_cfg.return_value.engine.default = "llamacpp"
            mock_cfg.return_value.engine.ollama_host = None

            result = runner.invoke(
                cli, ["model", "pull", "qwen3.5:9b", "--engine", "llamacpp"]
            )

        assert result.exit_code != 0
        assert "huggingface_hub" in result.output or "pip install" in result.output


class TestSchemeLessOllamaHost:
    """OLLAMA_HOST in Ollama's own form (no scheme) must work for pull paths.

    Before the fix, httpx raised UnsupportedProtocol on these paths.
    """

    @staticmethod
    def _capture_stream(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
        seen: dict[str, str] = {}

        def fake_stream(method: str, url: str, **kwargs: object) -> closing:
            seen["url"] = url
            response = httpx.Response(
                200,
                request=httpx.Request(method, url),
                content=b'{"status": "success"}\n',
            )
            return closing(response)

        monkeypatch.setattr(httpx, "stream", fake_stream)
        return seen

    def test_pull_command_with_scheme_less_env_host(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path
    ) -> None:
        from openjarvis.cli.model import pull

        monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
        monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:11434")
        seen = self._capture_stream(monkeypatch)

        result = CliRunner().invoke(pull, ["qwen3.5:2b", "--engine", "ollama"])

        assert result.exit_code == 0, result.output
        assert seen["url"] == "http://127.0.0.1:11434/api/pull"

    def test_init_model_download_with_scheme_less_env_host(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import io

        from rich.console import Console

        from openjarvis.cli.init_cmd import _do_download

        monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:11434")
        seen = self._capture_stream(monkeypatch)

        _do_download("ollama", "qwen3.5:2b", None, Console(file=io.StringIO()))

        assert seen["url"] == "http://127.0.0.1:11434/api/pull"
