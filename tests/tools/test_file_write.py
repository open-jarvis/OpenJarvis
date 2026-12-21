"""Tests for the file_write tool."""

from __future__ import annotations

import os

import pytest

from openjarvis.tools.file_write import FileWriteTool
from openjarvis.tools.request_context import request_context


class TestFileWriteTool:
    def test_spec(self):
        tool = FileWriteTool()
        assert tool.spec.name == "file_write"
        assert tool.spec.category == "filesystem"
        assert "file:write" in tool.spec.required_capabilities

    def test_no_path(self):
        tool = FileWriteTool()
        result = tool.execute(path="", content="hello")
        assert result.success is False
        assert "No path" in result.content

    def test_no_content(self):
        tool = FileWriteTool()
        result = tool.execute(path="/tmp/test.txt")
        assert result.success is False
        assert "No content" in result.content

    def test_scheduled_lane_cannot_write_memory_file(self, tmp_path):
        f = tmp_path / "MEMORY.md"
        f.write_text("existing", encoding="utf-8")
        with request_context(
            requester_id="rest:local",
            lane="scheduled",
        ):
            result = FileWriteTool().execute(
                path=str(f),
                content="scheduled write",
            )
        assert result.success is False
        assert f.read_text(encoding="utf-8") == "existing"

    def test_channel_context_cannot_write_memory_file(self, tmp_path):
        f = tmp_path / "USER.md"
        f.write_text("existing", encoding="utf-8")
        with request_context(
            requester_id="telegram:user:111",
            lane="interactive",
        ):
            result = FileWriteTool().execute(
                path=str(f),
                content="channel write",
            )
        assert result.success is False
        assert f.read_text(encoding="utf-8") == "existing"

    def test_shared_principal_cannot_write_memory_file(self, tmp_path):
        f = tmp_path / "SOUL.md"
        f.write_text("existing", encoding="utf-8")
        with request_context(
            requester_id="rest:key:shared",
            lane="interactive",
        ):
            result = FileWriteTool().execute(
                path=str(f),
                content="shared write",
            )
        assert result.success is False
        assert f.read_text(encoding="utf-8") == "existing"

    def test_implicit_local_cannot_write_memory_file(self, tmp_path):
        f = tmp_path / "MEMORY.md"
        f.write_text("existing", encoding="utf-8")
        with request_context(
            requester_id="rest:local",
            lane="interactive",
            explicit_memory_write=False,
        ):
            result = FileWriteTool().execute(
                path=str(f),
                content="model inferred fact",
            )
        assert result.success is False
        assert f.read_text(encoding="utf-8") == "existing"

    def test_write_file(self, tmp_path):
        f = tmp_path / "test.txt"
        tool = FileWriteTool()
        result = tool.execute(path=str(f), content="hello world\n")
        assert result.success is True
        assert f.read_text(encoding="utf-8") == "hello world\n"
        assert result.metadata["size_bytes"] > 0
        assert result.metadata["path"] == str(f.resolve())

    def test_append_mode(self, tmp_path):
        f = tmp_path / "test.txt"
        f.write_text("line1\n", encoding="utf-8")
        tool = FileWriteTool()
        result = tool.execute(path=str(f), content="line2\n", mode="append")
        assert result.success is True
        assert f.read_text(encoding="utf-8") == "line1\nline2\n"

    def test_create_dirs(self, tmp_path):
        f = tmp_path / "sub" / "deep" / "test.txt"
        tool = FileWriteTool()
        result = tool.execute(
            path=str(f),
            content="nested",
            create_dirs=True,
        )
        assert result.success is True
        assert f.read_text(encoding="utf-8") == "nested"

    def test_create_dirs_false_missing_parent(self, tmp_path):
        f = tmp_path / "nonexistent" / "test.txt"
        tool = FileWriteTool()
        result = tool.execute(path=str(f), content="data")
        assert result.success is False
        assert "Parent directory does not exist" in result.content

    def test_blocks_env_file(self, tmp_path):
        f = tmp_path / ".env"
        tool = FileWriteTool()
        result = tool.execute(path=str(f), content="SECRET=foo")
        assert result.success is False
        assert "sensitive" in result.content.lower()

    def test_blocks_pem_file(self, tmp_path):
        f = tmp_path / "server.pem"
        tool = FileWriteTool()
        result = tool.execute(
            path=str(f),
            content="-----BEGIN CERTIFICATE-----",
        )
        assert result.success is False
        assert "sensitive" in result.content.lower()

    def test_blocks_credentials_json(self, tmp_path):
        f = tmp_path / "credentials.json"
        tool = FileWriteTool()
        result = tool.execute(path=str(f), content='{"token": "abc"}')
        assert result.success is False
        assert "sensitive" in result.content.lower()

    @pytest.mark.parametrize(
        "alias_name,target_name", [("notes.txt", ".env"), (".env", "notes.txt")]
    )
    @pytest.mark.parametrize("target_exists", [True, False])
    @pytest.mark.parametrize("mode", ["write", "append"])
    def test_blocks_symlink_alias_to_sensitive_file(
        self, tmp_path, alias_name, target_name, target_exists, mode
    ):
        sensitive = tmp_path / target_name
        if target_exists:
            sensitive.write_text("SECRET=foo", encoding="utf-8")
        alias = tmp_path / alias_name
        try:
            alias.symlink_to(sensitive)
        except OSError:
            pytest.skip("filesystem does not permit creating symlinks")

        result = FileWriteTool().execute(
            path=str(alias), content="SECRET=bar", mode=mode
        )

        assert result.success is False
        assert "sensitive" in result.content.lower()
        if target_exists:
            assert sensitive.read_text(encoding="utf-8") == "SECRET=foo"
        else:
            assert not sensitive.exists()

    def test_allowed_dirs_blocks(self, tmp_path):
        f = tmp_path / "test.txt"
        tool = FileWriteTool(allowed_dirs=["/some/other/dir"])
        result = tool.execute(path=str(f), content="data")
        assert result.success is False
        assert "Access denied" in result.content

    def test_allowed_dirs_permits(self, tmp_path):
        f = tmp_path / "ok.txt"
        tool = FileWriteTool(allowed_dirs=[str(tmp_path)])
        result = tool.execute(path=str(f), content="ok data")
        assert result.success is True
        assert f.read_text(encoding="utf-8") == "ok data"

    def test_file_size_limit(self, tmp_path):
        f = tmp_path / "big.txt"
        # 10 MB + 1 byte exceeds the limit
        big_content = "x" * (10_485_761)
        tool = FileWriteTool()
        result = tool.execute(path=str(f), content=big_content)
        assert result.success is False
        assert "too large" in result.content.lower()

    def test_write_creates_new_file(self, tmp_path):
        f = tmp_path / "new_file.txt"
        assert not f.exists()
        tool = FileWriteTool()
        result = tool.execute(path=str(f), content="brand new")
        assert result.success is True
        assert f.exists()
        assert f.read_text(encoding="utf-8") == "brand new"

    def test_overwrite_existing_file(self, tmp_path):
        f = tmp_path / "existing.txt"
        f.write_text("old content", encoding="utf-8")
        tool = FileWriteTool()
        result = tool.execute(path=str(f), content="new content")
        assert result.success is True
        assert f.read_text(encoding="utf-8") == "new content"

    def test_invalid_mode(self, tmp_path):
        f = tmp_path / "test.txt"
        tool = FileWriteTool()
        result = tool.execute(
            path=str(f),
            content="data",
            mode="invalid",
        )
        assert result.success is False
        assert "Invalid mode" in result.content

    def test_rejects_non_sensitive_symlink_alias(self, tmp_path):
        target = tmp_path / "target.txt"
        target.write_text("unchanged", encoding="utf-8")
        alias = tmp_path / "alias.txt"
        try:
            alias.symlink_to(target)
        except OSError:
            pytest.skip("filesystem does not permit symlinks")

        result = FileWriteTool(allowed_dirs=[str(tmp_path)]).execute(
            path=str(alias),
            content="changed",
        )

        assert result.success is False
        assert "symlink" in result.content.lower()
        assert target.read_text(encoding="utf-8") == "unchanged"

    def test_rejects_symlink_parent_outside_allowed_dirs(self, tmp_path):
        allowed = tmp_path / "allowed"
        outside = tmp_path / "outside"
        allowed.mkdir()
        outside.mkdir()
        link = allowed / "linked"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("filesystem does not permit symlinks")

        result = FileWriteTool(allowed_dirs=[str(allowed)]).execute(
            path=str(link / "new.txt"),
            content="changed",
            create_dirs=True,
        )

        assert result.success is False
        assert "outside allowed directories" in result.content
        assert not (outside / "new.txt").exists()

    def test_portable_fallback_rejects_symlink(
        self,
        tmp_path,
        monkeypatch,
    ):
        import openjarvis.tools.file_write as file_write_module

        target = tmp_path / "portable-target.txt"
        target.write_text("outside unchanged", encoding="utf-8")
        alias = tmp_path / "portable-alias.txt"
        try:
            alias.symlink_to(target)
        except OSError:
            pytest.skip("filesystem does not permit symlinks")
        monkeypatch.setattr(
            file_write_module,
            "_open_directory_chain",
            lambda *args, **kwargs: None,
        )

        result = FileWriteTool(allowed_dirs=[str(tmp_path)]).execute(
            path=str(alias),
            content="changed",
        )

        assert result.success is False
        assert "symlink" in result.content.lower()
        assert target.read_text(encoding="utf-8") == "outside unchanged"

    @pytest.mark.parametrize("mode", ["write", "append"])
    def test_symlink_swap_during_write_is_rejected(self, tmp_path, monkeypatch, mode):
        target = tmp_path / "raced.txt"
        outside = tmp_path / "outside.txt"
        outside.write_text("outside unchanged", encoding="utf-8")
        real_os_open = os.open

        def racing_open(path, flags, mode=0o777, *, dir_fd=None):
            if os.fspath(path) == target.name and dir_fd is not None:
                if not target.exists() and not target.is_symlink():
                    target.symlink_to(outside)
            return real_os_open(path, flags, mode, dir_fd=dir_fd)

        monkeypatch.setattr(os, "open", racing_open)

        result = FileWriteTool(allowed_dirs=[str(tmp_path)]).execute(
            path=str(target),
            content="attacker data",
            mode=mode,
        )

        assert result.success is False
        assert outside.read_text(encoding="utf-8") == "outside unchanged"
