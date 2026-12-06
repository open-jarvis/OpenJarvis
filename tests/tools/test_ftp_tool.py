"""The ftp tool: login (coffre or args), list, download/upload within allowed dirs."""

from __future__ import annotations

import ftplib

import pytest

from openjarvis.security import vault
from openjarvis.tools.ftp_tool import FtpTool


class FakeFTP:
    last: "FakeFTP | None" = None

    def __init__(self):
        self.logged = None
        self.pasv = None
        self.listed = None
        self.retr = None
        self.stor = None
        FakeFTP.last = self

    def connect(self, host, port, timeout=30):
        self.host, self.port = host, port

    def login(self, user, password):
        self.logged = (user, password)

    def set_pasv(self, v):
        self.pasv = v

    def retrlines(self, cmd, cb):
        self.listed = cmd
        cb("drwxr-xr-x 2 user group 4096 Jan 1 PS4")
        cb("-rw-r--r-- 1 user group 128 Jan 1 param.cfo")

    def retrbinary(self, cmd, cb):
        self.retr = cmd
        cb(b"FILEDATA")

    def storbinary(self, cmd, fh):
        self.stor = (cmd, fh.read())

    def quit(self):
        pass

    def close(self):
        pass


@pytest.fixture(autouse=True)
def patch_ftp(monkeypatch):
    monkeypatch.setattr(ftplib, "FTP", FakeFTP)
    yield


def test_list_anonymous():
    t = FtpTool(allowed_dirs=[])
    res = t.execute(action="list", host="192.168.1.50", path="/user/app")
    assert res.success and "param.cfo" in res.content
    assert FakeFTP.last.logged == ("anonymous", "anonymous@")


def test_download_into_allowed_dir(tmp_path):
    t = FtpTool(allowed_dirs=[str(tmp_path)])
    res = t.execute(
        action="download", host="h", path="/user/app/param.cfo",
    )
    assert res.success
    out = tmp_path / "param.cfo"
    assert out.read_bytes() == b"FILEDATA"


def test_download_rejects_path_outside_allowed(tmp_path):
    t = FtpTool(allowed_dirs=[str(tmp_path)])
    res = t.execute(
        action="download", host="h", path="/x", local_path="C:/Windows/evil.bin"
    )
    assert not res.success and "allowed folder" in res.content


def test_upload_requires_existing_local(tmp_path):
    t = FtpTool(allowed_dirs=[str(tmp_path)])
    res = t.execute(action="upload", host="h", path="/dest", local_path="nope.bin")
    assert not res.success and "not found" in res.content


def test_upload_sends_file(tmp_path):
    src = tmp_path / "save.bin"
    src.write_bytes(b"SAVEDATA")
    t = FtpTool(allowed_dirs=[str(tmp_path)])
    res = t.execute(action="upload", host="h", path="/dest/save.bin", local_path=str(src))
    assert res.success
    assert FakeFTP.last.stor == ("STOR /dest/save.bin", b"SAVEDATA")


def test_credential_from_coffre(monkeypatch):
    monkeypatch.setattr(vault, "is_open", lambda runner=None: True)
    values = {"PS4_USER": "kzy", "PS4_PASS": "pw"}
    monkeypatch.setattr(vault, "get", lambda name, runner=None: values.get(name))
    t = FtpTool(allowed_dirs=[])
    res = t.execute(action="list", host="h", path="/", credential="PS4")
    assert res.success
    assert FakeFTP.last.logged == ("kzy", "pw")


def test_explicit_user_password_used():
    t = FtpTool(allowed_dirs=[])
    t.execute(action="list", host="h", path="/", user="bob", password="s3cr3t")
    assert FakeFTP.last.logged == ("bob", "s3cr3t")
