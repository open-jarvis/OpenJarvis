"""``jarvis whatsapp review`` lists businesses and stores decisions."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from openjarvis.connectors.whatsapp_businesses import (
    BusinessDecisions,
    load_business_decisions,
    save_business_decisions,
)
from tests.connectors.whatsapp_fixtures import (
    ALL_MESSAGE_TEXTS,
    CERTIFIED_JID,
    CERTIFIED_NAME,
    EXCLUDED_JID,
    GROUP_BIZ_JID,
    LATER_APPLE,
    OLD_APPLE,
    PENDING_JID,
    PENDING_NAME,
    PHONE_JID,
    PROMO_JID,
    STATUS_BIZ_JID,
    STRANGER_JID,
    UTILITY_JID,
    UTILITY_NAME,
    apple_to_datetime,
    build_whatsapp_root,
)

# Connector sorts review rows by jid. Interactive prompts follow that order.
_SORTED_JIDS = sorted(
    [
        CERTIFIED_JID,
        EXCLUDED_JID,
        PROMO_JID,
        PHONE_JID,
        PENDING_JID,
        UTILITY_JID,
    ]
)


@pytest.fixture
def decisions_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the connector at the fixture root and an isolated decisions file."""
    root = build_whatsapp_root(tmp_path / "wa")
    path = tmp_path / "whatsapp_businesses.toml"
    monkeypatch.setattr(
        "openjarvis.connectors.whatsapp_desktop.DEFAULT_ROOT",
        root,
    )
    monkeypatch.setattr(
        "openjarvis.connectors.whatsapp_businesses.DEFAULT_BUSINESSES_PATH",
        path,
    )
    return path


def _assert_no_message_bodies(stdout: str) -> None:
    for text in ALL_MESSAGE_TEXTS:
        assert text not in stdout


def test_whatsapp_review_is_registered() -> None:
    from openjarvis.cli import cli

    result = CliRunner().invoke(cli, ["whatsapp", "review", "--help"])
    assert result.exit_code == 0
    assert "--approve" in result.stdout
    assert "--exclude" in result.stdout
    assert "--list" in result.stdout


def test_list_shows_candidates_without_message_text(decisions_path: Path) -> None:
    from openjarvis.cli import cli

    result = CliRunner().invoke(cli, ["whatsapp", "review", "--list"])
    assert result.exit_code == 0, result.stdout
    stdout = result.stdout
    assert PENDING_NAME in stdout
    assert "Health" in stdout
    assert PENDING_JID in stdout
    assert "profile" in stdout
    assert UTILITY_NAME in stdout
    assert "Retail" in stdout
    assert UTILITY_JID in stdout
    assert "utility_preapproved" in stdout
    assert CERTIFIED_NAME in stdout
    assert CERTIFIED_JID in stdout
    assert "certified" in stdout
    assert apple_to_datetime(OLD_APPLE).date().isoformat() in stdout
    assert apple_to_datetime(LATER_APPLE).date().isoformat() in stdout
    assert STRANGER_JID not in stdout
    assert GROUP_BIZ_JID not in stdout
    assert STATUS_BIZ_JID not in stdout
    assert "friend@s.whatsapp.net" not in stdout
    _assert_no_message_bodies(stdout)
    assert not decisions_path.exists()


def test_approve_and_exclude_persist(decisions_path: Path) -> None:
    from openjarvis.cli import cli

    result = CliRunner().invoke(
        cli,
        [
            "whatsapp",
            "review",
            "--approve",
            PENDING_JID,
            "--approve",
            PHONE_JID,
            "--exclude",
            UTILITY_JID,
            "--list",
        ],
    )
    assert result.exit_code == 0, result.stdout
    loaded = load_business_decisions(decisions_path)
    assert loaded.approved == {PENDING_JID, PHONE_JID}
    assert loaded.excluded == {UTILITY_JID}
    assert UTILITY_JID not in result.stdout
    assert PENDING_JID in result.stdout
    _assert_no_message_bodies(result.stdout)


def test_exclude_overrides_approve_and_prior_approval(decisions_path: Path) -> None:
    from openjarvis.cli import cli

    save_business_decisions(BusinessDecisions(approved={PENDING_JID, CERTIFIED_JID}))
    result = CliRunner().invoke(
        cli,
        [
            "whatsapp",
            "review",
            "--approve",
            PENDING_JID,
            "--exclude",
            PENDING_JID,
        ],
    )
    assert result.exit_code == 0, result.stdout
    loaded = load_business_decisions(decisions_path)
    assert PENDING_JID in loaded.excluded
    assert PENDING_JID not in loaded.approved
    assert CERTIFIED_JID in loaded.approved
    _assert_no_message_bodies(result.stdout)


def test_approve_clears_a_prior_exclusion(decisions_path: Path) -> None:
    from openjarvis.cli import cli

    save_business_decisions(BusinessDecisions(excluded={UTILITY_JID}))
    result = CliRunner().invoke(
        cli,
        ["whatsapp", "review", "--approve", UTILITY_JID],
    )
    assert result.exit_code == 0, result.stdout
    loaded = load_business_decisions(decisions_path)
    assert loaded.approved == {UTILITY_JID}
    assert loaded.excluded == set()


def test_interactive_review_persists_one_choice_per_candidate(
    decisions_path: Path,
) -> None:
    from openjarvis.cli import cli

    answers = {
        CERTIFIED_JID: "s",
        EXCLUDED_JID: "e",
        PROMO_JID: "s",
        PHONE_JID: "s",
        PENDING_JID: "a",
        UTILITY_JID: "s",
    }
    prompt_input = "\n".join(answers[jid] for jid in _SORTED_JIDS) + "\n"
    result = CliRunner().invoke(cli, ["whatsapp", "review"], input=prompt_input)
    assert result.exit_code == 0, result.output
    loaded = load_business_decisions(decisions_path)
    assert loaded.approved == {PENDING_JID}
    assert loaded.excluded == {EXCLUDED_JID}
    assert PENDING_NAME in result.stdout
    _assert_no_message_bodies(result.stdout)


def test_missing_database_lists_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openjarvis.cli import cli

    monkeypatch.setattr(
        "openjarvis.connectors.whatsapp_desktop.DEFAULT_ROOT",
        tmp_path / "absent",
    )
    monkeypatch.setattr(
        "openjarvis.connectors.whatsapp_businesses.DEFAULT_BUSINESSES_PATH",
        tmp_path / "whatsapp_businesses.toml",
    )
    result = CliRunner().invoke(cli, ["whatsapp", "review", "--list"])
    assert result.exit_code == 0, result.stdout
    assert "No businesses to review." in result.stdout
    _assert_no_message_bodies(result.stdout)
