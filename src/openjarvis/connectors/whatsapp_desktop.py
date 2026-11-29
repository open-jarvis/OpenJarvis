"""WhatsApp Mac desktop connector.

Reads the app's Group Container read-only and yields business chats only.
Personal chats, groups, status, broadcasts, and channels never become
documents: callers cannot opt out of that filter. An unreadable file or a
layout that is not the one this module recognises yields nothing.
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator
from urllib.parse import quote

from openjarvis.connectors._stubs import BaseConnector, Document, SyncStatus
from openjarvis.connectors.whatsapp_businesses import (
    BusinessDecisions,
    is_approved,
    is_excluded,
    load_business_decisions,
)
from openjarvis.connectors.whatsapp_template import (
    TemplateDecode,
    decode_template_metadata,
)
from openjarvis.core.registry import ConnectorRegistry

logger = logging.getLogger(__name__)

_Connection = sqlite3.Connection

DEFAULT_ROOT = (
    Path.home() / "Library/Group Containers/group.net.whatsapp.WhatsApp.shared"
)

# 2001-01-01 UTC. WhatsApp stores ZMESSAGEDATE as seconds since this instant.
_APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)
_EMPTY_TEMPLATE = TemplateDecode(body="", category="", button_texts=[])
# Status, broadcast lists, and channels are not always ZSESSIONTYPE != 0.
_NON_DIRECT_SUFFIXES = ("@g.us", "@broadcast", "@newsletter")
_IN_CHUNK = 400

_MESSAGE_SQL = (
    "SELECT m.Z_PK, m.ZCHATSESSION, m.ZTEXT, m.ZMESSAGEDATE, m.ZMESSAGETYPE, "
    "m.ZISFROMME, mi.ZMETADATA "
    "FROM ZWAMESSAGE m "
    "LEFT JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM "
    "WHERE m.ZISFROMME = 0 AND m.ZCHATSESSION IN "
)
_UTILITY_SQL = (
    "SELECT m.ZCHATSESSION, mi.ZMETADATA "
    "FROM ZWAMESSAGE m "
    "JOIN ZWAMEDIAITEM mi ON mi.Z_PK = m.ZMEDIAITEM "
    "WHERE m.ZISFROMME = 0 AND mi.ZMETADATA IS NOT NULL "
    "AND m.ZCHATSESSION IN "
)
_DATE_SQL = (
    "SELECT ZCHATSESSION, MAX(ZMESSAGEDATE) FROM ZWAMESSAGE WHERE ZCHATSESSION IN "
)


@dataclass(frozen=True, slots=True)
class ReviewCandidate:
    """A business chat the user can approve or exclude.

    Fields are name, category, last-message date, jid, and tier only.
    Message text is not available here.
    """

    name: str
    category: str
    last_message_date: datetime | None
    jid: str
    tier: str


@dataclass
class _BusinessChat:
    pk: int
    jid: str
    name: str
    category: str
    tier: str
    include: bool


def _ro_uri(path: Path) -> str:
    # "Group Containers" contains a space. SQLite splits an unescaped URI.
    encoded = quote(path.resolve().as_posix(), safe="/")
    return f"file:{encoded}?mode=ro"


@contextmanager
def _ro(path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(_ro_uri(path), uri=True)
    try:
        conn.execute("PRAGMA query_only = ON")
        yield conn
    finally:
        conn.close()


def _apple_to_datetime(apple_seconds: int) -> datetime:
    return _APPLE_EPOCH + timedelta(seconds=apple_seconds)


def _as_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _as_bytes(blob: object) -> bytes | None:
    if isinstance(blob, bytes):
        return blob
    if isinstance(blob, memoryview):
        return blob.tobytes()
    return None


def _remember(index: dict, jid: object, value: object) -> None:
    if isinstance(jid, str) and jid:
        index[jid] = value


def _biz_maps(
    conn: sqlite3.Connection,
) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    """Certified names and profiles, keyed by both JID columns.

    ``ZVERIFICATIONLEVEL`` is selected so a missing column is an unrecognised
    layout. Any row in the certified-name table is certified; the level is
    not a second filter. LID pairs are not consulted.
    """
    # WhatsApp schema differs across app versions. The certified-name column
    # has shipped as ZVERIFIEDNAME, ZCERTIFIEDNAME, and ZNAME. Keep this
    # read-only probe local to Biz.sqlite and fail closed if none exists.
    cols = {
        str(row[1]).upper()
        for row in conn.execute("PRAGMA table_info('ZWABIZVERIFIEDNAMEDATA')")
    }
    if "ZVERIFIEDNAME" in cols:
        name_col = "ZVERIFIEDNAME"
    elif "ZCERTIFIEDNAME" in cols:
        name_col = "ZCERTIFIEDNAME"
    elif "ZNAME" in cols:
        name_col = "ZNAME"
    else:
        raise sqlite3.OperationalError(
            "no such column: ZVERIFIEDNAME or ZCERTIFIEDNAME or ZNAME"
        )

    certified: dict[str, str] = {}
    rows = conn.execute(
        f"SELECT ZJID, ZPHONENUMBERJID, {name_col}, ZVERIFICATIONLEVEL "
        "FROM ZWABIZVERIFIEDNAMEDATA"
    )
    for zjid, phone, name, _level in rows:
        label = name if isinstance(name, str) else ""
        _remember(certified, zjid, label)
        _remember(certified, phone, label)

    profile_cols = {
        str(row[1]).upper()
        for row in conn.execute("PRAGMA table_info('ZWABIZPROFILEDATA')")
    }
    phone_col = (
        "ZPHONENUMBERJID"
        if "ZPHONENUMBERJID" in profile_cols
        else ("ZOBAPHONENUMBER" if "ZOBAPHONENUMBER" in profile_cols else None)
    )
    if "ZCATEGORY" in profile_cols:
        category_col = "ZCATEGORY"
    elif "ZCANONICALVERTICAL" in profile_cols:
        category_col = "ZCANONICALVERTICAL"
    else:
        category_col = "ZVERTICAL"
    name_col = "ZNAME" if "ZNAME" in profile_cols else "ZPARENTCOMPANYNAME"
    profiles: dict[str, tuple[str, str]] = {}
    phone_select = phone_col if phone_col is not None else "NULL"
    rows = conn.execute(
        "SELECT ZJID, "
        f"{phone_select}, {name_col}, {category_col} "
        "FROM ZWABIZPROFILEDATA"
    )
    for zjid, phone, name, category in rows:
        info = (
            name if isinstance(name, str) else "",
            category if isinstance(category, str) else "",
        )
        _remember(profiles, zjid, info)
        _remember(profiles, phone, info)
    return certified, profiles


def _is_direct(session_type: object, jid: str) -> bool:
    if isinstance(session_type, bool) or not isinstance(session_type, int):
        return False
    if session_type != 0:
        return False
    return not jid.lower().endswith(_NON_DIRECT_SUFFIXES)


def _resolve(
    jid: str,
    certified: dict[str, str],
    profiles: dict[str, tuple[str, str]],
) -> tuple[str, str, str] | None:
    if jid in certified:
        category = profiles[jid][1] if jid in profiles else ""
        return certified[jid] or jid, category, "certified"
    if jid in profiles:
        name, category = profiles[jid]
        return name or jid, category, "profile"
    return None


def _rows_in(
    conn: sqlite3.Connection,
    sql_before_in: str,
    sql_after_in: str,
    keys: list[int],
) -> list[tuple]:
    """Run *sql* for *keys*. Only the placeholder count is interpolated."""
    if not keys:
        return []
    found: list[tuple] = []
    for start in range(0, len(keys), _IN_CHUNK):
        chunk = keys[start : start + _IN_CHUNK]
        placeholders = ",".join("?" for _ in chunk)
        statement = sql_before_in + "(" + placeholders + ")" + sql_after_in
        found.extend(conn.execute(statement, chunk))
    return found


def _utility_pks(conn: sqlite3.Connection, pks: list[int]) -> set[int]:
    """Profile chats that have received a UTILITY template.

    Only metadata is read, and only for these chats. ``ZTEXT`` stays in the
    database. An outbound template does not count: ``ZISFROMME`` is the user.
    """
    found: set[int] = set()
    for chat_pk, blob in _rows_in(conn, _UTILITY_SQL, "", pks):
        pk = int(chat_pk)
        if pk in found:
            continue
        raw = _as_bytes(blob)
        if raw is None:
            continue
        if decode_template_metadata(raw).category == "UTILITY":
            found.add(pk)
    return found


def _business_chats(
    chat: sqlite3.Connection,
    biz: sqlite3.Connection,
    decisions: BusinessDecisions,
) -> list[_BusinessChat]:
    """Matched one-to-one businesses that are not excluded.

    Unmatched chats are personal and are not returned, so later queries never
    ask for their messages. ``ZPARTNERNAME`` is selected only to reject a
    layout that dropped that column.
    """
    certified, profiles = _biz_maps(biz)
    chats: list[_BusinessChat] = []
    sessions = chat.execute(
        "SELECT Z_PK, ZCONTACTJID, ZSESSIONTYPE, ZPARTNERNAME FROM ZWACHATSESSION"
    )
    for pk, jid, session_type, _partner in sessions:
        if not isinstance(jid, str) or not _is_direct(session_type, jid):
            continue
        if is_excluded(jid, decisions):
            continue
        resolved = _resolve(jid, certified, profiles)
        if resolved is None:
            continue
        name, category, tier = resolved
        chats.append(
            _BusinessChat(
                pk=int(pk),
                jid=jid,
                name=name,
                category=category,
                tier=tier,
                include=tier == "certified",
            )
        )

    utility = _utility_pks(chat, [item.pk for item in chats if item.tier == "profile"])
    for item in chats:
        if item.tier != "profile":
            continue
        if item.pk in utility:
            item.tier = "utility_preapproved"
            item.include = True
        else:
            item.include = is_approved(item.jid, decisions)
    return chats


def _message_content(
    text: object,
    message_type: int,
    decoded: TemplateDecode,
    name: str,
) -> str:
    # Plain text wins. Type 19 falls back to the template body, then a label
    # that names the business without inventing text the blob did not hold.
    # MARKETING stays in the document; the digest source drops it later.
    if isinstance(text, str) and text.strip():
        return text.strip()
    if message_type == 19 and decoded.body:
        return decoded.body
    return f"update from {name}"


def _documents(
    chats: list[_BusinessChat],
    rows: list[tuple],
    since: datetime | None,
) -> list[Document]:
    included = {item.pk: item for item in chats if item.include}
    cutoff = _as_utc(since) if since is not None else None
    documents: list[Document] = []
    ordered = sorted(rows, key=lambda row: (int(row[3] or 0), int(row[0])))
    for pk, chat_pk, text, apple, message_type, _from_me, blob in ordered:
        chat = included.get(int(chat_pk))
        if chat is None:
            continue
        timestamp = _apple_to_datetime(int(apple or 0))
        if cutoff is not None and timestamp < cutoff:
            continue
        raw = _as_bytes(blob)
        decoded = decode_template_metadata(raw) if raw is not None else _EMPTY_TEMPLATE
        kind = int(message_type or 0)
        documents.append(
            Document(
                doc_id=f"whatsapp_desktop:{int(pk)}",
                source="whatsapp_desktop",
                doc_type="message",
                content=_message_content(text, kind, decoded, chat.name),
                title=chat.name,
                author=chat.name,
                timestamp=timestamp,
                metadata={
                    "business_tier": chat.tier,
                    "message_type": kind,
                    "template_category": decoded.category,
                    "button_texts": list(decoded.button_texts),
                    "chat_jid": chat.jid,
                },
            )
        )
    return documents


@ConnectorRegistry.register("whatsapp_desktop")
class WhatsAppDesktopConnector(BaseConnector):
    """Business messages from the WhatsApp Mac app's local database."""

    connector_id = "whatsapp_desktop"
    display_name = "WhatsApp Desktop"
    auth_type = "local"

    def __init__(self, root: str | Path = "", decisions_path: str = "") -> None:
        self._root = Path(root) if root else DEFAULT_ROOT
        self._decisions_path = decisions_path
        self._items_synced = 0
        self._items_total = 0
        self._last_sync: datetime | None = None

    def is_connected(self) -> bool:
        """True when ChatStorage.sqlite is present at the configured root."""
        try:
            return (self._root / "ChatStorage.sqlite").is_file()
        except OSError:
            return False

    def disconnect(self) -> None:
        """No credentials to revoke. The database files stay on disk."""

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
    ) -> Iterator[Document]:
        """Yield inbound messages from included business chats.

        *cursor* is unused: each call reads the current database. On
        ``PermissionError``, ``sqlite3.OperationalError``, or a missing
        table or column, the iterator is empty.
        """
        del cursor
        self._items_synced = 0
        self._items_total = 0
        documents = self._guarded(lambda: self._load_documents(since))
        if documents is None:
            return
        self._items_synced = len(documents)
        self._items_total = len(documents)
        self._last_sync = datetime.now(timezone.utc)
        yield from documents

    def sync_status(self) -> SyncStatus:
        """Progress of the most recent :meth:`sync`."""
        return SyncStatus(
            state="idle",
            items_synced=self._items_synced,
            items_total=self._items_total,
            last_sync=self._last_sync,
        )

    def list_review_candidates(self) -> list[ReviewCandidate]:
        """Business chats still in play, without message text.

        Excluded jids are omitted. Personal and non-direct chats are never
        listed. A read or schema failure returns an empty list.
        """
        found = self._guarded(self._load_candidates)
        if found is None:
            return []
        return found

    def newest_message_age_hours(self) -> float | None:
        """Hours since the newest row in ChatStorage, or None if it is empty.

        The max is taken over every chat, not only businesses: staleness means
        the app has not synced. Permission and schema errors propagate so a
        caller can tell those apart from an empty history.
        """
        with self._layout() as (chat, _biz, _lid):
            row = chat.execute("SELECT MAX(ZMESSAGEDATE) FROM ZWAMESSAGE").fetchone()
        apple = None if row is None else row[0]
        if apple is None:
            return None
        age = datetime.now(timezone.utc) - _apple_to_datetime(int(apple))
        return age.total_seconds() / 3600

    def _decisions(self) -> BusinessDecisions:
        if not self._decisions_path:
            return load_business_decisions()
        return load_business_decisions(Path(self._decisions_path))

    @contextmanager
    def _layout(self) -> Iterator[tuple[_Connection, _Connection, _Connection]]:
        """Open ChatStorage, Biz, and LID read-only.

        LID is probed and then ignored. On the reference machine its pair
        table is empty, and a row in it must not turn a personal chat into
        a business.
        """
        with (
            _ro(self._root / "ChatStorage.sqlite") as chat,
            _ro(self._root / "Biz" / "Biz.sqlite") as biz,
            _ro(self._root / "LID.sqlite") as lid,
        ):
            lid.execute("SELECT 1 FROM ZWAPHONENUMBERLIDPAIR LIMIT 0")
            yield chat, biz, lid

    def _guarded(self, load):
        try:
            return load()
        except (PermissionError, sqlite3.OperationalError) as exc:
            logger.warning("whatsapp_desktop skipped: %s", exc)
            return None

    def _load_documents(self, since: datetime | None) -> list[Document]:
        with self._layout() as (chat, biz, _lid):
            chats = _business_chats(chat, biz, self._decisions())
            included = [item.pk for item in chats if item.include]
            rows = _rows_in(chat, _MESSAGE_SQL, "", included)
        return _documents(chats, rows, since)

    def _load_candidates(self) -> list[ReviewCandidate]:
        with self._layout() as (chat, biz, _lid):
            chats = _business_chats(chat, biz, self._decisions())
            date_rows = _rows_in(
                chat,
                _DATE_SQL,
                " GROUP BY ZCHATSESSION",
                [item.pk for item in chats],
            )
        last_apple = {int(pk): apple for pk, apple in date_rows}
        candidates = [
            ReviewCandidate(
                name=item.name,
                category=item.category,
                last_message_date=(
                    _apple_to_datetime(int(last_apple[item.pk]))
                    if last_apple.get(item.pk) is not None
                    else None
                ),
                jid=item.jid,
                tier=item.tier,
            )
            for item in chats
        ]
        candidates.sort(key=lambda candidate: candidate.jid)
        return candidates
