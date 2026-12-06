"""The coffre tool reads status/names/one value from the shared coffre."""

from __future__ import annotations

from openjarvis.security import vault
from openjarvis.tools.coffre import CoffreTool


def tool():
    return CoffreTool()


def test_status_open(monkeypatch):
    monkeypatch.setattr(vault, "status", lambda: {
        "configured": True, "reachable": True, "open": True,
        "expires_label": "06/12/2026 15:32:17 CET", "remaining_seconds": 1800, "entry_count": 116,
    })
    res = tool().execute(action="status")
    assert res.success and "116 secrets" in res.content and "30 min" in res.content


def test_status_locked(monkeypatch):
    monkeypatch.setattr(vault, "status", lambda: {
        "configured": True, "reachable": True, "open": False,
        "expires_label": "", "remaining_seconds": 0, "entry_count": 0,
    })
    res = tool().execute(action="status")
    assert res.success and "locked" in res.content.lower()


def test_list_names(monkeypatch):
    monkeypatch.setattr(vault, "is_open", lambda: True)
    monkeypatch.setattr(vault, "names", lambda: ["SSH_HOST", "SSH_PASS"])
    res = tool().execute(action="list")
    assert "SSH_HOST" in res.content and "SSH_PASS" in res.content


def test_get_reveals_value_and_marks_sensitive(monkeypatch):
    monkeypatch.setattr(vault, "allow_reveal", lambda: True)
    monkeypatch.setattr(vault, "require", lambda name, runner=None: "topsecret")
    res = tool().execute(action="get", name="SSH_PASS")
    assert res.success and "SSH_PASS = topsecret" in res.content
    assert res.metadata.get("sensitive") is True


def test_get_blocked_when_reveal_disabled(monkeypatch):
    monkeypatch.setattr(vault, "allow_reveal", lambda: False)
    res = tool().execute(action="get", name="SSH_PASS")
    assert not res.success and "disabled" in res.content


def test_get_requires_name():
    res = tool().execute(action="get")
    assert not res.success and "name is required" in res.content


def test_get_locked_bubbles_clear_message(monkeypatch):
    monkeypatch.setattr(vault, "allow_reveal", lambda: True)

    def boom(name, runner=None):
        raise vault.VaultLocked("locked, open it from KzyTray")

    monkeypatch.setattr(vault, "require", boom)
    res = tool().execute(action="get", name="X")
    assert not res.success and "KzyTray" in res.content
