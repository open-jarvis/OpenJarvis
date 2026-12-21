"""Tests for the apply_patch tool."""

from __future__ import annotations

import os

import pytest

from openjarvis.tools.apply_patch import ApplyPatchTool
from openjarvis.tools.request_context import request_context


class TestApplyPatchTool:
    def test_spec(self):
        tool = ApplyPatchTool()
        assert tool.spec.name == "apply_patch"
        assert tool.spec.category == "filesystem"
        assert "file:write" in tool.spec.required_capabilities

    def test_no_patch_provided(self):
        tool = ApplyPatchTool()
        result = tool.execute(patch="")
        assert result.success is False
        assert "No patch provided" in result.content

    def test_scheduled_lane_cannot_patch_memory_file(self, tmp_path):
        f = tmp_path / "MEMORY.md"
        f.write_text("existing\n", encoding="utf-8")
        patch = "--- a/MEMORY.md\n+++ b/MEMORY.md\n@@ -1 +1 @@\n-existing\n+scheduled\n"
        with request_context(
            requester_id="rest:local",
            lane="scheduled",
        ):
            result = ApplyPatchTool().execute(
                patch=patch,
                path=str(f),
                backup=False,
            )
        assert result.success is False
        assert f.read_text(encoding="utf-8") == "existing\n"

    def test_implicit_local_cannot_patch_memory_file(self, tmp_path):
        f = tmp_path / "MEMORY.md"
        f.write_text("existing\n", encoding="utf-8")
        patch = (
            "--- a/MEMORY.md\n"
            "+++ b/MEMORY.md\n"
            "@@ -1 +1 @@\n"
            "-existing\n"
            "+model inferred fact\n"
        )
        with request_context(
            requester_id="rest:local",
            lane="interactive",
            explicit_memory_write=False,
        ):
            result = ApplyPatchTool().execute(
                patch=patch,
                path=str(f),
                backup=False,
            )
        assert result.success is False
        assert f.read_text(encoding="utf-8") == "existing\n"

    def test_symlink_alias_cannot_patch_memory_file(self, tmp_path):
        memory = tmp_path / "MEMORY.md"
        memory.write_text("existing\n", encoding="utf-8")
        alias = tmp_path / "notes.txt"
        try:
            alias.symlink_to(memory)
        except OSError:
            pytest.skip("filesystem does not permit symlinks")
        patch = "--- a/notes.txt\n+++ b/notes.txt\n@@ -1 +1 @@\n-existing\n+symlink\n"
        with request_context(
            requester_id="telegram:user:111",
            lane="interactive",
        ):
            result = ApplyPatchTool().execute(
                patch=patch,
                path=str(alias),
                backup=False,
            )
        assert result.success is False
        assert memory.read_text(encoding="utf-8") == "existing\n"

    def test_simple_one_hunk_patch(self, tmp_path):
        f = tmp_path / "hello.txt"
        f.write_text("line1\nline2\nline3\n", encoding="utf-8")
        patch = (
            "--- a/hello.txt\n"
            "+++ b/hello.txt\n"
            "@@ -1,3 +1,3 @@\n"
            " line1\n"
            "-line2\n"
            "+line2_modified\n"
            " line3\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f), backup=False)
        assert result.success is True
        assert result.metadata["hunks_applied"] == 1
        content = f.read_text(encoding="utf-8")
        assert "line2_modified" in content
        assert "line2\n" not in content

    def test_multi_hunk_patch(self, tmp_path):
        f = tmp_path / "multi.txt"
        f.write_text(
            "alpha\nbeta\ngamma\ndelta\nepsilon\nzeta\neta\ntheta\n",
            encoding="utf-8",
        )
        patch = (
            "--- a/multi.txt\n"
            "+++ b/multi.txt\n"
            "@@ -1,3 +1,3 @@\n"
            " alpha\n"
            "-beta\n"
            "+BETA\n"
            " gamma\n"
            "@@ -6,3 +6,3 @@\n"
            " zeta\n"
            "-eta\n"
            "+ETA\n"
            " theta\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f), backup=False)
        assert result.success is True
        assert result.metadata["hunks_applied"] == 2
        content = f.read_text(encoding="utf-8")
        assert "BETA" in content
        assert "ETA" in content
        assert "beta" not in content
        lines = content.splitlines()
        assert "eta" not in lines

    def test_context_mismatch_error(self, tmp_path):
        f = tmp_path / "mismatch.txt"
        f.write_text("aaa\nbbb\nccc\n", encoding="utf-8")
        patch = (
            "--- a/mismatch.txt\n"
            "+++ b/mismatch.txt\n"
            "@@ -1,3 +1,3 @@\n"
            " aaa\n"
            "-WRONG_CONTENT\n"
            "+replaced\n"
            " ccc\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f), backup=False)
        assert result.success is False
        assert "mismatch" in result.content.lower()

    def test_backup_creation(self, tmp_path):
        f = tmp_path / "backup_me.txt"
        f.write_text("original\ncontent\n", encoding="utf-8")
        patch = (
            "--- a/backup_me.txt\n"
            "+++ b/backup_me.txt\n"
            "@@ -1,2 +1,2 @@\n"
            " original\n"
            "-content\n"
            "+new_content\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f), backup=True)
        assert result.success is True
        assert "backup_path" in result.metadata
        bak = tmp_path / "backup_me.txt.bak"
        assert bak.exists()
        assert bak.read_text(encoding="utf-8") == "original\ncontent\n"
        assert "new_content" in f.read_text(encoding="utf-8")

    def test_backup_disabled(self, tmp_path):
        f = tmp_path / "no_bak.txt"
        f.write_text("hello\nworld\n", encoding="utf-8")
        patch = (
            "--- a/no_bak.txt\n"
            "+++ b/no_bak.txt\n"
            "@@ -1,2 +1,2 @@\n"
            "-hello\n"
            "+goodbye\n"
            " world\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f), backup=False)
        assert result.success is True
        assert "backup_path" not in result.metadata
        bak = tmp_path / "no_bak.txt.bak"
        assert not bak.exists()

    def test_blocks_sensitive_files(self, tmp_path):
        f = tmp_path / ".env"
        f.write_text("SECRET=foo\n", encoding="utf-8")
        patch = "--- a/.env\n+++ b/.env\n@@ -1 +1 @@\n-SECRET=foo\n+SECRET=bar\n"
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f))
        assert result.success is False
        assert "sensitive" in result.content.lower()

    @pytest.mark.parametrize(
        "alias_name,target_name", [("notes.txt", ".env"), (".env", "notes.txt")]
    )
    @pytest.mark.parametrize("explicit_path", [True, False])
    def test_blocks_symlink_alias_to_sensitive_file(
        self, tmp_path, alias_name, target_name, explicit_path
    ):
        sensitive = tmp_path / target_name
        sensitive.write_text("SECRET=foo\n", encoding="utf-8")
        alias = tmp_path / alias_name
        try:
            alias.symlink_to(sensitive)
        except OSError:
            pytest.skip("filesystem does not permit creating symlinks")
        patch = f"--- {alias}\n+++ {alias}\n@@ -1 +1 @@\n-SECRET=foo\n+SECRET=bar\n"

        result = ApplyPatchTool().execute(
            patch=patch, path=str(alias) if explicit_path else None
        )

        assert result.success is False
        assert "sensitive" in result.content.lower()
        assert sensitive.read_text(encoding="utf-8") == "SECRET=foo\n"
        assert not alias.with_suffix(alias.suffix + ".bak").exists()

    def test_auto_detect_path_from_patch_header(self, tmp_path):
        f = tmp_path / "auto.txt"
        f.write_text("one\ntwo\nthree\n", encoding="utf-8")
        patch = (
            f"--- a/auto.txt\n+++ b/{f}\n@@ -1,3 +1,3 @@\n one\n-two\n+TWO\n three\n"
        )
        tool = ApplyPatchTool()
        # No explicit path — should auto-detect from +++ header
        result = tool.execute(patch=patch, backup=False)
        assert result.success is True
        assert "TWO" in f.read_text(encoding="utf-8")

    def test_malformed_patch(self):
        tool = ApplyPatchTool()
        result = tool.execute(patch="this is not a patch at all")
        assert result.success is False
        lower = result.content.lower()
        assert "malformed" in lower or "no hunks" in lower

    def test_file_not_found(self):
        tool = ApplyPatchTool()
        patch = (
            "--- a/nonexistent.txt\n+++ b/nonexistent.txt\n@@ -1 +1 @@\n-old\n+new\n"
        )
        result = tool.execute(patch=patch, path="/nonexistent/path/file.txt")
        assert result.success is False
        assert "not found" in result.content.lower()

    def test_addition_only_hunk(self, tmp_path):
        f = tmp_path / "add_only.txt"
        f.write_text("first\nsecond\n", encoding="utf-8")
        patch = (
            "--- a/add_only.txt\n"
            "+++ b/add_only.txt\n"
            "@@ -1,2 +1,3 @@\n"
            " first\n"
            "+inserted\n"
            " second\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f), backup=False)
        assert result.success is True
        content = f.read_text(encoding="utf-8")
        assert content == "first\ninserted\nsecond\n"

    def test_removal_only_hunk(self, tmp_path):
        f = tmp_path / "del_only.txt"
        f.write_text("keep\nremove_me\nkeep_too\n", encoding="utf-8")
        patch = (
            "--- a/del_only.txt\n"
            "+++ b/del_only.txt\n"
            "@@ -1,3 +1,2 @@\n"
            " keep\n"
            "-remove_me\n"
            " keep_too\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f), backup=False)
        assert result.success is True
        content = f.read_text(encoding="utf-8")
        assert content == "keep\nkeep_too\n"

    def test_create_new_file_from_dev_null_patch(self, tmp_path):
        new_file = tmp_path / "test_new_file.txt"
        patch = (
            "--- /dev/null\n"
            "+++ b/test_new_file.txt\n"
            "@@ -0,0 +1,2 @@\n"
            "+line one\n"
            "+line two\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(new_file))
        assert result.success is True
        assert new_file.exists()
        assert new_file.read_text(encoding="utf-8") == "line one\nline two\n"
        assert "backup_path" not in result.metadata

        def test_preserves_no_newline_marker_for_new_file(self, tmp_path):
            target = tmp_path / "no-newline.txt"
            patch = (
                "--- /dev/null\n"
                "+++ b/no-newline.txt\n"
                "@@ -0,0 +1 @@\n"
                "+single line\n"
                "\\ No newline at end of file\n"
            )

            result = ApplyPatchTool(allowed_dirs=[str(tmp_path)]).execute(
                patch=patch,
                path=str(target),
            )

            assert result.success is True
            assert target.read_text(encoding="utf-8") == "single line"

        nested_file = tmp_path / "sub" / "dir" / "created.txt"
        patch = (
            f"--- /dev/null\n+++ b/{nested_file}\n@@ -0,0 +1,1 @@\n+created content\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch)
        assert result.success is True
        assert nested_file.exists()
        assert nested_file.read_text(encoding="utf-8") == "created content\n"

    def test_patch_empty_file_with_old_start_zero(self, tmp_path):
        empty_file = tmp_path / "empty.txt"
        empty_file.write_text("", encoding="utf-8")
        patch = (
            "--- a/empty.txt\n"
            "+++ b/empty.txt\n"
            "@@ -0,0 +1,2 @@\n"
            "+first line\n"
            "+second line\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(empty_file), backup=True)
        assert result.success is True
        assert empty_file.read_text(encoding="utf-8") == "first line\nsecond line\n"
        bak = tmp_path / "empty.txt.bak"
        assert bak.exists()
        assert bak.read_text(encoding="utf-8") == ""

    def test_create_file_crlf_line_endings(self, tmp_path):
        target = tmp_path / "crlf_new.txt"
        patch = (
            "--- /dev/null\r\n"
            "+++ b/crlf_new.txt\r\n"
            "@@ -0,0 +1,2 @@\r\n"
            "+line1\r\n"
            "+line2\r\n"
        )
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(target), backup=False)
        assert result.success is True
        with open(target, "rb") as f:
            raw_bytes = f.read()
        assert raw_bytes == b"line1\r\nline2\r\n"

    @pytest.mark.parametrize(
        "header",
        [
            "--- /dev/null\n",
            "--- a/dev/null\n",
            "--- /dev/null\t2026-01-01 00:00:00.000000000 +0000\n",
            "--- dev/null\n",
        ],
    )
    def test_create_new_file_dev_null_variants(self, tmp_path, header):
        f = tmp_path / "variant.txt"
        patch = f"{header}+++ b/variant.txt\n@@ -0,0 +1,1 @@\n+variant content\n"
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(f), backup=False)
        assert result.success is True
        assert f.read_text(encoding="utf-8") == "variant content\n"

    def test_create_sensitive_file_blocked(self, tmp_path):
        env_file = tmp_path / ".env"
        patch = "--- /dev/null\n+++ b/.env\n@@ -0,0 +1,1 @@\n+SECRET=123\n"
        tool = ApplyPatchTool()
        result = tool.execute(patch=patch, path=str(env_file))
        assert result.success is False
        assert "sensitive" in result.content.lower()
        assert not env_file.exists()

    def test_creation_patch_does_not_modify_existing_file(self, tmp_path):
        target = tmp_path / "existing.txt"
        target.write_text("original content\n", encoding="utf-8")
        patch = "--- /dev/null\n+++ b/existing.txt\n@@ -0,0 +1 @@\n+new content\n"

        result = ApplyPatchTool().execute(patch=patch, path=str(target))

        assert result.success is False
        assert "already exists" in result.content
        assert target.read_text(encoding="utf-8") == "original content\n"
        assert not (tmp_path / "existing.txt.bak").exists()

    def test_creation_preserves_file_created_by_another_writer(
        self, tmp_path, monkeypatch
    ):
        target = tmp_path / "raced.txt"
        real_os_open = os.open
        raced = {"created": False}

        def racing_open(path, flags, mode=0o777, *, dir_fd=None):
            if (
                not raced["created"]
                and os.fspath(path) == target.name
                and dir_fd is not None
            ):
                raced["created"] = True
                target.write_text("another writer\n", encoding="utf-8")
            return real_os_open(path, flags, mode, dir_fd=dir_fd)

        monkeypatch.setattr(os, "open", racing_open)
        patch = "--- /dev/null\n+++ b/raced.txt\n@@ -0,0 +1 @@\n+new content\n"

        result = ApplyPatchTool().execute(patch=patch, path=str(target))

        assert result.success is False
        assert target.read_text(encoding="utf-8") == "another writer\n"

    @pytest.mark.parametrize(
        "old_start,expected",
        [
            (0, "inserted\none\ntwo\n"),
            (1, "one\ninserted\ntwo\n"),
            (2, "one\ntwo\ninserted\n"),
        ],
    )
    def test_insertion_only_hunk_uses_boundary_position(
        self, tmp_path, old_start, expected
    ):
        target = tmp_path / "insert.txt"
        target.write_text("one\ntwo\n", encoding="utf-8")
        patch = (
            "--- a/insert.txt\n+++ b/insert.txt\n"
            f"@@ -{old_start},0 +{old_start + 1} @@\n+inserted\n"
        )

        result = ApplyPatchTool().execute(patch=patch, path=str(target), backup=False)

        assert result.success is True, result.content
        assert target.read_text(encoding="utf-8") == expected

    def test_multiple_insertion_hunks_account_for_offset(self, tmp_path):
        target = tmp_path / "multiple.txt"
        target.write_text("one\ntwo\n", encoding="utf-8")
        patch = (
            "--- a/multiple.txt\n+++ b/multiple.txt\n"
            "@@ -0,0 +1 @@\n+head\n@@ -2,0 +4 @@\n+tail\n"
        )

        result = ApplyPatchTool().execute(patch=patch, path=str(target), backup=False)

        assert result.success is True, result.content
        assert target.read_text(encoding="utf-8") == "head\none\ntwo\ntail\n"

    def test_existing_crlf_file_preserves_endings_with_lf_patch(self, tmp_path):
        target = tmp_path / "existing-crlf.txt"
        target.write_bytes(b"one\r\ntwo\r\n")
        patch = "@@ -1,2 +1,2 @@\n one\n-two\n+three\n"

        result = ApplyPatchTool().execute(patch=patch, path=str(target), backup=False)

        assert result.success is True, result.content
        assert target.read_bytes() == b"one\r\nthree\r\n"

    def test_headerless_empty_source_patch_creates_file(self, tmp_path):
        target = tmp_path / "headerless.txt"
        patch = "@@ -0,0 +1 @@\n+created\n"

        result = ApplyPatchTool().execute(patch=patch, path=str(target))

        assert result.success is True, result.content
        assert target.read_text(encoding="utf-8") == "created\n"

    def test_rejects_path_outside_allowed_dirs(self, tmp_path):
        allowed = tmp_path / "allowed"
        outside = tmp_path / "outside.txt"
        allowed.mkdir()
        outside.write_text("before\n", encoding="utf-8")
        patch = "@@ -1 +1 @@\n-before\n+after\n"

        result = ApplyPatchTool(allowed_dirs=[str(allowed)]).execute(
            patch=patch,
            path=str(outside),
            backup=False,
        )

        assert result.success is False
        assert "outside allowed directories" in result.content
        assert outside.read_text(encoding="utf-8") == "before\n"

    def test_rejects_non_sensitive_symlink_alias(self, tmp_path):
        target = tmp_path / "target.txt"
        target.write_text("before\n", encoding="utf-8")
        alias = tmp_path / "alias.txt"
        try:
            alias.symlink_to(target)
        except OSError:
            pytest.skip("filesystem does not permit symlinks")
        patch = "@@ -1 +1 @@\n-before\n+after\n"

        result = ApplyPatchTool(allowed_dirs=[str(tmp_path)]).execute(
            patch=patch,
            path=str(alias),
            backup=False,
        )

        assert result.success is False
        assert "symlink" in result.content.lower()
        assert target.read_text(encoding="utf-8") == "before\n"

    def test_symlink_swap_during_existing_patch_read_is_rejected(
        self, tmp_path, monkeypatch
    ):
        target = tmp_path / "raced.txt"
        target.write_text("before\n", encoding="utf-8")
        outside = tmp_path / "outside.txt"
        outside.write_text("outside unchanged\n", encoding="utf-8")
        patch = "@@ -1 +1 @@\n-before\n+after\n"
        real_os_open = os.open

        def racing_open(path, flags, mode=0o777, *, dir_fd=None):
            if os.fspath(path) == target.name and dir_fd is not None:
                if not target.is_symlink():
                    target.symlink_to(outside)
            return real_os_open(path, flags, mode, dir_fd=dir_fd)

        monkeypatch.setattr(os, "open", racing_open)

        result = ApplyPatchTool(allowed_dirs=[str(tmp_path)]).execute(
            patch=patch,
            path=str(target),
            backup=False,
        )

        assert result.success is False
        assert outside.read_text(encoding="utf-8") == "outside unchanged\n"

    def test_rejects_symlink_backup_without_modifying_target(self, tmp_path):
        target = tmp_path / "backup-race.txt"
        target.write_text("before\n", encoding="utf-8")
        outside = tmp_path / "outside.txt"
        outside.write_text("outside unchanged\n", encoding="utf-8")
        bak = tmp_path / "backup-race.txt.bak"
        try:
            bak.symlink_to(outside)
        except OSError:
            pytest.skip("filesystem does not permit symlinks")
        patch = "@@ -1 +1 @@\n-before\n+after\n"

        result = ApplyPatchTool(allowed_dirs=[str(tmp_path)]).execute(
            patch=patch,
            path=str(target),
            backup=True,
        )

        assert result.success is False
        assert target.read_text(encoding="utf-8") == "before\n"
        assert outside.read_text(encoding="utf-8") == "outside unchanged\n"

    def test_existing_patch_rejects_concurrent_metadata_change(
        self,
        tmp_path,
    ):
        import time

        import openjarvis.tools.apply_patch as apply_patch_module

        target = tmp_path / "concurrent-edit.txt"
        target.write_text("before\n", encoding="utf-8")
        original_stat = target.stat()
        time.sleep(0.01)
        target.write_text("another writer\n", encoding="utf-8")

        with pytest.raises(RuntimeError, match="changed"):
            apply_patch_module._write_existing_nofollow(
                target,
                None,
                original_stat,
                "stale patched content\n",
            )
        assert target.read_text(encoding="utf-8") == "another writer\n"

    def test_portable_backup_rejects_symlink(
        self,
        tmp_path,
        monkeypatch,
    ):
        import openjarvis.tools.apply_patch as apply_patch_module

        target = tmp_path / "portable-backup.txt"
        target.write_text("before\n", encoding="utf-8")
        outside = tmp_path / "outside.txt"
        outside.write_text("outside unchanged\n", encoding="utf-8")
        bak = tmp_path / "portable-backup.txt.bak"
        try:
            bak.symlink_to(outside)
        except OSError:
            pytest.skip("filesystem does not permit symlinks")
        monkeypatch.setattr(
            apply_patch_module,
            "_open_directory_chain",
            lambda *args, **kwargs: None,
        )

        result = ApplyPatchTool(allowed_dirs=[str(tmp_path)]).execute(
            patch="@@ -1 +1 @@\n-before\n+after\n",
            path=str(target),
            backup=True,
        )

        assert result.success is False
        assert target.read_text(encoding="utf-8") == "before\n"
        assert outside.read_text(encoding="utf-8") == "outside unchanged\n"
