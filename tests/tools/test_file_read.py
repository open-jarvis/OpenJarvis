"""Tests for the file_read tool."""

from __future__ import annotations

import pytest

from openjarvis.tools.file_read import FileReadTool


class TestFileReadTool:
    def test_spec(self):
        tool = FileReadTool()
        assert tool.spec.name == "file_read"
        assert tool.spec.category == "filesystem"

    def test_no_path(self):
        tool = FileReadTool()
        result = tool.execute(path="")
        assert result.success is False

    def test_file_not_found(self):
        tool = FileReadTool()
        result = tool.execute(path="/nonexistent/file.txt")
        assert result.success is False
        assert "File not found" in result.content

    def test_read_file(self, tmp_path):
        f = tmp_path / "test.txt"
        f.write_text("hello world\nsecond line\n", encoding="utf-8")
        tool = FileReadTool()
        result = tool.execute(path=str(f))
        assert result.success is True
        assert "hello world" in result.content
        assert result.metadata["size_bytes"] > 0

    def test_max_lines(self, tmp_path):
        f = tmp_path / "test.txt"
        f.write_text("line1\nline2\nline3\nline4\n", encoding="utf-8")
        tool = FileReadTool()
        result = tool.execute(path=str(f), max_lines=2)
        assert result.success is True
        assert "line1" in result.content
        assert "line2" in result.content
        assert "line3" not in result.content

    def test_allowed_dirs_blocks(self, tmp_path):
        f = tmp_path / "secret.txt"
        f.write_text("secret data", encoding="utf-8")
        tool = FileReadTool(allowed_dirs=["/some/other/dir"])
        result = tool.execute(path=str(f))
        assert result.success is False
        assert "Access denied" in result.content

    def test_allowed_dirs_permits(self, tmp_path):
        f = tmp_path / "ok.txt"
        f.write_text("ok data", encoding="utf-8")
        tool = FileReadTool(allowed_dirs=[str(tmp_path)])
        result = tool.execute(path=str(f))
        assert result.success is True
        assert "ok data" in result.content

    def test_directory_not_file(self, tmp_path):
        tool = FileReadTool()
        result = tool.execute(path=str(tmp_path))
        assert result.success is False
        assert "Not a file" in result.content

    def test_blocks_env_file(self, tmp_path):
        f = tmp_path / ".env"
        f.write_text("SECRET=foo", encoding="utf-8")
        tool = FileReadTool()
        result = tool.execute(path=str(f))
        assert result.success is False
        assert "sensitive" in result.content.lower()

    def test_blocks_pem_file(self, tmp_path):
        f = tmp_path / "server.pem"
        f.write_text("-----BEGIN CERTIFICATE-----", encoding="utf-8")
        tool = FileReadTool()
        result = tool.execute(path=str(f))
        assert result.success is False
        assert "sensitive" in result.content.lower()

    def test_blocks_credentials_json(self, tmp_path):
        f = tmp_path / "credentials.json"
        f.write_text('{"token": "abc"}', encoding="utf-8")
        tool = FileReadTool()
        result = tool.execute(path=str(f))
        assert result.success is False
        assert "sensitive" in result.content.lower()

    @pytest.mark.parametrize(
        "alias_name,target_name", [("notes.txt", ".env"), (".env", "notes.txt")]
    )
    def test_blocks_symlink_alias_to_sensitive_file(
        self, tmp_path, alias_name, target_name
    ):
        sensitive = tmp_path / target_name
        sensitive.write_text("SECRET=foo", encoding="utf-8")
        alias = tmp_path / alias_name
        try:
            alias.symlink_to(sensitive)
        except OSError:
            pytest.skip("filesystem does not permit creating symlinks")

        result = FileReadTool().execute(path=str(alias))

        assert result.success is False
        assert "sensitive" in result.content.lower()
        assert "SECRET=foo" not in result.content

    def test_allows_normal_py_files(self, tmp_path):
        f = tmp_path / "main.py"
        f.write_text("print('hello')", encoding="utf-8")
        tool = FileReadTool()
        result = tool.execute(path=str(f))
        assert result.success is True


def test_read_only_dirs_can_be_read(tmp_path):
    work = tmp_path / "work"
    archive = tmp_path / "archive"
    other = tmp_path / "other"
    for d in (work, archive, other):
        d.mkdir()
    (archive / "conv.md").write_text("souvenir", encoding="utf-8")
    (other / "x.md").write_text("non", encoding="utf-8")
    tool = FileReadTool(allowed_dirs=[str(work)], read_only_dirs=[str(archive)])

    assert tool.execute(path=str(archive / "conv.md")).content == "souvenir"
    assert not tool.execute(path=str(other / "x.md")).success


def test_file_tool_kwargs_gives_read_only_dirs_to_file_read_only(tmp_path):
    from types import SimpleNamespace

    from openjarvis.tools._paths import file_tool_kwargs

    cfg = SimpleNamespace(
        security=SimpleNamespace(
            allowed_dirs=[str(tmp_path / "w")], read_only_dirs=[str(tmp_path / "r")]
        )
    )
    assert file_tool_kwargs("file_read", cfg)["read_only_dirs"] == [str(tmp_path / "r")]
    assert "read_only_dirs" not in file_tool_kwargs("file_write", cfg)
