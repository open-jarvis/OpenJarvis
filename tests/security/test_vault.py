"""OpenJarvis reads the user's existing shared coffre (does not own one)."""

from __future__ import annotations

import json

import pytest

from openjarvis.security import vault


class FakeProc:
    def __init__(self, returncode=0, stdout=""):
        self.returncode = returncode
        self.stdout = stdout


@pytest.fixture(autouse=True)
def fresh_cache():
    vault.invalidate_cache()
    yield
    vault.invalidate_cache()


def meta(expires_in=3600):
    import time

    return json.dumps(
        {"expires_at": time.time() + expires_in, "expires_label": "06/12/2026 15:32:17 CET"}
    )


def router(responses):
    """Return a runner that answers by matching a substring of the remote cmd."""
    calls = []

    def runner(args, **kw):
        remote = args[-1]
        calls.append(remote)
        for needle, proc in responses:
            if needle in remote:
                return proc
        return FakeProc(returncode=1, stdout="")

    runner.calls = calls
    return runner


def test_status_open():
    r = router([("OJSPLIT", FakeProc(stdout=f"{meta()}<<<OJSPLIT>>>\n42\n"))])
    st = vault.status(runner=r)
    assert st["open"] is True
    assert st["entry_count"] == 42
    assert st["remaining_seconds"] > 0
    assert st["expires_label"].startswith("06/12/2026")


def test_status_locked_when_env_empty():
    r = router([("OJSPLIT", FakeProc(stdout=f"{meta()}<<<OJSPLIT>>>\n0\n"))])
    st = vault.status(runner=r)
    assert st["open"] is False
    assert st["entry_count"] == 0


def test_status_locked_when_expired():
    r = router([("OJSPLIT", FakeProc(stdout=f"{meta(expires_in=-5)}<<<OJSPLIT>>>\n10\n"))])
    assert vault.status(runner=r)["open"] is False


def test_status_unreachable_host():
    import subprocess

    def runner(args, **kw):
        raise subprocess.TimeoutExpired(cmd=args, timeout=8)

    st = vault.status(runner=runner)
    assert st["open"] is False and st["reachable"] is False


def test_names_only_when_open():
    r = router([
        ("OJSPLIT", FakeProc(stdout=f"{meta()}<<<OJSPLIT>>>\n3\n")),
        ("grep -oE", FakeProc(stdout="SSH_HOST\nSSH_USER\nSSH_PASS\n")),
    ])
    assert vault.names(runner=r) == ["SSH_HOST", "SSH_USER", "SSH_PASS"]


def test_names_empty_when_locked():
    r = router([("OJSPLIT", FakeProc(stdout=f"{meta()}<<<OJSPLIT>>>\n0\n"))])
    assert vault.names(runner=r) == []


def test_get_returns_only_requested_value():
    r = router([
        ("OJSPLIT", FakeProc(stdout=f"{meta()}<<<OJSPLIT>>>\n5\n")),
        ("awk", FakeProc(stdout="sekret-pass\n")),
    ])
    assert vault.get("SSH_PASS", runner=r) == "sekret-pass"
    # The awk command names the requested key and reads the env path.
    assert any("awk" in c and "SSH_PASS" in c for c in r.calls)


def test_get_strips_surrounding_quotes():
    r = router([
        ("OJSPLIT", FakeProc(stdout=f"{meta()}<<<OJSPLIT>>>\n5\n")),
        ("awk", FakeProc(stdout='"quoted value"\n')),
    ])
    assert vault.get("K", runner=r) == "quoted value"


def test_get_none_when_locked():
    r = router([("OJSPLIT", FakeProc(stdout=f"{meta()}<<<OJSPLIT>>>\n0\n"))])
    assert vault.get("SSH_PASS", runner=r) is None


def test_require_raises_when_locked():
    r = router([("OJSPLIT", FakeProc(stdout=f"{meta()}<<<OJSPLIT>>>\n0\n"))])
    with pytest.raises(vault.VaultLocked):
        vault.require("SSH_PASS", runner=r)


def test_require_raises_when_missing():
    r = router([
        ("OJSPLIT", FakeProc(stdout=f"{meta()}<<<OJSPLIT>>>\n5\n")),
        ("awk", FakeProc(stdout="\n")),  # empty = absent
    ])
    with pytest.raises(vault.VaultError):
        vault.require("NOPE", runner=r)
