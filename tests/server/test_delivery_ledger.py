"""Delivery ledger (SessionStore): schema, transitions, sanitisation, claims.

Pure sqlite under ``tmp_path``; no adapter, no network.

What the states mean (documented in ``session_store.py`` and re-asserted here):

* ``delivered``        -- Telegram acknowledged EVERY chunk (message ids).
* ``delivery_failed``  -- definitely NOT accepted; safe to retry within bounds.
* ``delivery_unknown`` -- ambiguous / partial; never resent automatically.

Not exactly-once: at-least-once for definitely-not-accepted failures inside the
bounded retries, no automatic resend for unknown outcomes.
"""

from __future__ import annotations

import itertools
import json
import os
import sqlite3
from pathlib import Path

import pytest

from openjarvis.server import session_store as ss
from openjarvis.server.session_store import SessionStore
from tests.channels.telegram_delivery_helpers import (
    CHAT,
    REQUESTER,
    SESSION_KEY,
    TOKEN,
    TOKEN_URL,
    age_rows,
    db_file_text,
)

CID = "tg-7001"
STATES = list(ss.DELIVERY_STATES)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "sessions.db"


@pytest.fixture
def store(db_path: Path):
    s = SessionStore(db_path=str(db_path))
    yield s
    try:
        s.close()
    except Exception:
        pass


def begin(store: SessionStore, correlation_id: str = CID, **overrides) -> bool:
    fields = {
        "update_id": correlation_id.removeprefix("tg-"),
        "chat_id": CHAT,
        "requester_id": REQUESTER,
        "owner_id": REQUESTER,
        "session_key": SESSION_KEY,
        "reply_to_message_id": "55",
    }
    fields.update(overrides)
    return store.begin_delivery("telegram", correlation_id, **fields)


def drive(store: SessionStore, path: list[str], correlation_id: str = CID) -> None:
    for state in path:
        assert store.advance_delivery("telegram", correlation_id, state) is True


# ---------------------------------------------------------------------------
# Schema + migration safety for the existing live database
# ---------------------------------------------------------------------------


class TestSchema:
    def test_table_is_created_alongside_the_existing_tables(self, store):
        tables = {
            row[0]
            for row in store._db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {
            "channel_sessions",
            "channel_update_receipts",
            "channel_notification_deliveries",
            "channel_delivery_ledger",
            "channel_request_jobs",
        } <= tables

    def test_reopening_is_idempotent_and_keeps_rows(self, db_path):
        first = SessionStore(db_path=str(db_path))
        begin(first)
        drive(first, ["processing", "reply_generated"])
        first.close()

        second = SessionStore(db_path=str(db_path))
        third = SessionStore(db_path=str(db_path))  # a second opener is harmless
        row = third.get_delivery(CID)
        assert row is not None and row["state"] == "reply_generated"
        second.close()
        third.close()

    def test_pending_notification_process_is_rebound_on_reopen(self, db_path):
        first = SessionStore(db_path=str(db_path))
        assert first.queue_notification(
            "restart:notification",
            "telegram",
            CHAT,
            "restart-safe",
            requester_id=REQUESTER,
            owner_id=REQUESTER,
            process_id="process:999999",
        )
        first.close()

        second = SessionStore(db_path=str(db_path))
        row = second._db.execute(
            "SELECT process_id FROM channel_notification_deliveries "
            "WHERE dedup_key = ?",
            ("restart:notification",),
        ).fetchone()
        assert row is not None
        assert row["process_id"] == f"process:{os.getpid()}"
        assert second.mark_notification_status(
            "restart:notification",
            "sent",
            process_id=f"process:{os.getpid()}",
        )
        second.close()

    def test_notification_claim_is_scoped_to_one_process(self, db_path):
        store = SessionStore(db_path=str(db_path))
        assert store.queue_notification(
            "claim:notification",
            "telegram",
            CHAT,
            "claim-safe",
            requester_id=REQUESTER,
            owner_id=REQUESTER,
            process_id="process:first",
        )
        store._db.execute(
            "UPDATE channel_notification_deliveries "
            "SET process_id = ? WHERE dedup_key = ?",
            ("process:first", "claim:notification"),
        )
        store._db.commit()

        assert store.claim_notification(
            "claim:notification",
            "process:first",
            requester_id=REQUESTER,
            owner_id=REQUESTER,
            recipient=CHAT,
        )
        assert not store.claim_notification(
            "claim:notification",
            "process:second",
            requester_id=REQUESTER,
            owner_id=REQUESTER,
            recipient=CHAT,
        )
        store.close()

    def test_database_without_the_ledger_is_upgraded_in_place(self, db_path):
        """The live DB predates the ledger: opening it adds the table and loses
        nothing in the tables that were already there."""
        legacy = sqlite3.connect(str(db_path))
        legacy.executescript(
            """
            CREATE TABLE channel_sessions (
                sender_id TEXT NOT NULL, channel_type TEXT NOT NULL,
                conversation_history TEXT NOT NULL DEFAULT '[]',
                preferred_notification_channel TEXT, notification_recipient TEXT,
                requester_id TEXT, owner_id TEXT, pending_response TEXT,
                created_at TIMESTAMP DEFAULT (datetime('now')),
                updated_at TIMESTAMP DEFAULT (datetime('now')),
                PRIMARY KEY (sender_id, channel_type));
            CREATE TABLE channel_update_receipts (
                channel_type TEXT NOT NULL, update_id TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT (datetime('now')),
                PRIMARY KEY (channel_type, update_id));
            INSERT INTO channel_update_receipts (channel_type, update_id)
                VALUES ('telegram', '41');
            INSERT INTO channel_sessions (sender_id, channel_type, requester_id,
                owner_id, conversation_history)
                VALUES ('telegram:owner:o:sender:s', 'telegram', 'o', 'o',
                        '[{"role": "user", "content": "kept"}]');
            """
        )
        legacy.commit()
        legacy.close()

        upgraded = SessionStore(db_path=str(db_path))

        assert (
            upgraded._db.execute(
                "SELECT update_id FROM channel_update_receipts"
            ).fetchall()[0][0]
            == "41"
        )
        history = upgraded._db.execute(
            "SELECT conversation_history FROM channel_sessions"
        ).fetchone()[0]
        assert json.loads(history)[0]["content"] == "kept"
        assert begin(upgraded) is True  # the new table works
        # ... and the notification queue (created by the same script) still does.
        assert upgraded.queue_notification(
            "k", "telegram", CHAT, "m", requester_id=REQUESTER, owner_id=REQUESTER
        )
        upgraded.close()

    def test_ledger_table_from_an_older_build_gains_missing_columns(self, db_path):
        legacy = sqlite3.connect(str(db_path))
        legacy.execute(
            "CREATE TABLE channel_delivery_ledger (channel_type TEXT NOT NULL, "
            "correlation_id TEXT NOT NULL, state TEXT NOT NULL, "
            "PRIMARY KEY (channel_type, correlation_id))"
        )
        legacy.execute(
            "INSERT INTO channel_delivery_ledger VALUES ('telegram','tg-1','received')"
        )
        legacy.commit()
        legacy.close()

        upgraded = SessionStore(db_path=str(db_path))

        columns = {
            row[1]
            for row in upgraded._db.execute(
                "PRAGMA table_info(channel_delivery_ledger)"
            )
        }
        assert {name for name, _ddl in ss._LEDGER_COLUMNS} <= columns
        assert upgraded.get_delivery("tg-1")["state"] == "received"  # row survives
        upgraded.close()

    def test_state_column_rejects_unknown_values(self, store):
        with pytest.raises(sqlite3.IntegrityError):
            store._db.execute(
                "INSERT INTO channel_delivery_ledger (channel_type, correlation_id, "
                "state) VALUES ('telegram', 'x', 'bogus')"
            )


# ---------------------------------------------------------------------------
# Explicit, validated transitions; terminal states never regress
# ---------------------------------------------------------------------------

ALLOWED = {
    ("received", "processing"),
    ("received", "ignored"),
    ("received", "interrupted"),
    ("received", "delivery_failed"),
    ("processing", "reply_generated"),
    ("processing", "ignored"),
    ("processing", "interrupted"),
    ("processing", "delivery_failed"),
    ("reply_generated", "send_attempted"),
    ("reply_generated", "interrupted"),
    ("reply_generated", "delivery_failed"),
    ("send_attempted", "delivered"),
    ("send_attempted", "delivery_failed"),
    ("send_attempted", "delivery_unknown"),
}

PATH_TO = {
    "received": [],
    "processing": ["processing"],
    "reply_generated": ["processing", "reply_generated"],
    "send_attempted": ["processing", "reply_generated", "send_attempted"],
    "delivered": ["processing", "reply_generated", "send_attempted", "delivered"],
    "delivery_failed": ["processing", "reply_generated", "delivery_failed"],
    "delivery_unknown": [
        "processing",
        "reply_generated",
        "send_attempted",
        "delivery_unknown",
    ],
    "interrupted": ["interrupted"],
    "ignored": ["processing", "ignored"],
}


class TestTransitions:
    def test_the_documented_happy_path(self, store):
        assert begin(store) is True
        assert store.get_delivery(CID)["state"] == "received"
        drive(store, ["processing", "reply_generated", "send_attempted", "delivered"])
        assert store.get_delivery(CID)["state"] == "delivered"

    @pytest.mark.parametrize(
        ("current", "target"), list(itertools.product(STATES, STATES))
    )
    def test_every_state_pair_follows_the_table(self, store, current, target):
        begin(store)
        drive(store, PATH_TO[current])
        assert store.get_delivery(CID)["state"] == current

        applied = store.advance_delivery("telegram", CID, target)

        assert applied is ((current, target) in ALLOWED)
        expected = target if applied else current
        assert store.get_delivery(CID)["state"] == expected

    @pytest.mark.parametrize("terminal", sorted(ss.DELIVERY_TERMINAL_STATES))
    def test_terminal_states_never_regress(self, store, terminal):
        begin(store)
        drive(store, PATH_TO[terminal])
        before = store.get_delivery(CID)

        for target in STATES:
            assert store.advance_delivery("telegram", CID, target) is False

        assert store.get_delivery(CID) == before  # nothing moved, nothing rewritten

    def test_terminal_state_table_matches_the_documented_set(self):
        assert ss.DELIVERY_TERMINAL_STATES == {
            "delivered",
            "delivery_failed",
            "delivery_unknown",
            "interrupted",
            "ignored",
        }
        assert set(ss.DELIVERY_NON_TERMINAL_STATES) == {
            "received",
            "processing",
            "reply_generated",
            "send_attempted",
        }

    def test_unknown_row_and_unknown_state(self, store):
        assert store.advance_delivery("telegram", "missing", "processing") is False
        begin(store)
        with pytest.raises(ValueError):
            store.advance_delivery("telegram", CID, "teleported")

    def test_expected_from_is_a_compare_and_swap(self, store):
        begin(store)
        drive(store, ["processing", "reply_generated"])

        assert (
            store.advance_delivery(
                "telegram", CID, "send_attempted", expected_from="processing"
            )
            is False
        )
        assert (
            store.advance_delivery(
                "telegram", CID, "send_attempted", expected_from="reply_generated"
            )
            is True
        )
        # A second claimant of the same transition loses.
        assert (
            store.advance_delivery(
                "telegram", CID, "send_attempted", expected_from="reply_generated"
            )
            is False
        )

    def test_begin_is_idempotent_and_never_creates_a_second_row(self, store):
        assert begin(store) is True
        drive(store, ["processing"])
        assert begin(store) is False  # duplicate
        assert store.get_delivery(CID)["state"] == "processing"  # untouched
        assert store.delivery_counts()["processing"] == 1
        assert sum(store.delivery_counts().values()) == 1

    def test_begin_rejects_missing_identifiers(self, store):
        assert store.begin_delivery("", CID) is False
        assert store.begin_delivery("telegram", "") is False

    def test_old_terminal_rows_are_pruned_as_new_updates_arrive(self, store):
        begin(store, "tg-old")
        drive(store, ["processing", "ignored"], "tg-old")
        begin(store, "tg-open")  # a non-terminal row is never pruned
        store._db.execute(
            "UPDATE channel_delivery_ledger SET updated_at = updated_at - ?",
            (40 * 86400,),
        )
        store._db.commit()

        assert begin(store, "tg-new") is True

        assert store.get_delivery("tg-old") is None
        assert store.get_delivery("tg-open") is not None
        assert store.get_delivery("tg-new") is not None

    def test_a_recycled_update_id_after_the_receipt_window_is_a_new_update(self, store):
        begin(store)
        drive(store, ["processing", "reply_generated", "send_attempted", "delivered"])
        # Inside the duplicate window the same id is still a duplicate ...
        store._db.execute(
            "UPDATE channel_delivery_ledger SET updated_at = updated_at - ?",
            (3 * 86400,),
        )
        store._db.commit()
        assert begin(store) is False
        assert store.get_delivery(CID)["state"] == "delivered"
        # ... past it (the receipt is gone too) Telegram has reused the id.
        store._db.execute(
            "UPDATE channel_delivery_ledger SET updated_at = updated_at - ?",
            (5 * 86400,),
        )
        store._db.commit()
        assert begin(store) is True
        assert store.get_delivery(CID)["state"] == "received"
        assert sum(store.delivery_counts().values()) == 1  # replaced, not duplicated

    def test_an_open_row_is_never_replaced_even_when_old(self, store):
        begin(store)
        drive(store, ["processing"])
        store._db.execute(
            "UPDATE channel_delivery_ledger SET updated_at = updated_at - ?",
            (10 * 86400,),
        )
        store._db.commit()
        assert begin(store) is False  # still the orphan recovery must handle
        assert store.get_delivery(CID)["state"] == "processing"


# ---------------------------------------------------------------------------
# What is recorded (and what must never be)
# ---------------------------------------------------------------------------


class TestRecordedFields:
    def test_accounting_is_stored_and_returned(self, store):
        begin(store)
        drive(store, ["processing", "reply_generated", "send_attempted"])

        store.advance_delivery(
            "telegram",
            CID,
            "delivered",
            attempts=3,
            accepted_chunks=2,
            total_chunks=2,
            message_ids=[9001, 9002],
            error_class="",
            http_status=None,
            retry_after=None,
        )

        row = store.get_delivery(CID, "telegram")
        assert row["attempts"] == 3
        assert (row["accepted_chunks"], row["total_chunks"]) == (2, 2)
        assert row["message_ids"] == [9001, 9002]
        assert row["created_at"] <= row["updated_at"]

    def test_failure_fields(self, store):
        begin(store)
        drive(store, ["processing", "reply_generated", "send_attempted"])
        store.advance_delivery(
            "telegram",
            CID,
            "delivery_failed",
            error_class="TelegramAPIError",
            http_status=429,
            retry_after=120.0,
        )
        row = store.get_delivery(CID)
        assert row["error_class"] == "TelegramAPIError"
        assert row["http_status"] == 429 and row["retry_after"] == 120.0

    def test_only_integer_message_ids_are_kept(self, store):
        begin(store)
        drive(store, ["processing", "reply_generated", "send_attempted"])
        store.advance_delivery(
            "telegram", CID, "delivered", message_ids=[7, "8", 9.5, True, None, 10]
        )
        assert store.get_delivery(CID)["message_ids"] == [7, 10]

    def test_public_view_has_only_safe_columns(self, store):
        begin(store)
        row = store.get_delivery(CID)
        assert set(row) == set(ss._LEDGER_PUBLIC_COLUMNS)
        for routing in ("chat_id", "requester_id", "owner_id", "session_key"):
            assert routing not in row

    def test_chat_and_requester_are_masked(self, store):
        begin(store)
        row = store.get_delivery(CID)
        assert row["chat_ref"] == f"*{CHAT[-4:]}"
        assert row["requester_ref"].startswith("h:")
        assert REQUESTER not in row["requester_ref"]
        rendered = repr(row) + repr(store.list_deliveries())
        for secret in (CHAT, REQUESTER, SESSION_KEY):
            assert secret not in rendered

    def test_internal_routing_row_keeps_what_recovery_needs(self, store):
        begin(store)
        routing = store.get_delivery_routing("telegram", correlation_id=CID)
        assert routing["chat_id"] == CHAT
        assert routing["requester_id"] == REQUESTER
        assert routing["owner_id"] == REQUESTER
        assert routing["session_key"] == SESSION_KEY
        assert routing["reply_to_message_id"] == "55"
        assert routing["boot_id"] == store.boot_id
        by_update = store.get_delivery_routing("telegram", update_id="7001")
        assert by_update["correlation_id"] == CID

    def test_free_text_labels_cannot_smuggle_a_token_url_or_body(self, store):
        begin(store)
        drive(store, ["processing", "reply_generated", "send_attempted"])
        store.advance_delivery(
            "telegram",
            CID,
            "delivery_failed",
            error_class=f"Boom at {TOKEN_URL} for {TOKEN}",
            reason="the user said: סיסמה-סודית " + "x" * 500,
            recovery_action=TOKEN,
        )
        row = store.get_delivery(CID)
        blob = json.dumps(row, ensure_ascii=False)
        assert TOKEN not in blob
        assert TOKEN.split(":", 1)[1] not in blob
        assert "api.telegram.org/bot" not in blob or "[REDACTED]" in blob
        assert " " not in row["error_class"] and " " not in row["reason"]
        assert len(row["error_class"]) <= 64 and len(row["reason"]) <= 64
        assert "סיסמה" not in blob  # non-label characters are dropped

    def test_database_file_never_contains_the_token(self, db_path, store):
        begin(store)
        drive(store, ["processing", "reply_generated", "send_attempted"])
        store.advance_delivery(
            "telegram", CID, "delivery_failed", error_class=f"E{TOKEN}", reason=TOKEN
        )
        store.close()
        raw = db_file_text(db_path)
        assert TOKEN not in raw and TOKEN.split(":", 1)[1] not in raw


# ---------------------------------------------------------------------------
# Diagnostics accessors
# ---------------------------------------------------------------------------


class TestAccessors:
    def test_get_delivery_unknown_and_channel_filter(self, store):
        assert store.get_delivery("nope") is None
        assert store.get_delivery("") is None
        begin(store)
        assert store.get_delivery(CID, "telegram") is not None
        assert store.get_delivery(CID, "slack") is None

    def test_list_filters_orders_and_limits(self, store):
        for n in range(5):
            begin(store, f"tg-{n}")
        drive(store, ["processing"], "tg-1")
        drive(store, ["processing", "reply_generated"], "tg-2")
        drive(store, ["processing", "reply_generated", "send_attempted"], "tg-3")
        store.advance_delivery("telegram", "tg-3", "delivered", message_ids=[1])

        everything = store.list_deliveries(limit=50)
        assert len(everything) == 5
        assert [r["correlation_id"] for r in everything][0] == "tg-3"  # newest update

        only_open = store.list_deliveries(states=["received", "processing"])
        assert {r["correlation_id"] for r in only_open} == {"tg-0", "tg-1", "tg-4"}
        assert store.list_deliveries(states=["delivered"])[0]["message_ids"] == [1]
        assert store.list_deliveries(limit=2) == everything[:2]
        assert store.list_deliveries(states=["no-such-state"]) == []
        assert store.list_deliveries(states=[]) == []
        assert store.list_deliveries(channel_type="slack") == []

    def test_counts_include_every_state(self, store):
        counts = store.delivery_counts()
        assert set(counts) == set(STATES) and not any(counts.values())
        begin(store)
        assert store.delivery_counts("telegram")["received"] == 1
        assert store.delivery_counts("slack")["received"] == 0


# ---------------------------------------------------------------------------
# Orphan claiming (the store half of crash recovery)
# ---------------------------------------------------------------------------


def second_boot(db_path: Path) -> SessionStore:
    """A new process lifetime on the same file."""
    return SessionStore(db_path=str(db_path))


class TestClaimOrphans:
    def make_rows(self, store: SessionStore) -> None:
        for n, path in enumerate(
            [
                [],  # received
                ["processing"],
                ["processing", "reply_generated"],
                ["processing", "reply_generated", "send_attempted"],
                ["processing", "reply_generated", "send_attempted", "delivered"],
                ["processing", "ignored"],
            ]
        ):
            begin(store, f"tg-{100 + n}")
            drive(store, path, f"tg-{100 + n}")

    def test_old_rows_of_a_dead_process_are_reclassified(self, db_path, store):
        self.make_rows(store)
        age_rows(store, 600)
        store.close()
        reborn = second_boot(db_path)

        claimed = reborn.claim_orphaned_deliveries("telegram", stale_after_seconds=60)

        assert {r["correlation_id"] for r in claimed["interrupted"]} == {
            "tg-100",
            "tg-101",
        }
        assert {r["correlation_id"] for r in claimed["reply_generated"]} == {"tg-102"}
        assert {r["correlation_id"] for r in claimed["unknown"]} == {"tg-103"}
        states = {r["correlation_id"]: r["state"] for r in reborn.list_deliveries()}
        assert states["tg-100"] == states["tg-101"] == "interrupted"
        assert states["tg-102"] == "reply_generated"  # caller resolves this one
        assert states["tg-103"] == "delivery_unknown"
        assert states["tg-104"] == "delivered" and states["tg-105"] == "ignored"
        reborn.close()

    def test_claim_is_idempotent(self, db_path, store):
        self.make_rows(store)
        age_rows(store, 600)
        store.close()
        reborn = second_boot(db_path)

        first = reborn.claim_orphaned_deliveries("telegram", stale_after_seconds=60)
        second = reborn.claim_orphaned_deliveries("telegram", stale_after_seconds=60)

        assert first["interrupted"] and first["unknown"]
        assert second["unknown"] == []  # already delivery_unknown
        assert second["interrupted"] == []
        # Interrupted rows whose notice was not queued yet are offered again so
        # a crash between claim and enqueue cannot lose the notice ...
        assert {r["correlation_id"] for r in second["notice_pending"]} == {
            "tg-100",
            "tg-101",
        }
        # ... until the caller records what it did.
        for cid_ in ("tg-100", "tg-101"):
            reborn.mark_delivery_recovery("telegram", cid_, "notice_queued")
        third = reborn.claim_orphaned_deliveries("telegram", stale_after_seconds=60)
        assert third["interrupted"] == third["notice_pending"] == third["unknown"] == []
        reborn.close()

    def test_fresh_rows_are_deferred_not_claimed(self, db_path, store):
        begin(store)
        store.close()
        reborn = second_boot(db_path)

        claimed = reborn.claim_orphaned_deliveries("telegram", stale_after_seconds=60)

        assert claimed["deferred"] == 1 and claimed["interrupted"] == []
        assert reborn.get_delivery(CID)["state"] == "received"
        # Once the row has aged past the threshold it is claimed.
        age_rows(reborn, 120)
        later = reborn.claim_orphaned_deliveries("telegram", stale_after_seconds=60)
        assert later["deferred"] == 0 and len(later["interrupted"]) == 1
        reborn.close()

    def test_rows_written_by_this_process_are_never_claimed(self, store):
        begin(store)
        drive(store, ["processing"])
        age_rows(store, 600)  # old, but this very process still owns it

        claimed = store.claim_orphaned_deliveries("telegram", stale_after_seconds=60)

        assert claimed["interrupted"] == [] and claimed["deferred"] == 0
        assert store.get_delivery(CID)["state"] == "processing"
        forced = store.claim_orphaned_deliveries(
            "telegram", stale_after_seconds=60, include_current_boot=True
        )
        assert len(forced["interrupted"]) == 1

    def test_other_channels_are_left_alone(self, db_path, store):
        store.begin_delivery("slack", "s-1", chat_id="C1", requester_id="slack:user:U")
        age_rows(store, 600)
        store.close()
        reborn = second_boot(db_path)
        claimed = reborn.claim_orphaned_deliveries("telegram", stale_after_seconds=60)
        assert claimed["interrupted"] == []
        assert reborn.get_delivery("s-1", "slack")["state"] == "received"
        reborn.close()

    def test_claim_is_bounded_by_limit(self, db_path, store):
        for n in range(8):
            begin(store, f"tg-{200 + n}")
        age_rows(store, 600)
        store.close()
        reborn = second_boot(db_path)
        claimed = reborn.claim_orphaned_deliveries(
            "telegram", stale_after_seconds=60, limit=3
        )
        assert len(claimed["interrupted"]) == 3
        reborn.close()

    def test_claim_records_why_and_what_next(self, db_path, store):
        begin(store, "tg-1")
        begin(store, "tg-2")
        drive(store, ["processing", "reply_generated", "send_attempted"], "tg-2")
        age_rows(store, 600)
        store.close()
        reborn = second_boot(db_path)
        reborn.claim_orphaned_deliveries("telegram", stale_after_seconds=60)
        first, second = reborn.get_delivery("tg-1"), reborn.get_delivery("tg-2")
        assert (first["reason"], first["recovery_action"]) == (
            "crash_before_reply",
            "notice_pending",
        )
        assert (second["reason"], second["recovery_action"]) == (
            "crash_during_send",
            "no_auto_resend",
        )
        reborn.close()


class TestPrune:
    def test_only_old_terminal_rows_are_pruned(self, store):
        begin(store, "tg-old-done")
        drive(
            store,
            ["processing", "reply_generated", "send_attempted", "delivered"],
            "tg-old-done",
        )
        begin(store, "tg-old-open")
        begin(store, "tg-new-done")
        drive(store, ["processing", "ignored"], "tg-new-done")
        store._db.execute(
            "UPDATE channel_delivery_ledger SET updated_at = updated_at - ? "
            "WHERE correlation_id IN ('tg-old-done', 'tg-old-open')",
            (90 * 86400,),
        )
        store._db.commit()

        assert store.prune_deliveries(30) == 1

        remaining = {r["correlation_id"] for r in store.list_deliveries()}
        assert remaining == {"tg-old-open", "tg-new-done"}  # open rows are kept


# ---------------------------------------------------------------------------
# Stored assistant replies (used to resend a generated-but-unsent reply)
# ---------------------------------------------------------------------------


class TestAssistantReplyLookup:
    def seed(self, store: SessionStore) -> None:
        store.get_or_create(
            SESSION_KEY, "telegram", requester_id=REQUESTER, owner_id=REQUESTER
        )
        for role, text, cid_ in (
            ("user", "question", "tg-1"),
            ("assistant", "first answer", "tg-1"),
            ("user", "question 2", "tg-2"),
            ("assistant", "second answer", "tg-2"),
        ):
            store.append_message(
                SESSION_KEY,
                "telegram",
                role,
                text,
                correlation_id=cid_,
                requester_id=REQUESTER,
                owner_id=REQUESTER,
            )

    def lookup(self, store, cid_, **kw):
        kw.setdefault("requester_id", REQUESTER)
        kw.setdefault("owner_id", REQUESTER)
        return store.get_assistant_reply(SESSION_KEY, "telegram", cid_, **kw)

    def test_returns_the_assistant_text_for_that_correlation_id(self, store):
        self.seed(store)
        assert self.lookup(store, "tg-1") == "first answer"
        assert self.lookup(store, "tg-2") == "second answer"

    def test_missing_or_user_only_ids_return_none(self, store):
        self.seed(store)
        assert self.lookup(store, "tg-404") is None
        assert self.lookup(store, "") is None

    def test_another_owner_cannot_read_the_reply(self, store):
        self.seed(store)
        assert (
            self.lookup(
                store,
                "tg-1",
                requester_id="telegram:user:999",
                owner_id="telegram:user:999",
            )
            is None
        )

    def test_shared_principals_are_refused(self, store):
        self.seed(store)
        assert self.lookup(store, "tg-1", requester_id="rest:key:abc") is None

    def test_lookup_never_creates_or_migrates_a_session(self, store):
        before = store._db.execute("SELECT COUNT(*) FROM channel_sessions").fetchone()[
            0
        ]
        assert self.lookup(store, "tg-1") is None
        after = store._db.execute("SELECT COUNT(*) FROM channel_sessions").fetchone()[0]
        assert before == after == 0
