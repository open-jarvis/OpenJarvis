"""AC-001 and AC-002: whatsapp_desktop yields business chats only."""

from __future__ import annotations

import dataclasses
import inspect
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from openjarvis.connectors.whatsapp_businesses import (
    BusinessDecisions,
    save_business_decisions,
)
from openjarvis.connectors.whatsapp_desktop import (
    DEFAULT_ROOT,
    ReviewCandidate,
    WhatsAppDesktopConnector,
)
from openjarvis.core.registry import ConnectorRegistry
from tests.connectors.whatsapp_fixtures import (
    ALL_MESSAGE_TEXTS,
    CERTIFIED_JID,
    CERTIFIED_NAME,
    CERTIFIED_TEXT,
    EXCLUDED_JID,
    EXCLUDED_NAME,
    EXCLUDED_TEXT,
    GROUP_BIZ_TEXT,
    GROUP_TEXT,
    HIDDEN_MARKETING_TEXT,
    LATER_APPLE,
    MARKETING_TEXT,
    MID_APPLE,
    NEWEST_APPLE,
    OLD_APPLE,
    OUTBOUND_TEXT,
    PENDING_JID,
    PENDING_NAME,
    PENDING_TEXT,
    PERSONAL_TEXT,
    PHONE_JID,
    PHONE_NAME,
    PHONE_TEXT,
    PROMO_JID,
    PROMO_TEXT,
    STATUS_BIZ_JID,
    STATUS_BIZ_TEXT,
    STATUS_TEXT,
    STRANGER_JID,
    STRANGER_TEXT,
    UTILITY_JID,
    UTILITY_NAME,
    UTILITY_TEXT,
    VISIBLE_TEXT,
    apple_to_datetime,
    build_whatsapp_root,
)

_LEAKED_AUTHORS = {
    "Friend",
    "Family Group",
    "Status Updates",
    "Broadcast List",
    "News Channel",
    "Stranger",
    "Status Biz",
    "Group Biz",
}

_LEAKED_TEXTS = {
    PERSONAL_TEXT,
    GROUP_TEXT,
    STATUS_TEXT,
    "broadcast blast text",
    "channel post text",
    STRANGER_TEXT,
    GROUP_BIZ_TEXT,
    STATUS_BIZ_TEXT,
    OUTBOUND_TEXT,
    PENDING_TEXT,
    PROMO_TEXT,
    HIDDEN_MARKETING_TEXT,
}


@pytest.fixture()
def wa_root(tmp_path: Path) -> Path:
    return build_whatsapp_root(tmp_path / "WhatsApp.shared")


def _empty_decisions(tmp_path: Path) -> Path:
    path = tmp_path / "d.toml"
    save_business_decisions(BusinessDecisions(), path)
    return path


def _connector(root: Path, decisions: Path) -> WhatsAppDesktopConnector:
    return WhatsAppDesktopConnector(root=root, decisions_path=str(decisions))


def _contents(docs) -> set[str]:
    return {doc.content for doc in docs}


def test_personal_and_groups_never_yielded(wa_root: Path) -> None:
    docs = list(WhatsAppDesktopConnector(root=wa_root).sync())
    authors = {doc.author for doc in docs}
    assert "Friend" not in authors
    assert "Family Group" not in authors


def test_certified_included_profile_needs_approval(
    wa_root: Path, tmp_path: Path
) -> None:
    connector = _connector(wa_root, _empty_decisions(tmp_path))
    docs = list(connector.sync())
    assert any(doc.metadata["business_tier"] == "certified" for doc in docs)
    assert not any(
        doc.metadata.get("chat_jid") == "profile-pending@s.whatsapp.net" for doc in docs
    )


def test_utility_preapproved_and_exclude_wins(wa_root: Path, tmp_path: Path) -> None:
    path = tmp_path / "d.toml"
    save_business_decisions(
        BusinessDecisions(excluded={EXCLUDED_JID}),
        path,
    )
    docs = list(_connector(wa_root, path).sync())
    jids = {doc.metadata["chat_jid"] for doc in docs}
    assert EXCLUDED_JID not in jids
    assert EXCLUDED_TEXT not in _contents(docs)
    utility = [doc for doc in docs if doc.metadata["chat_jid"] == UTILITY_JID]
    assert utility
    assert {doc.metadata["business_tier"] for doc in utility} == {"utility_preapproved"}
    assert utility[0].author == UTILITY_NAME
    assert utility[0].content == UTILITY_TEXT
    assert utility[0].metadata["template_category"] == "UTILITY"
    assert utility[0].metadata["message_type"] == 19


def test_non_business_text_never_yielded(wa_root: Path, tmp_path: Path) -> None:
    docs = list(_connector(wa_root, _empty_decisions(tmp_path)).sync())
    authors = {doc.author for doc in docs}
    contents = _contents(docs)
    assert authors.isdisjoint(_LEAKED_AUTHORS)
    assert contents.isdisjoint(_LEAKED_TEXTS)
    assert STATUS_BIZ_JID not in {doc.metadata["chat_jid"] for doc in docs}
    assert STRANGER_JID not in {doc.metadata["chat_jid"] for doc in docs}


def test_included_messages_and_marketing_still_yielded(
    wa_root: Path, tmp_path: Path
) -> None:
    docs = list(_connector(wa_root, _empty_decisions(tmp_path)).sync())
    assert {doc.metadata["chat_jid"] for doc in docs} == {
        CERTIFIED_JID,
        UTILITY_JID,
        EXCLUDED_JID,
        PHONE_JID,
    }
    by_content = {doc.content: doc for doc in docs}
    certified = by_content[CERTIFIED_TEXT]
    assert certified.author == CERTIFIED_NAME
    assert certified.source == "whatsapp_desktop"
    assert certified.doc_type == "message"
    assert certified.metadata["business_tier"] == "certified"
    assert certified.metadata["message_type"] == 0
    assert certified.metadata["template_category"] == ""
    assert certified.metadata["chat_jid"] == CERTIFIED_JID
    assert certified.timestamp == apple_to_datetime(OLD_APPLE)
    assert certified.doc_id == "whatsapp_desktop:1"

    marketing = by_content[MARKETING_TEXT]
    assert marketing.metadata["template_category"] == "MARKETING"
    assert marketing.metadata["message_type"] == 19
    assert marketing.metadata["button_texts"] == []
    assert marketing.timestamp == apple_to_datetime(MID_APPLE)

    visible = by_content[VISIBLE_TEXT]
    assert visible.metadata["template_category"] == "MARKETING"
    assert isinstance(visible.metadata["button_texts"], list)
    assert HIDDEN_MARKETING_TEXT not in visible.content

    fallback = next(
        doc for doc in docs if doc.content == f"update from {CERTIFIED_NAME}"
    )
    assert fallback.metadata["message_type"] == 19
    assert fallback.metadata["template_category"] == ""

    phone = by_content[PHONE_TEXT]
    assert phone.author == PHONE_NAME
    assert phone.metadata["business_tier"] == "certified"
    assert phone.metadata["chat_jid"] == PHONE_JID

    excluded = by_content[EXCLUDED_TEXT]
    assert excluded.author == EXCLUDED_NAME
    assert excluded.metadata["business_tier"] == "certified"

    for doc in docs:
        assert doc.source == "whatsapp_desktop"
        assert doc.doc_type == "message"
        assert doc.metadata["business_tier"] in {
            "certified",
            "profile",
            "utility_preapproved",
        }
        assert isinstance(doc.metadata["message_type"], int)
        assert isinstance(doc.metadata["template_category"], str)
    assert len({doc.doc_id for doc in docs}) == len(docs)


def test_approved_profile_included(wa_root: Path, tmp_path: Path) -> None:
    path = tmp_path / "d.toml"
    save_business_decisions(BusinessDecisions(approved={PENDING_JID}), path)
    docs = list(_connector(wa_root, path).sync())
    pending = [doc for doc in docs if doc.metadata["chat_jid"] == PENDING_JID]
    assert len(pending) == 1
    assert pending[0].author == PENDING_NAME
    assert pending[0].content == PENDING_TEXT
    assert pending[0].metadata["business_tier"] == "profile"


def test_exclude_overrides_approval_and_utility(wa_root: Path, tmp_path: Path) -> None:
    path = tmp_path / "d.toml"
    save_business_decisions(
        BusinessDecisions(
            approved={PENDING_JID, UTILITY_JID},
            excluded={PENDING_JID, UTILITY_JID, CERTIFIED_JID},
        ),
        path,
    )
    docs = list(_connector(wa_root, path).sync())
    jids = {doc.metadata["chat_jid"] for doc in docs}
    assert PENDING_JID not in jids
    assert UTILITY_JID not in jids
    assert CERTIFIED_JID not in jids
    assert PHONE_JID in jids


def test_since_drops_older_included_messages(wa_root: Path, tmp_path: Path) -> None:
    connector = _connector(wa_root, _empty_decisions(tmp_path))
    cutoff = apple_to_datetime(710_000_000)
    docs = list(connector.sync(since=cutoff))
    contents = _contents(docs)
    assert CERTIFIED_TEXT not in contents
    assert UTILITY_TEXT not in contents
    assert MARKETING_TEXT in contents
    assert VISIBLE_TEXT in contents

    naive = cutoff.replace(tzinfo=None)
    naive_ids = {doc.doc_id for doc in connector.sync(since=naive)}
    assert naive_ids == {doc.doc_id for doc in docs}


def test_review_candidates_omit_message_text(wa_root: Path, tmp_path: Path) -> None:
    connector = _connector(wa_root, _empty_decisions(tmp_path))
    candidates = connector.list_review_candidates()
    assert {field.name for field in dataclasses.fields(ReviewCandidate)} == {
        "name",
        "category",
        "last_message_date",
        "jid",
        "tier",
    }
    rendered = repr(candidates)
    for text in ALL_MESSAGE_TEXTS:
        assert text not in rendered

    by_jid = {candidate.jid: candidate for candidate in candidates}
    assert set(by_jid) == {
        CERTIFIED_JID,
        UTILITY_JID,
        PENDING_JID,
        PROMO_JID,
        EXCLUDED_JID,
        PHONE_JID,
    }
    assert by_jid[PENDING_JID] == ReviewCandidate(
        name=PENDING_NAME,
        category="Health",
        last_message_date=apple_to_datetime(OLD_APPLE),
        jid=PENDING_JID,
        tier="profile",
    )
    assert by_jid[UTILITY_JID].tier == "utility_preapproved"
    assert by_jid[UTILITY_JID].category == "Retail"
    assert by_jid[UTILITY_JID].name == UTILITY_NAME
    assert by_jid[PROMO_JID].tier == "profile"
    assert by_jid[CERTIFIED_JID].tier == "certified"
    assert by_jid[CERTIFIED_JID].category == ""
    assert by_jid[CERTIFIED_JID].last_message_date == apple_to_datetime(LATER_APPLE)
    assert STATUS_BIZ_JID not in by_jid
    assert STRANGER_JID not in by_jid


def test_excluded_chat_is_not_a_review_candidate(wa_root: Path, tmp_path: Path) -> None:
    path = tmp_path / "d.toml"
    save_business_decisions(BusinessDecisions(excluded={EXCLUDED_JID}), path)
    candidates = _connector(wa_root, path).list_review_candidates()
    jids = {candidate.jid for candidate in candidates}
    assert EXCLUDED_JID not in jids
    assert PENDING_JID in jids
    assert UTILITY_JID in jids


def test_newest_message_age_uses_latest_row(wa_root: Path, tmp_path: Path) -> None:
    connector = _connector(wa_root, _empty_decisions(tmp_path))
    age = connector.newest_message_age_hours()
    assert age is not None
    newest = apple_to_datetime(NEWEST_APPLE)
    expected = (datetime.now(timezone.utc) - newest).total_seconds() / 3600
    assert age == pytest.approx(expected, abs=0.01)


def test_sync_status_counts_yielded_documents(wa_root: Path, tmp_path: Path) -> None:
    connector = _connector(wa_root, _empty_decisions(tmp_path))
    docs = list(connector.sync())
    status = connector.sync_status()
    assert status.items_synced == len(docs)
    assert status.items_synced > 0
    assert status.last_sync is not None


def test_age_is_none_when_history_is_empty(tmp_path: Path) -> None:
    root = build_whatsapp_root(tmp_path / "wa")
    chat = sqlite3.connect(root / "ChatStorage.sqlite")
    chat.execute("DELETE FROM ZWAMESSAGE")
    chat.commit()
    chat.close()
    connector = _connector(root, _empty_decisions(tmp_path))
    assert connector.newest_message_age_hours() is None
    assert list(connector.sync()) == []


def test_default_root_is_group_container() -> None:
    assert DEFAULT_ROOT == (
        Path.home() / "Library/Group Containers/group.net.whatsapp.WhatsApp.shared"
    )


def test_empty_root_uses_default_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "openjarvis.connectors.whatsapp_desktop.DEFAULT_ROOT",
        tmp_path / "absent",
    )
    connector = WhatsAppDesktopConnector(decisions_path=str(tmp_path / "d.toml"))
    assert connector.is_connected() is False
    assert list(connector.sync()) == []


def test_is_connected_follows_chat_storage(wa_root: Path, tmp_path: Path) -> None:
    connector = _connector(wa_root, _empty_decisions(tmp_path))
    assert connector.is_connected() is True
    missing = WhatsAppDesktopConnector(
        root=tmp_path / "absent",
        decisions_path=str(tmp_path / "d.toml"),
    )
    assert missing.is_connected() is False
    connector.disconnect()
    assert connector.is_connected() is True


def test_root_with_spaces_still_reads(tmp_path: Path) -> None:
    root = build_whatsapp_root(tmp_path / "Group Containers" / "wa")
    docs = list(_connector(root, _empty_decisions(tmp_path)).sync())
    assert any(doc.author == CERTIFIED_NAME for doc in docs)


def test_missing_database_yields_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    connector = WhatsAppDesktopConnector(
        root=tmp_path / "missing",
        decisions_path=str(tmp_path / "d.toml"),
    )
    with caplog.at_level("WARNING"):
        assert list(connector.sync()) == []
    assert connector.list_review_candidates() == []
    # Age must raise so doctor can tell a missing DB from an empty history.
    with pytest.raises((PermissionError, sqlite3.OperationalError)):
        connector.newest_message_age_hours()
    assert any("whatsapp_desktop" in record.message for record in caplog.records)


def test_unrecognised_schema_yields_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root = tmp_path / "wa"
    (root / "Biz").mkdir(parents=True)
    for path in (
        root / "ChatStorage.sqlite",
        root / "Biz" / "Biz.sqlite",
        root / "LID.sqlite",
    ):
        sqlite3.connect(path).close()
    connector = WhatsAppDesktopConnector(
        root=root, decisions_path=str(tmp_path / "d.toml")
    )
    with caplog.at_level("WARNING"):
        assert list(connector.sync()) == []
    assert connector.list_review_candidates() == []
    with pytest.raises(sqlite3.OperationalError):
        connector.newest_message_age_hours()
    assert any("whatsapp_desktop" in record.message for record in caplog.records)


def test_missing_column_yields_nothing(tmp_path: Path) -> None:
    root = tmp_path / "wa"
    (root / "Biz").mkdir(parents=True)
    chat = sqlite3.connect(root / "ChatStorage.sqlite")
    chat.execute("CREATE TABLE ZWACHATSESSION (Z_PK INTEGER)")
    chat.execute("CREATE TABLE ZWAMESSAGE (Z_PK INTEGER)")
    chat.execute("CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER)")
    chat.commit()
    chat.close()
    biz = sqlite3.connect(root / "Biz" / "Biz.sqlite")
    biz.execute("CREATE TABLE ZWABIZVERIFIEDNAMEDATA (ZJID TEXT)")
    biz.execute("CREATE TABLE ZWABIZPROFILEDATA (ZJID TEXT)")
    biz.commit()
    biz.close()
    lid = sqlite3.connect(root / "LID.sqlite")
    lid.execute("CREATE TABLE ZWAPHONENUMBERLIDPAIR (Z_PK INTEGER)")
    lid.commit()
    lid.close()
    connector = WhatsAppDesktopConnector(
        root=root, decisions_path=str(tmp_path / "d.toml")
    )
    assert list(connector.sync()) == []


def test_certified_name_fallback_column_works(tmp_path: Path) -> None:
    root = tmp_path / "wa"
    (root / "Biz").mkdir(parents=True)

    chat = sqlite3.connect(root / "ChatStorage.sqlite")
    chat.executescript(
        """
        CREATE TABLE ZWACHATSESSION (
            Z_PK INTEGER PRIMARY KEY,
            ZCONTACTJID TEXT,
            ZSESSIONTYPE INTEGER,
            ZPARTNERNAME TEXT
        );
        CREATE TABLE ZWAMESSAGE (
            Z_PK INTEGER PRIMARY KEY,
            ZCHATSESSION INTEGER,
            ZTEXT TEXT,
            ZMESSAGEDATE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZISFROMME INTEGER,
            ZMEDIAITEM INTEGER
        );
        CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, ZMETADATA BLOB);
        INSERT INTO ZWACHATSESSION VALUES (1, 'biz@s.whatsapp.net', 0, 'Biz');
        INSERT INTO ZWAMESSAGE VALUES (1, 1, 'status update', 710000000, 0, 0, NULL);
        """
    )
    chat.commit()
    chat.close()

    biz = sqlite3.connect(root / "Biz" / "Biz.sqlite")
    biz.executescript(
        """
        CREATE TABLE ZWABIZVERIFIEDNAMEDATA (
            ZJID TEXT,
            ZPHONENUMBERJID TEXT,
            ZCERTIFIEDNAME TEXT,
            ZVERIFICATIONLEVEL INTEGER
        );
        CREATE TABLE ZWABIZPROFILEDATA (
            ZJID TEXT,
            ZPHONENUMBERJID TEXT,
            ZNAME TEXT,
            ZCATEGORY TEXT
        );
        INSERT INTO ZWABIZVERIFIEDNAMEDATA VALUES (
            'biz@s.whatsapp.net',
            NULL,
            'Biz Name',
            2
        );
        """
    )
    biz.commit()
    biz.close()

    lid = sqlite3.connect(root / "LID.sqlite")
    lid.execute("CREATE TABLE ZWAPHONENUMBERLIDPAIR (Z_PK INTEGER)")
    lid.commit()
    lid.close()

    path = tmp_path / "d.toml"
    save_business_decisions(BusinessDecisions(), path)
    docs = list(WhatsAppDesktopConnector(root=root, decisions_path=str(path)).sync())
    assert len(docs) == 1
    assert docs[0].author == "Biz Name"


def test_profile_fallback_columns_work(tmp_path: Path) -> None:
    root = tmp_path / "wa"
    (root / "Biz").mkdir(parents=True)

    chat = sqlite3.connect(root / "ChatStorage.sqlite")
    chat.executescript(
        """
        CREATE TABLE ZWACHATSESSION (
            Z_PK INTEGER PRIMARY KEY,
            ZCONTACTJID TEXT,
            ZSESSIONTYPE INTEGER,
            ZPARTNERNAME TEXT
        );
        CREATE TABLE ZWAMESSAGE (
            Z_PK INTEGER PRIMARY KEY,
            ZCHATSESSION INTEGER,
            ZTEXT TEXT,
            ZMESSAGEDATE INTEGER,
            ZMESSAGETYPE INTEGER,
            ZISFROMME INTEGER,
            ZMEDIAITEM INTEGER
        );
        CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, ZMETADATA BLOB);
        INSERT INTO ZWACHATSESSION VALUES (1, 'profile@s.whatsapp.net', 0, 'Profile');
        INSERT INTO ZWAMESSAGE VALUES (1, 1, 'profile update', 710000000, 0, 0, NULL);
        """
    )
    chat.commit()
    chat.close()

    biz = sqlite3.connect(root / "Biz" / "Biz.sqlite")
    biz.executescript(
        """
        CREATE TABLE ZWABIZVERIFIEDNAMEDATA (
            ZJID TEXT,
            ZPHONENUMBERJID TEXT,
            ZNAME TEXT,
            ZVERIFICATIONLEVEL INTEGER
        );
        CREATE TABLE ZWABIZPROFILEDATA (
            ZJID TEXT,
            ZOBAPHONENUMBER TEXT,
            ZNAME TEXT,
            ZVERTICAL TEXT
        );
        INSERT INTO ZWABIZPROFILEDATA VALUES (
            'profile@s.whatsapp.net',
            NULL,
            'Profile Name',
            'Services'
        );
        """
    )
    biz.commit()
    biz.close()

    lid = sqlite3.connect(root / "LID.sqlite")
    lid.execute("CREATE TABLE ZWAPHONENUMBERLIDPAIR (Z_PK INTEGER)")
    lid.commit()
    lid.close()

    path = tmp_path / "d.toml"
    save_business_decisions(
        BusinessDecisions(approved={"profile@s.whatsapp.net"}),
        path,
    )
    docs = list(WhatsAppDesktopConnector(root=root, decisions_path=str(path)).sync())
    assert len(docs) == 1
    assert docs[0].author == "Profile Name"
    assert docs[0].metadata["business_tier"] == "profile"


def test_permission_error_yields_nothing(wa_root: Path, tmp_path: Path) -> None:
    wa_root.chmod(0)
    try:
        connector = WhatsAppDesktopConnector(
            root=wa_root,
            decisions_path=str(tmp_path / "d.toml"),
        )
        assert list(connector.sync()) == []
        assert connector.list_review_candidates() == []
        with pytest.raises((PermissionError, sqlite3.OperationalError)):
            connector.newest_message_age_hours()
    finally:
        wa_root.chmod(0o755)


def test_package_import_registers_connector() -> None:
    # The autouse registry wipe runs before each test, so reload the module
    # to re-execute the register decorator.
    import importlib

    import openjarvis.connectors as connectors
    import openjarvis.connectors.whatsapp_desktop as desktop

    assert "import openjarvis.connectors.whatsapp_desktop" in inspect.getsource(
        connectors
    )
    reloaded = importlib.reload(desktop)
    registered = ConnectorRegistry.get("whatsapp_desktop")
    assert registered is reloaded.WhatsAppDesktopConnector
    assert registered.connector_id == "whatsapp_desktop"
    assert registered.auth_type == "local"
