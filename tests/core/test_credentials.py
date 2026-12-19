"""Tests for credential persistence module."""

import os
from types import SimpleNamespace

import pytest

from openjarvis.core.credentials import (
    TOOL_CREDENTIALS,
    delete_credential,
    get_credential_status,
    get_tool_credential,
    inject_credentials,
    load_credentials,
    save_credential,
)

_CREDENTIAL_ENV_KEYS = frozenset(
    key for keys in TOOL_CREDENTIALS.values() for key in keys
)
_ENV_BASELINE = {
    key: value for key, value in os.environ.items() if key in _CREDENTIAL_ENV_KEYS
}


@pytest.fixture
def cred_path(tmp_path):
    return tmp_path / "credentials.toml"


def _restore_credential_environ(snapshot):
    """Restore credential variables without disturbing pytest/process internals."""
    for key in _CREDENTIAL_ENV_KEYS:
        if key in snapshot:
            os.environ[key] = snapshot[key]
        else:
            os.environ.pop(key, None)


@pytest.fixture(autouse=True)
def _isolate_environ():
    """Reset os.environ to the collection baseline around every test.

    save_credential()/inject_credentials()/delete_credential() mutate
    os.environ directly as a side effect of file persistence -- they are
    production code, not test doubles, so monkeypatch's undo stack has no
    idea those mutations happened. A test that used
    monkeypatch.delenv("TAVILY_API_KEY") to clear the var before calling
    one of these functions would have monkeypatch snapshot whatever value
    had already leaked in from an earlier test and then RESTORE that
    leaked value at teardown -- permanently re-leaking it into every
    later test in the session, including tests/security/
    test_data_boundary_audit.py's cloud-surface detection (#788).
    Resetting both before and after each test makes isolation independent
    of test order while preserving legitimate ambient credentials supplied
    by the developer or CI process.
    """
    _restore_credential_environ(_ENV_BASELINE)
    yield
    _restore_credential_environ(_ENV_BASELINE)


def test_save_and_load(cred_path):
    save_credential("web_search", "TAVILY_API_KEY", "tvly-123", path=cred_path)
    creds = load_credentials(path=cred_path)
    assert creds["web_search"]["TAVILY_API_KEY"] == "tvly-123"


def test_credential_special_characters_round_trip(cred_path):
    value = 'quote" backslash\\ internal\nnewline and unicode: café 🔐'

    save_credential("email", "EMAIL_PASSWORD", value, path=cred_path)

    assert load_credentials(path=cred_path)["email"]["EMAIL_PASSWORD"] == value
    assert cred_path.read_text(encoding="utf-8")


def test_malformed_file_is_backed_up_and_store_recovers(cred_path):
    malformed = '[email]\nEMAIL_PASSWORD = "unterminated\n'
    cred_path.write_text(malformed, encoding="utf-8")

    assert load_credentials(path=cred_path) == {}
    assert not cred_path.exists()
    backups = list(cred_path.parent.glob("credentials.toml.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == malformed

    save_credential("web_search", "TAVILY_API_KEY", "recovered", path=cred_path)
    assert load_credentials(path=cred_path) == {
        "web_search": {"TAVILY_API_KEY": "recovered"}
    }


def test_atomic_write_failure_preserves_existing_credentials(cred_path, monkeypatch):
    save_credential("web_search", "TAVILY_API_KEY", "original", path=cred_path)
    original = cred_path.read_bytes()

    def fail_replace(source, destination):
        raise OSError("replace blocked")

    monkeypatch.setattr("openjarvis.security.file_utils.os.replace", fail_replace)
    with pytest.raises(OSError, match="replace blocked"):
        save_credential("web_search", "TAVILY_API_KEY", "new", path=cred_path)

    assert cred_path.read_bytes() == original


def test_restore_environ_preserves_legitimate_ambient_key(cred_path):
    """Regression for #788 must not erase a real key from the parent process."""
    baseline = {"TAVILY_API_KEY": "tvly-legitimate-ambient"}
    _restore_credential_environ(baseline)

    save_credential("web_search", "TAVILY_API_KEY", "tvly-test", path=cred_path)
    assert os.environ["TAVILY_API_KEY"] == "tvly-legitimate-ambient"

    _restore_credential_environ(baseline)
    assert os.environ["TAVILY_API_KEY"] == "tvly-legitimate-ambient"


def test_save_sets_env(cred_path):
    os.environ.pop("TAVILY_API_KEY", None)
    save_credential("web_search", "TAVILY_API_KEY", "tvly-abc", path=cred_path)
    assert os.environ["TAVILY_API_KEY"] == "tvly-abc"


def test_save_rejects_unknown_key(cred_path):
    with pytest.raises(ValueError, match="Unknown credential key"):
        save_credential("web_search", "BOGUS_KEY", "val", path=cred_path)


def test_save_rejects_empty_value(cred_path):
    with pytest.raises(ValueError, match="empty"):
        save_credential("web_search", "TAVILY_API_KEY", "  ", path=cred_path)


def test_get_status(cred_path, monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-x")
    status = get_credential_status("web_search")
    assert status["TAVILY_API_KEY"] is True


def test_get_status_missing():
    os.environ.pop("TAVILY_API_KEY", None)
    status = get_credential_status("web_search")
    assert status["TAVILY_API_KEY"] is False


def test_file_permissions(cred_path):
    save_credential("web_search", "TAVILY_API_KEY", "tvly-x", path=cred_path)
    mode = oct(cred_path.stat().st_mode & 0o777)
    assert mode == "0o600"


def test_empty_environment_value_falls_back_to_saved_credential(cred_path, monkeypatch):
    save_credential("web_search", "TAVILY_API_KEY", "tvly-file", path=cred_path)
    monkeypatch.setenv("TAVILY_API_KEY", "   ")

    inject_credentials(path=cred_path)

    assert os.environ["TAVILY_API_KEY"] == "tvly-file"


def test_environment_credential_overrides_saved_file(cred_path, monkeypatch):
    save_credential("web_search", "TAVILY_API_KEY", "tvly-file", path=cred_path)
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-env")

    inject_credentials(path=cred_path)

    assert os.environ["TAVILY_API_KEY"] == "tvly-env"
    assert (
        get_tool_credential(
            "web_search",
            "TAVILY_API_KEY",
            path=cred_path,
        )
        == "tvly-env"
    )


def test_inject_credentials_restores_saved_value(cred_path):
    save_credential("web_search", "TAVILY_API_KEY", "tvly-persisted", path=cred_path)
    os.environ.pop("TAVILY_API_KEY", None)

    inject_credentials(path=cred_path)

    assert os.environ["TAVILY_API_KEY"] == "tvly-persisted"


def test_inject_credentials_environment_over_file(cred_path, monkeypatch):
    cred_path.write_text(
        '[web_search]\nTAVILY_API_KEY = "tvly-file"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-env")

    inject_credentials(path=cred_path)

    assert os.environ["TAVILY_API_KEY"] == "tvly-env"


def test_inject_credentials_empty_environment_uses_file(cred_path, monkeypatch):
    cred_path.write_text(
        '[web_search]\nTAVILY_API_KEY = "tvly-file"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("TAVILY_API_KEY", "")

    inject_credentials(path=cred_path)

    assert os.environ["TAVILY_API_KEY"] == "tvly-file"


def test_server_api_key_precedence(monkeypatch):
    from openjarvis.core.credentials import resolve_server_api_key

    config = SimpleNamespace(
        server=SimpleNamespace(
            auth=SimpleNamespace(api_key="config-key"),
        )
    )
    monkeypatch.setenv("OPENJARVIS_API_KEY", "env-key")
    assert resolve_server_api_key("argument-key", config=config) == "argument-key"
    assert resolve_server_api_key("", config=config) == "env-key"
    monkeypatch.setenv("OPENJARVIS_API_KEY", "")
    assert resolve_server_api_key("", config=config) == "config-key"


def test_server_api_key_honors_openjarvis_config(tmp_path, monkeypatch):
    from openjarvis.core.credentials import resolve_server_api_key

    custom = tmp_path / "custom.toml"
    custom.write_text(
        '[server.auth]\napi_key = "oj_sk_custom_config"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENJARVIS_CONFIG", str(custom))
    monkeypatch.setenv("OPENJARVIS_API_KEY", "")

    assert resolve_server_api_key("") == "oj_sk_custom_config"


def test_explicit_empty_config_does_not_fallback_to_default(monkeypatch):
    from openjarvis.core.credentials import resolve_server_api_key

    monkeypatch.setenv("OPENJARVIS_API_KEY", "")
    config = SimpleNamespace(
        server=SimpleNamespace(
            auth=SimpleNamespace(api_key=""),
        )
    )
    assert resolve_server_api_key("", config=config) == ""


def test_delete_credential_removes_file_value_and_env(cred_path):
    save_credential("web_search", "TAVILY_API_KEY", "tvly-delete", path=cred_path)

    delete_credential("web_search", "TAVILY_API_KEY", path=cred_path)

    assert load_credentials(path=cred_path) == {}
    assert "TAVILY_API_KEY" not in os.environ


def test_delete_rejects_unknown_key(cred_path):
    with pytest.raises(ValueError, match="Unknown credential key"):
        delete_credential("web_search", "BOGUS_KEY", path=cred_path)


class TestOptionalCredentials:
    """web_search runs keyless, so its keys are upgrades, not prerequisites."""

    def test_web_search_declares_both_search_keys(self):
        from openjarvis.core.credentials import TOOL_CREDENTIALS

        assert "TAVILY_API_KEY" in TOOL_CREDENTIALS["web_search"]
        assert "YOUDOTCOM_API_KEY" in TOOL_CREDENTIALS["web_search"]

    def test_search_keys_are_optional(self):
        from openjarvis.core.credentials import is_credential_optional

        assert is_credential_optional("web_search", "TAVILY_API_KEY") is True
        assert is_credential_optional("web_search", "YOUDOTCOM_API_KEY") is True
        assert is_credential_optional("web_search", "SERPLY_API_KEY") is True
        assert is_credential_optional("web_search", "FIRECRAWL_API_KEY") is True

    def test_other_tool_keys_stay_required(self):
        from openjarvis.core.credentials import is_credential_optional

        assert is_credential_optional("telegram", "TELEGRAM_BOT_TOKEN") is False

    def test_web_search_has_no_required_keys(self):
        from openjarvis.core.credentials import get_required_credentials

        assert get_required_credentials("web_search") == []

    def test_required_keys_unchanged_for_other_tools(self):
        from openjarvis.core.credentials import get_required_credentials

        assert get_required_credentials("image_generate") == ["OPENAI_API_KEY"]

    def test_youdotcom_key_can_be_persisted(self, tmp_path, monkeypatch):
        """Unknown keys are rejected by save_credential, so the Settings UI
        cannot store a key that is not declared."""
        from openjarvis.core.credentials import load_credentials, save_credential

        path = tmp_path / "credentials.toml"
        monkeypatch.delenv("YOUDOTCOM_API_KEY", raising=False)
        save_credential("web_search", "YOUDOTCOM_API_KEY", "ydc-key", path=path)
        assert load_credentials(path=path)["web_search"]["YOUDOTCOM_API_KEY"] == (
            "ydc-key"
        )

    def test_serply_key_can_be_persisted(self, tmp_path, monkeypatch):
        """Same guard for the Serply key: declared, so the Settings UI can
        store it, and still not required for web_search to run."""
        from openjarvis.core.credentials import load_credentials, save_credential

        path = tmp_path / "credentials.toml"
        monkeypatch.delenv("SERPLY_API_KEY", raising=False)
        save_credential("web_search", "SERPLY_API_KEY", "srp-key", path=path)
        assert load_credentials(path=path)["web_search"]["SERPLY_API_KEY"] == (
            "srp-key"
        )

    def test_firecrawl_key_can_be_persisted(self, tmp_path, monkeypatch):
        """Same guard for the Firecrawl key: declared, so the Settings UI can
        store it, and still not required for web_search to run."""
        from openjarvis.core.credentials import load_credentials, save_credential

        path = tmp_path / "credentials.toml"
        monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
        save_credential("web_search", "FIRECRAWL_API_KEY", "fc-test", path=path)
        assert load_credentials(path=path)["web_search"]["FIRECRAWL_API_KEY"] == (
            "fc-test"
        )
