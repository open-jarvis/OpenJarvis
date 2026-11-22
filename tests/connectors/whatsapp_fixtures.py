"""Fixture Group Container for the WhatsApp desktop connector.

Synthetic rows only. Nothing here is copied from a live ChatStorage.
Timestamps are seconds since the Apple epoch (2001-01-01 UTC):
``unix = apple + 978307200``.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from tests.connectors.test_whatsapp_template import _pb_msg, _pb_string

# Apple epoch offset. The connector must use this exact conversion.
APPLE_EPOCH_OFFSET = 978307200
OLD_APPLE = 700_000_000
MID_APPLE = 720_000_000
LATER_APPLE = 730_000_000
# Newest row in the fixture is a personal chat, so age checks the whole DB.
NEWEST_APPLE = 760_000_000

PERSONAL_TEXT = "See you tonight"
GROUP_TEXT = "Group plans saturday"
STATUS_TEXT = "status story private"
BROADCAST_TEXT = "broadcast blast text"
CHANNEL_TEXT = "channel post text"
CERTIFIED_TEXT = "Your package arrived"
MARKETING_TEXT = "Big sale this weekend"
HIDDEN_MARKETING_TEXT = "hidden marketing body"
UTILITY_TEXT = "Your order ships tomorrow"
PENDING_TEXT = "Appointment details pending"
PROMO_TEXT = "Half price today"
EXCLUDED_TEXT = "Account update from bank"
PHONE_TEXT = "Matched via phone jid"
STRANGER_TEXT = "unmatched personal note"
GROUP_BIZ_TEXT = "group biz secret"
STATUS_BIZ_TEXT = "status leaked text"
OUTBOUND_TEXT = "Thanks from me"
VISIBLE_TEXT = "visible text wins"

ALL_MESSAGE_TEXTS = (
    PERSONAL_TEXT,
    GROUP_TEXT,
    STATUS_TEXT,
    BROADCAST_TEXT,
    CHANNEL_TEXT,
    CERTIFIED_TEXT,
    MARKETING_TEXT,
    HIDDEN_MARKETING_TEXT,
    UTILITY_TEXT,
    PENDING_TEXT,
    PROMO_TEXT,
    EXCLUDED_TEXT,
    PHONE_TEXT,
    STRANGER_TEXT,
    GROUP_BIZ_TEXT,
    STATUS_BIZ_TEXT,
    OUTBOUND_TEXT,
    VISIBLE_TEXT,
)

CERTIFIED_JID = "certified@s.whatsapp.net"
CERTIFIED_NAME = "Certified Shop"
UTILITY_JID = "utility-shop@s.whatsapp.net"
UTILITY_NAME = "Utility Shop"
PENDING_JID = "profile-pending@s.whatsapp.net"
PENDING_NAME = "Pending Clinic"
PROMO_JID = "marketing-only@s.whatsapp.net"
EXCLUDED_JID = "excluded-cert@s.whatsapp.net"
EXCLUDED_NAME = "Excluded Bank"
PHONE_JID = "phone-match@s.whatsapp.net"
PHONE_NAME = "Phone Match Shop"
STRANGER_JID = "stranger@s.whatsapp.net"
STATUS_BIZ_JID = "status@broadcast"
GROUP_BIZ_JID = "group-biz@g.us"


def apple_to_datetime(apple_seconds: int) -> datetime:
    """UTC time for a WhatsApp ``ZMESSAGEDATE`` value."""
    return datetime.fromtimestamp(
        apple_seconds + APPLE_EPOCH_OFFSET,
        tz=timezone.utc,
    )


def template_blob(body: str, category: str) -> bytes:
    """Type-19 blob: body at 24.1.6, category at 24.7."""
    wrapper = _pb_msg(1, _pb_string(6, body)) + _pb_string(7, category)
    return _pb_msg(24, wrapper)


def build_whatsapp_root(root: Path) -> Path:
    """Create ChatStorage, Biz, and LID under *root* and return *root*."""
    biz_dir = root / "Biz"
    biz_dir.mkdir(parents=True, exist_ok=True)

    chat = sqlite3.connect(root / "ChatStorage.sqlite")
    biz = sqlite3.connect(biz_dir / "Biz.sqlite")
    lid = sqlite3.connect(root / "LID.sqlite")
    try:
        _populate_chat(chat)
        _populate_biz(biz)
        _populate_lid(lid)
    finally:
        chat.close()
        biz.close()
        lid.close()
    return root


def _populate_chat(conn: sqlite3.Connection) -> None:
    conn.executescript(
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
        CREATE TABLE ZWAMEDIAITEM (
            Z_PK INTEGER PRIMARY KEY,
            ZMETADATA BLOB
        );
        """
    )
    # Partner names differ from verified names so a leak via ZPARTNERNAME shows up.
    sessions = [
        (1, CERTIFIED_JID, 0, "Certified Chat Title"),
        (2, UTILITY_JID, 0, "Utility Chat Title"),
        (3, PENDING_JID, 0, "Pending Chat Title"),
        (4, PROMO_JID, 0, "Promo Chat Title"),
        (5, EXCLUDED_JID, 0, "Excluded Chat Title"),
        (6, PHONE_JID, 0, "Phone Chat Title"),
        (7, "friend@s.whatsapp.net", 0, "Friend"),
        (8, "family@g.us", 1, "Family Group"),
        (9, "status-session@broadcast", 2, "Status Updates"),
        (10, "list@broadcast", 3, "Broadcast List"),
        (11, "news@newsletter", 4, "News Channel"),
        # One-to-one session type, but a status JID that is also certified.
        (12, STATUS_BIZ_JID, 0, "Status Biz Title"),
        (13, GROUP_BIZ_JID, 1, "Group Biz Title"),
        (14, STRANGER_JID, 0, "Stranger"),
    ]
    conn.executemany(
        "INSERT INTO ZWACHATSESSION VALUES (?, ?, ?, ?)",
        sessions,
    )
    conn.executemany(
        "INSERT INTO ZWAMEDIAITEM VALUES (?, ?)",
        [
            (1, template_blob(MARKETING_TEXT, "MARKETING")),
            (2, b"\x00\x01not-a-template"),
            (3, template_blob(UTILITY_TEXT, "UTILITY")),
            (4, template_blob(HIDDEN_MARKETING_TEXT, "MARKETING")),
            (5, template_blob(PROMO_TEXT, "MARKETING")),
            # Outbound UTILITY must not pre-approve the sender.
            (6, template_blob(UTILITY_TEXT, "UTILITY")),
        ],
    )
    messages = [
        # pk, chat, text, date, type, from_me, media
        (1, 1, CERTIFIED_TEXT, OLD_APPLE, 0, 0, None),
        (2, 1, None, MID_APPLE, 19, 0, 1),
        (3, 1, None, MID_APPLE, 19, 0, 2),
        (4, 1, VISIBLE_TEXT, LATER_APPLE, 19, 0, 4),
        (5, 1, OUTBOUND_TEXT, OLD_APPLE, 0, 1, None),
        (6, 2, None, OLD_APPLE, 19, 0, 3),
        (7, 3, PENDING_TEXT, OLD_APPLE, 0, 0, None),
        (8, 4, None, OLD_APPLE, 19, 0, 5),
        (9, 4, None, OLD_APPLE, 19, 1, 6),
        (10, 5, EXCLUDED_TEXT, OLD_APPLE, 0, 0, None),
        (11, 6, PHONE_TEXT, OLD_APPLE, 0, 0, None),
        (12, 7, PERSONAL_TEXT, NEWEST_APPLE, 0, 0, None),
        (13, 8, GROUP_TEXT, OLD_APPLE, 0, 0, None),
        (14, 9, STATUS_TEXT, OLD_APPLE, 0, 0, None),
        (15, 10, BROADCAST_TEXT, OLD_APPLE, 0, 0, None),
        (16, 11, CHANNEL_TEXT, OLD_APPLE, 0, 0, None),
        (17, 12, STATUS_BIZ_TEXT, OLD_APPLE, 0, 0, None),
        (18, 13, GROUP_BIZ_TEXT, OLD_APPLE, 0, 0, None),
        (19, 14, STRANGER_TEXT, OLD_APPLE, 0, 0, None),
    ]
    conn.executemany(
        "INSERT INTO ZWAMESSAGE VALUES (?, ?, ?, ?, ?, ?, ?)",
        messages,
    )
    conn.commit()


def _populate_biz(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE ZWABIZVERIFIEDNAMEDATA (
            ZJID TEXT,
            ZPHONENUMBERJID TEXT,
            ZVERIFIEDNAME TEXT,
            ZVERIFICATIONLEVEL INTEGER
        );
        CREATE TABLE ZWABIZPROFILEDATA (
            ZJID TEXT,
            ZPHONENUMBERJID TEXT,
            ZNAME TEXT,
            ZCATEGORY TEXT
        );
        """
    )
    # Chat JID matches ZPHONENUMBERJID, not ZJID, for the certified shop and
    # the phone-match shop. Profile-pending is matched the same way.
    conn.executemany(
        "INSERT INTO ZWABIZVERIFIEDNAMEDATA VALUES (?, ?, ?, ?)",
        [
            ("certified-lid@lid", CERTIFIED_JID, CERTIFIED_NAME, 2),
            (EXCLUDED_JID, None, EXCLUDED_NAME, 2),
            ("phone-lid@lid", PHONE_JID, PHONE_NAME, 2),
            (STATUS_BIZ_JID, None, "Status Biz", 2),
            (GROUP_BIZ_JID, None, "Group Biz", 2),
        ],
    )
    conn.executemany(
        "INSERT INTO ZWABIZPROFILEDATA VALUES (?, ?, ?, ?)",
        [
            ("utility-lid@lid", UTILITY_JID, UTILITY_NAME, "Retail"),
            ("pending-lid@lid", PENDING_JID, PENDING_NAME, "Health"),
            (PROMO_JID, None, "Promo Stand", "Ads"),
        ],
    )
    conn.commit()


def _populate_lid(conn: sqlite3.Connection) -> None:
    # A mapping for the stranger must not turn that chat into a business.
    conn.execute(
        """
        CREATE TABLE ZWAPHONENUMBERLIDPAIR (
            ZPHONENUMBER TEXT,
            ZLID TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO ZWAPHONENUMBERLIDPAIR VALUES (?, ?)",
        (STRANGER_JID, "stranger@lid"),
    )
    conn.commit()
