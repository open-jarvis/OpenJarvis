"""ChannelBridge — unified orchestrator for multi-channel messaging."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import contextvars
import threading
import time
import unicodedata
import uuid
import sqlite3
import concurrent.futures
from typing import Any, Dict, List, Optional

from openjarvis.channels._stubs import BaseChannel, ChannelStatus
from openjarvis.channels.telegram import (
    SendOutcome,
    is_telegram_recipient_allowed,
    is_telegram_sender_allowed,
)
from openjarvis.core.events import EventBus, EventType
from openjarvis.core.types import Message, Role
from openjarvis.server.session_store import SessionStore
from openjarvis.tools._stubs import _BoundedToolRunner

logger = logging.getLogger(__name__)

_DEFAULT_MAX_LENGTH = 4000
_SMS_MAX_LENGTH = 1600
_EMPTY_RESPONSE_FALLBACK = "לא הצלחתי להפיק תשובה כרגע. אפשר לנסות שוב?"
_OLLAMA_REQUEST_TIMEOUT_SECONDS = 120.0
_INITIAL_TELEGRAM_RESPONSE_SECONDS = 120.0
_MAX_LONG_REQUEST_SECONDS = 300.0
_LONG_REQUEST_WORKERS = 4
_LONG_REQUEST_MAX_ACTIVE = 12
_CHANNEL_CLOSE_MAX_WAIT_SECONDS = 1.0
_LONG_REQUEST_OVERLOAD_HE = "כרגע יש עומס על הבקשות. נסה שוב בעוד רגע."
_LONG_REQUEST_OVERLOAD_EN = "The request queue is full. Please try again shortly."
_LONG_REQUEST_PROGRESS_DEDUP_PREFIX = "long-progress:"
_LONG_REQUEST_RESULT_DEDUP_PREFIX = "long-result:"
_LONG_REQUEST_PROGRESS_HE = "עדיין עובד על הבקשה. אשלח תשובה כשהיא תהיה מוכנה."
_LONG_REQUEST_PROGRESS_EN = "Still working on your request. I’ll send the result when it is ready."
_LONG_REQUEST_TIMEOUT_HE = "לא הספקתי לסיים את הבקשה תוך 300 שניות. נסה שוב בקשה קצרה יותר."
_LONG_REQUEST_TIMEOUT_EN = "I couldn't finish the request within 300 seconds. Please try again with a shorter request."
_LONG_REQUEST_CANCELLED_HE = "הבקשה המתמשכת בוטלה."
_LONG_REQUEST_CANCELLED_EN = "The in-progress request was cancelled."
# First-person / passive "a device was changed" claims (Hebrew and English).
_DEVICE_ACTION_CLAIM_RE = re.compile(
    r"(?<![א-ת])(?:כיביתי|הדלקתי|הפעלתי|נעלתי|פתחתי|סגרתי|קבעתי|שיניתי|"
    r"הורדתי|העליתי|נטרלתי|הודלק(?:ה)?|כובה|נכבה|נכבתה|הופעל(?:ה)?|נפתח(?:ה)?|"
    r"נסגר(?:ה)?|ננעל(?:ה)?|הוגדר(?:ה)?|שונה|נוטרל(?:ה)?)(?![א-ת])"
    r"|\bI(?:'ve| have)?\s+(?:just\s+)?(?:turned|switched|set|locked|unlocked|"
    r"opened|closed|changed|raised|lowered|armed|disarmed)\b"
    r"|\b(?:has|have|had)\s+been\s+(?:turned|switched|set|locked|unlocked|opened|"
    r"closed|changed|raised|lowered|armed|disarmed)\b"
    r"|\b(?:is|are)\s+now\s+(?:on|off|locked|unlocked|open|closed)\b"
    r"|^\W*(?:done|all set|בוצע|סיימתי)\W*$",
    re.IGNORECASE,
)
# An imperative request to lock/open/close/arm something sensitive. The
# deterministic router does not execute these, so the model answers them, and a
# "done" claim without a verified write there is false (and unsafe for a lock).
_SENSITIVE_DEVICE_REQUEST_RE = re.compile(
    r"^\W*(?:please\s+)?(?:(?:can|could|would)\s+you\s+)?"
    r"(?:lock|unlock|open|close|shut|arm|disarm)\b.*?"
    r"\b(?:door|gate|garage|window|shutter|blind|lock|alarm|cover)s?\b"
    r"|^\W*(?:בבקשה\s+)?(?:(?:תוכל|אתה\s+יכול|אפשר)\s+)?"
    r"(?:נעל|תנעל|לנעול|פתח|תפתח|לפתוח|סגור|תסגור|לסגור|נטרל|תנטרל|לנטרל|"
    r"הפעל|תפעיל|להפעיל|חמש|תחמש)\S*\s+.*?"
    r"(?:דלת|שער|מוסך|חלון|תריס|מנעול|אזעקה)",
    re.IGNORECASE,
)
# Home-command kinds whose "I did it" reply is false unless a write verified.
_DEVICE_CLAIM_GUARDED_KINDS = frozenset(
    {"on", "off", "off_all", "set_temperature", "negated", "ambiguous", "deferred"}
)


def _failure_reply(exc: BaseException, user_text: str = "") -> str:
    """A specific, language-matched reply for a failed model/tool call."""
    from openjarvis.agents._utility_commands import is_timeout_error

    hebrew = bool(re.search(r"[א-ת]", str(user_text or "")))
    name = type(exc).__name__.lower()
    if is_timeout_error(exc):
        seconds = f"{_OLLAMA_REQUEST_TIMEOUT_SECONDS:.0f}"
        return (
            f"לא הספקתי לסיים בתוך {seconds} שניות. נסה שוב, או נסח את הבקשה בקצרה."
            if hebrew
            else f"I couldn't finish within {seconds} seconds. Please try again "
            "or ask more briefly."
        )
    if "connect" in name or "connection" in name:
        return (
            "מנוע המודל אינו זמין כרגע. נסה שוב בעוד רגע."
            if hebrew
            else "The language model is unavailable right now. Please retry shortly."
        )
    return _EMPTY_RESPONSE_FALLBACK


def _telegram_session_key(sender_id: str, chat_id: str) -> str:
    if chat_id:
        return f"telegram:user:{sender_id}:chat:{chat_id}"
    return sender_id


def _normalize_telegram_chat_key(recipient: str) -> str:
    """Normalize Telegram native/composite sender keys to a chat ID."""
    recipient = str(recipient or "").strip()
    if not recipient:
        return ""
    if ":chat:" in recipient:
        recipient = recipient.rsplit(":chat:", 1)[1].strip()
        return recipient
    if ":sender:" in recipient:
        recipient = recipient.rsplit(":sender:", 1)[1].strip()
    if recipient.startswith("telegram:user:"):
        recipient = recipient.removeprefix("telegram:user:")
    if recipient.startswith("telegram:chat:"):
        recipient = recipient.removeprefix("telegram:chat:")
    if recipient.startswith("telegram:"):
        recipient = recipient.removeprefix("telegram:")
    return recipient.strip()


def _normalize_channel_response(response: Any) -> str:
    if isinstance(response, dict):
        response = response.get("content", "")
    text = str(response or "").strip()
    return text if text else _EMPTY_RESPONSE_FALLBACK


_KNOWN_HA_STATES = frozenset(
    {
        "on",
        "off",
        "open",
        "closed",
        "locked",
        "unlocked",
        "disarmed",
        "armed_home",
        "armed_away",
        "armed_night",
        "idle",
        "home",
        "not_home",
        # Same set as smart_home.policy: climate, media, lock and alarm entities
        # report these (including the transitional ones).
        "armed_vacation",
        "opening",
        "closing",
        "locking",
        "unlocking",
        "jammed",
        "arming",
        "disarming",
        "pending",
        "triggered",
        "playing",
        "paused",
        "standby",
        "buffering",
        "heat",
        "cool",
        "heat_cool",
        "auto",
        "dry",
        "fan_only",
    }
)


def _ha_payload_entity_id(payload: Any) -> str:
    """Extract exactly one exact entity_id from an HA read/write payload."""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (json.JSONDecodeError, TypeError):
            return ""
    if not isinstance(payload, dict):
        return ""
    candidates: list[str] = []

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            for key in ("entity_id", "verified_entity_id"):
                item = value.get(key)
                if item is not None:
                    normalized = str(item).strip().lower()
                    if normalized:
                        candidates.append(normalized)
            for nested_key in (
                "data",
                "result",
                "entity",
                "state",
                "attributes",
            ):
                if nested_key in value:
                    visit(value.get(nested_key))
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(payload)
    if not candidates:
        return ""
    unique = {candidate for candidate in candidates}
    if len(unique) != 1:
        return ""
    return next(iter(unique))


def _ha_payload_state(payload: Any) -> str:
    """Extract exactly one known, exact HA state from a result payload."""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (json.JSONDecodeError, TypeError):
            return ""
    if not isinstance(payload, dict):
        return ""
    candidates: list[str] = []

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            for key in ("state", "verified_state"):
                item = value.get(key)
                if item is not None:
                    raw = str(item)
                    normalized = raw.strip()
                    if (
                        normalized
                        and normalized == raw
                        and normalized == normalized.lower()
                        and normalized in _KNOWN_HA_STATES
                    ):
                        candidates.append(normalized)
            for nested_key in (
                "data",
                "result",
                "entity",
                "attributes",
            ):
                if nested_key in value:
                    visit(value.get(nested_key))
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(payload)
    if not candidates:
        return ""
    unique = {candidate for candidate in candidates}
    if len(unique) != 1:
        return ""
    return next(iter(unique))


_HELP_TEXT = """\
Jarvis — פקודות בית חכם:
/start — הפעלה והסבר קצר
/help — רשימת פקודות
/status — סיכום מצב הבית החכם
/lights — מצב נורות ותאורה
/climate — מצב מזגנים וטמפרטורות
/security — מצב אזעקה, דלתות וחיישנים
/pending — פעולות רגישות ממתינות לאישור
/unsubscribe — ביטול התראות לערוץ זה
/approve <id> — אישור פעולה רגישת
/deny <id> — דחיית פעולה רגישת
/more — המשך תשובה ארוכה
/home — סיכום מצב הבית
/history — היסטוריית השיחה
/export — ייצוא היסטוריה
/settings — הגדרות חינוכיות
/notify <channel> — הגדרת ערוץ להתראות
/sessions — העדפות התראות לשיחה
/agents — סוכנים פעילים
/agent <id> <status|pause|resume|message> — ניהול סוכן

אפשר גם לכתוב בעברית חופשית, למשל:
"מה מצב האור בסלון?"
"הדלק את פס האור במטבח"
"מה הטמפרטורה בממד?"

פעולות רגישות יופיעו עם מסלול אישור בטרם ביצוע.
/more — המשך תשובה ארוכה\
"""

# Events the bridge subscribes to for notifications
_NOTIFICATION_EVENTS = [
    EventType.AGENT_TICK_END,
    EventType.AGENT_TICK_ERROR,
    EventType.AGENT_BUDGET_EXCEEDED,
    EventType.SCHEDULER_TASK_END,
]

# -- Telegram delivery recovery ----------------------------------------------
# A ledger row still non-terminal this long after its last update, and written
# by a process lifetime that is no longer running, was orphaned by a crash or
# restart (see SessionStore.claim_orphaned_deliveries).
_RECOVERY_STALE_AFTER_SECONDS = 60.0
# Notification-queue dedup keys for restart notices: recovery:telegram:<update>.
_RECOVERY_DEDUP_PREFIX = "recovery:telegram:"
_RECOVERY_NOTICE = (
    "הבוט הופעל מחדש לפני שהספקתי לענות להודעה האחרונה שלך. "
    "אפשר לשלוח אותה שוב?\n"
    "I restarted before I could answer your last message - please send it again."
)
# Startup recovery is bounded in rows, in re-sends and in wall-clock time.
_RECOVERY_MAX_ROWS = 50
_RECOVERY_MAX_RESENDS = 5
_RECOVERY_SEND_BUDGET_SECONDS = 20.0


class _SendLedgerContext:
    """Per-call bookkeeping tying one ``send_to`` to its delivery-ledger row."""

    __slots__ = ("cid", "dispatched", "finalized")

    def __init__(self, cid: str = "") -> None:
        self.cid = cid  # "" means this send is not ledgered
        self.dispatched = False  # reached the channel adapter
        self.finalized = False  # final state already written


def _recovery_correlation_id(dedup_key: str) -> str:
    """Log-correlation id of a queued restart notice ("" for any other key)."""
    dedup_key = str(dedup_key or "")
    if not dedup_key.startswith(_RECOVERY_DEDUP_PREFIX):
        return ""
    return "tg-recovery-" + dedup_key[len(_RECOVERY_DEDUP_PREFIX) :]


def _long_request_correlation_id(dedup_key: str) -> str:
    """Extract the original correlation id for a queued long-request result."""
    dedup_key = str(dedup_key or "")
    for prefix in (
        _LONG_REQUEST_PROGRESS_DEDUP_PREFIX,
        _LONG_REQUEST_RESULT_DEDUP_PREFIX,
    ):
        if dedup_key.startswith(prefix):
            return dedup_key[len(prefix) :]
    return ""


def _is_send_outcome(value: Any) -> bool:
    """Structural check for a typed adapter outcome.

    Deliberately not ``isinstance``: the channel modules can be re-imported in
    place (the tool resolver reloads ``openjarvis.channels.*`` when the registry
    is empty), which re-creates the class objects and would make an identity
    check silently discard a perfectly good outcome.
    """
    return (
        isinstance(getattr(value, "state", None), str)
        and isinstance(getattr(value, "accepted", None), bool)
        and hasattr(value, "message_ids")
    )

class ChannelBridge:
    """Orchestrates incoming messages across multiple channel adapters.

    Provides backward-compatible ``send()``/``status()``/``list_channels()``
    so it can replace the old single-channel bridge in ``app.state``.
    """

    def __init__(
        self,
        channels: Dict[str, BaseChannel],
        session_store: SessionStore,
        bus: EventBus,
        system: Any = None,
        agent_manager: Any = None,
        deep_research_agent: Any = None,
        allowed_senders: Optional[Dict[str, str]] = None,
        require_authorized_senders: Optional[Dict[str, bool]] = None,
        approval_store: Any = None,
        approval_executor: Any = None,
        allowed_chat_ids: Optional[Dict[str, str]] = None,
        allowed_user_ids: Optional[Dict[str, str]] = None,
    ) -> None:
        self._channels = channels
        self._session_store = session_store
        self._bus = bus
        self._system = system
        self._agent_manager = agent_manager
        self._deep_research_agent = deep_research_agent
        self._allowed_senders = dict(allowed_senders or {})
        self._require_authorized_senders = dict(require_authorized_senders or {})
        self._allowed_chat_ids = dict(allowed_chat_ids or {})
        self._allowed_user_ids = dict(allowed_user_ids or {})
        self._approval_store = approval_store
        self._approval_executor = approval_executor
        self._handlers: List[Any] = []
        self._notification_timestamps: Dict[str, float] = {}
        self._notification_lock = threading.Lock()
        self._notifications_subscribed = False
        self._notification_recipients: Dict[str, str] = {}
        self._notification_requesters: Dict[str, str] = {}
        self._authorized_telegram_recipients: Dict[str, set[str]] = {}
        self._authorized_channel_recipients: Dict[
            tuple[str, str],
            set[str],
        ] = {}
        self._notification_retry_timer: Optional[threading.Timer] = None
        # One-shot follow-up of startup recovery for rows too fresh to judge.
        self._recovery_timer: Optional[threading.Timer] = None
        # Exact T2 action IDs presented in the latest approval notice/pending
        # listing.  A later "yes all" may only settle this context, never every
        # newly queued T2 action in the store.
        self._approval_context_ids: Dict[tuple[str, str], set[str]] = {}
        self._approval_batch_ids: Dict[tuple[str, str], str] = {}
        # Per-thread verdict of the latest send_to() call (see send_to).
        self._send_verdict = threading.local()
        # Queue drains are serialized; a caller that arrives mid-drain only
        # asks for one more pass, so a row is never sent by two threads at once.
        self._drain_lock = threading.Lock()
        self._drain_again = False
        self._startup_thread: Optional[threading.Thread] = None
        self._disconnected_for_restart = False
        self._closing = False
        self._chat_history_cache: Dict[
            tuple[str, str, str],
            list[Dict[str, str]],
        ] = {}
        self._cache_max_entries = 512
        self._notification_timestamp_ttl_seconds = 3600
        self._channel_request_executor = _BoundedToolRunner(
            max_workers=_LONG_REQUEST_WORKERS,
            max_pending=_LONG_REQUEST_MAX_ACTIVE - _LONG_REQUEST_WORKERS,
            thread_name_prefix="openjarvis-channel-request",
        )
        self._channel_request_futures: Dict[
            str,
            concurrent.futures.Future[Any],
        ] = {}
        self._channel_request_states: Dict[str, Dict[str, Any]] = {}
        self._channel_request_lock = threading.Lock()
        self._early_claimed_update_ids: set[str] = set()
        self._early_claim_lock = threading.Lock()
        self._subscribe_notifications()

        for channel in self._channels.values():
            try:
                channel.on_message(self._on_channel_message)
            except Exception:
                logger.debug(
                    "Channel adapter does not support incoming message wiring",
                    exc_info=True,
                )
            try:
                early_receipt = getattr(channel, "on_update_received", None)
                if callable(early_receipt):
                    early_receipt(self._on_telegram_update_received)
            except Exception:
                logger.debug(
                    "Channel adapter does not support early receipt wiring",
                    exc_info=True,
                )

    # --------------------------------------------------------------
    # Backward-compatible BaseChannel interface
    # --------------------------------------------------------------

    def connect(self) -> None:
        self._subscribe_notifications()
        for ch in self._channels.values():
            ch.connect()
        # Reconcile updates a previous process left unanswered and drain queued
        # notifications.  Both can wait on the network, so they run off the
        # startup path: connect() itself must never be held up by them.
        self._start_startup_maintenance()

    def _start_startup_maintenance(self) -> None:
        thread = threading.Thread(
            target=self._startup_maintenance,
            name="channel-startup-maintenance",
            daemon=True,
        )
        self._startup_thread = thread
        thread.start()

    def _startup_maintenance(self) -> None:
        try:
            if self._closing:
                return
            self._recover_at_startup()
            if self._closing:
                return
            self._drain_notification_queue()
        except Exception:
            logger.exception("Channel startup maintenance failed")

    def wait_for_startup_maintenance(self, timeout: float = 30.0) -> bool:
        """Block until startup recovery/drain finished (tests, orderly shutdown)."""
        thread = self._startup_thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def disconnect(self) -> None:
        self._disconnected_for_restart = True
        timer = self._notification_retry_timer
        self._notification_retry_timer = None
        if timer is not None:
            timer.cancel()
        recovery_timer = self._recovery_timer
        self._recovery_timer = None
        if recovery_timer is not None:
            recovery_timer.cancel()
        try:
            for ch in self._channels.values():
                try:
                    ch.disconnect()
                except Exception:
                    logger.exception("Channel adapter disconnect failed")
        finally:
            self._unsubscribe_notifications()

    def restart(self) -> None:
        """Reopen channel worker and session resources after an app lifespan."""
        if not self._closing:
            try:
                self._channel_request_executor.restart()
            except Exception:
                pass
            if self._disconnected_for_restart:
                for channel in self._channels.values():
                    try:
                        channel.connect()
                    except Exception:
                        logger.debug(
                            "Channel bridge restart reconnect failed",
                            exc_info=True,
                        )
                self._disconnected_for_restart = False
            self._subscribe_notifications()
            self._start_startup_maintenance()
            return
        db_path = str(
            getattr(self._session_store, "db_path", "") or ""
        ).strip()
        old_close = getattr(self._session_store, "close", None)
        if callable(old_close):
            try:
                old_close()
            except Exception:
                pass
        if db_path:
            self._session_store = SessionStore(db_path=db_path)
        else:
            self._session_store = SessionStore(db_path=":memory:")
        self._channel_request_executor = _BoundedToolRunner(
            max_workers=_LONG_REQUEST_WORKERS,
            max_pending=_LONG_REQUEST_MAX_ACTIVE - _LONG_REQUEST_WORKERS,
            thread_name_prefix="openjarvis-channel-request",
        )
        with self._channel_request_lock:
            self._channel_request_states.clear()
            self._channel_request_futures.clear()
        with self._early_claim_lock:
            self._early_claimed_update_ids.clear()
        self._closing = False
        for channel in self._channels.values():
            try:
                channel.connect()
            except Exception:
                logger.debug(
                    "Channel bridge restart reconnect failed",
                    exc_info=True,
                )
        self._disconnected_for_restart = False
        self._subscribe_notifications()
        self._start_startup_maintenance()

    def close(self) -> None:
        self._closing = True
        with self._channel_request_lock:
            futures = list(self._channel_request_futures.items())
            states = list(self._channel_request_states.items())
            self._channel_request_futures.clear()
            self._channel_request_states.clear()
        close_deadline = time.monotonic() + _CHANNEL_CLOSE_MAX_WAIT_SECONDS
        for correlation_id, future in futures:
            state = next(
                (item for key, item in states if key == correlation_id),
                {},
            )
            cancel_event = state.get("cancel_event")
            if hasattr(cancel_event, "set"):
                cancel_event.set()
            future.cancel()
            timer = state.get("timer")
            if isinstance(timer, threading.Timer):
                timer.cancel()
            if not future.done():
                try:
                    remaining = max(
                        0.0,
                        close_deadline - time.monotonic(),
                    )
                    if remaining > 0:
                        future.result(timeout=remaining)
                except concurrent.futures.TimeoutError:
                    pass
                except BaseException:
                    pass
            self._ledger_call(
                "advance_delivery",
                "telegram",
                correlation_id,
                "interrupted",
                expected_from="processing",
                reason="process_closed",
                recovery_action="notice_pending",
            )
        try:
            self._channel_request_executor.shutdown()
            self._channel_request_executor.wait_for_running(
                _CHANNEL_CLOSE_MAX_WAIT_SECONDS
            )
        except Exception:
            pass
        self.disconnect()
        startup_thread = self._startup_thread
        if (
            startup_thread is not None
            and startup_thread is not threading.current_thread()
        ):
            startup_thread.join(timeout=1.0)
        drain_acquired = False
        try:
            drain_acquired = self._drain_lock.acquire(timeout=2.0)
        except Exception:
            drain_acquired = False
        if drain_acquired:
            try:
                self.close_session_store()
            finally:
                self._drain_lock.release()

    def close_session_store(self) -> None:
        close_store = getattr(self._session_store, "close", None)
        if callable(close_store):
            close_store()

    def list_channels(self) -> List[str]:
        result: List[str] = []
        for ch in self._channels.values():
            result.extend(ch.list_channels())
        return result

    def status(self) -> ChannelStatus:
        statuses = [ch.status() for ch in self._channels.values()]
        if not statuses:
            return ChannelStatus.DISCONNECTED
        if any(s == ChannelStatus.CONNECTED for s in statuses):
            return ChannelStatus.CONNECTED
        if all(s == ChannelStatus.ERROR for s in statuses):
            return ChannelStatus.ERROR
        return ChannelStatus.DISCONNECTED

    def send(
        self,
        channel: str,
        content: str,
        *,
        conversation_id: str = "",
        metadata: Dict[str, Any] | None = None,
    ) -> bool:
        for ch in self._channels.values():
            if channel in ch.list_channels():
                return ch.send(
                    channel,
                    content,
                    conversation_id=conversation_id,
                    metadata=metadata,
                )
        native_channel_type = ""
        if isinstance(metadata, dict):
            native_channel_type = (
                str(metadata.get("channel_type") or metadata.get("chat_type") or "")
                .strip()
                .lower()
            )
        if native_channel_type:
            ch = self._channels.get(native_channel_type)
            if ch is not None:
                return ch.send(
                    channel,
                    content,
                    conversation_id=conversation_id,
                    metadata=metadata,
                )
        telegram = self._channels.get("telegram")
        if telegram is not None:
            allowed_chats = {
                str(value).strip()
                for value in str(
                    self._allowed_chat_ids.get("telegram", "") or ""
                ).split(",")
                if str(value).strip()
            }
            if channel in allowed_chats:
                return telegram.send(
                    channel,
                    content,
                    conversation_id=conversation_id,
                    metadata=metadata,
                )
        logger.warning("No adapter found for channel %s", channel)
        return False

    def send_to(
        self,
        channel_type: str,
        recipient: str,
        content: str,
        *,
        conversation_id: str = "",
        requester_id: str = "",
        chat_id: str = "",
        correlation_id: str = "",
        owner_id: str = "",
        process_id: str = "",
        notification_dedup_key: str = "",
    ) -> bool:
        """Send text to a native recipient on a named channel adapter.

        Returns ``True`` only when the adapter reports the message accepted.
        For a Telegram reply that belongs to a ledgered inbound update (same
        ``correlation_id``, chat and requester) the outcome is also written to
        the delivery ledger: ``send_attempted`` immediately before the Bot API
        call, then ``delivered`` (the API acknowledged every chunk),
        ``delivery_failed`` (definitely not accepted) or ``delivery_unknown``
        (ambiguous -- never resent automatically).  Ledger trouble never
        changes the return value and never raises into the reply path.
        """
        ledger = _SendLedgerContext(
            self._ledger_cid_for_send(
                channel_type,
                recipient,
                chat_id,
                requester_id,
                owner_id,
                correlation_id,
            )
        )
        # Verdict of THIS call for same-thread callers that need more than a
        # bool (the notification queue must not retry an ambiguous send).
        self._send_verdict.state = ""
        try:
            sent = self._send_to_checked(
                channel_type,
                recipient,
                content,
                conversation_id=conversation_id,
                requester_id=requester_id,
                chat_id=chat_id,
                correlation_id=correlation_id,
                owner_id=owner_id,
                process_id=process_id,
                _ledger=ledger,
                notification_dedup_key=notification_dedup_key,
            )
        except Exception as exc:
            self._ledger_send_aborted(ledger, exc)
            raise
        self._ledger_send_returned(ledger, sent)
        return sent

    def _send_to_checked(
        self,
        channel_type: str,
        recipient: str,
        content: str,
        *,
        conversation_id: str = "",
        requester_id: str = "",
        chat_id: str = "",
        correlation_id: str = "",
        owner_id: str = "",
        process_id: str = "",
        _ledger: Optional["_SendLedgerContext"] = None,
        notification_dedup_key: str = "",
    ) -> bool:
        """Authorise (owner/requester/recipient checks) and hand off the send."""
        ch = self._channels.get(channel_type)
        if ch is None:
            logger.warning("No adapter for channel type %s", channel_type)
            return False
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip()
        chat_id = str(chat_id or "").strip()
        correlation_id = str(correlation_id or "").strip()
        process_id = str(process_id or "").strip()
        recipient = str(recipient or "").strip()
        if not requester_id and owner_id:
            requester_id = owner_id
        if not owner_id and requester_id:
            owner_id = requester_id
        if not chat_id:
            chat_id = recipient
        try:
            from openjarvis.tools.request_context import (
                is_shared_personal_principal,
            )

            requester_shared = bool(requester_id) and is_shared_personal_principal(
                requester_id
            )
            owner_shared = bool(owner_id) and is_shared_personal_principal(owner_id)
        except Exception:
            requester_shared = (
                requester_id.startswith("rest:key:")
                or requester_id.lower().startswith(
                    ("synthetic:", "process:", "daemon:", "worker:")
                )
                or requester_id.lower() in {"synthetic", "process", "daemon", "worker"}
            )
            owner_shared = (
                owner_id.startswith("rest:key:")
                or owner_id.lower().startswith(
                    ("synthetic:", "process:", "daemon:", "worker:")
                )
                or owner_id.lower() in {"synthetic", "process", "daemon", "worker"}
            )
        if requester_shared or owner_shared:
            logger.warning("Refusing channel send for shared or synthetic principal")
            return False
        if requester_id and owner_id and owner_id != requester_id:
            logger.warning("Refusing channel send for mismatched owner/requester")
            return False
        if not correlation_id:
            correlation_id = ""
        if channel_type == "telegram":
            recipient = _normalize_telegram_chat_key(recipient)
            chat_id = _normalize_telegram_chat_key(chat_id)
        if not recipient:
            logger.warning("Refusing channel send without recipient")
            return False
        if not chat_id:
            chat_id = recipient
        if recipient != chat_id:
            logger.warning("Refusing channel send because recipient and chat disagree")
            return False
        if channel_type not in {"telegram", "slack"}:
            requester_id = str(requester_id or "").strip()
            owner_id = str(owner_id or "").strip()
            from openjarvis.tools.request_context import is_shared_personal_principal

            if requester_id and is_shared_personal_principal(requester_id):
                logger.warning(
                    "Refusing generic channel send for shared or synthetic principal"
                )
                return False
            if owner_id and is_shared_personal_principal(owner_id):
                logger.warning(
                    "Refusing generic channel send for shared or synthetic owner"
                )
                return False
            allowlist_authorized = False
            if channel_type == "imessage":
                allowed_chats = {
                    str(value).strip()
                    for value in str(self._allowed_chat_ids.get("imessage", "")).split(
                        ","
                    )
                    if str(value).strip()
                }
                allowed_senders = {
                    str(value).strip()
                    for value in str(self._allowed_senders.get("imessage", "")).split(
                        ","
                    )
                    if str(value).strip()
                }
                allowed_users = {
                    str(value).strip()
                    for value in str(self._allowed_user_ids.get("imessage", "")).split(
                        ","
                    )
                    if str(value).strip()
                }
                if allowed_chats and chat_id not in allowed_chats:
                    return False
                if allowed_chats and recipient != chat_id:
                    return False
                if allowed_chats and recipient != chat_id:
                    return False
                native_sender = (
                    requester_id.removeprefix("imessage:user:")
                    if requester_id.startswith("imessage:user:")
                    else ""
                )
                combined_senders = allowed_senders | allowed_users
                if combined_senders and (
                    not native_sender or native_sender not in combined_senders
                ):
                    return False
                if allowed_chats or combined_senders:
                    allowlist_authorized = True
            authorized = self._authorized_channel_recipients.get(
                (channel_type, str(recipient or "").strip()),
                set(),
            )
            explicit_authorized = bool(
                requester_id
                and requester_id in authorized
                and (not owner_id or owner_id == requester_id)
            )
            persisted = False
            try:
                if requester_id or owner_id:
                    targets = self._session_store.get_notification_targets(
                        requester_id=requester_id,
                        owner_id=owner_id,
                    )
                elif process_id:
                    # Process-only events are not sufficient to authorize personal
                    # notification delivery. They must carry a trusted requester or
                    # owner identity.
                    targets = []
                else:
                    targets = self._session_store.get_notification_targets()
            except Exception:
                targets = []
            for target in targets:
                if str(target.get("channel_type") or "").strip() != channel_type:
                    continue
                target_recipient = str(
                    target.get("notification_recipient")
                    or target.get("sender_id")
                    or ""
                ).strip()
                if target_recipient != str(recipient or "").strip():
                    continue
                target_requester = str(target.get("requester_id") or "").strip()
                target_owner = str(target.get("owner_id") or "").strip()
                if owner_id and (not target_owner or target_owner != owner_id):
                    continue
                if requester_id and (
                    not target_requester or target_requester != requester_id
                ):
                    continue
                if chat_id:
                    sender_key = str(target.get("sender_id") or "").strip()
                    target_chat = (
                        sender_key.rsplit(":chat:", 1)[1]
                        if ":chat:" in sender_key
                        else ""
                    )
                    if target_chat and target_chat != chat_id:
                        continue
                    if not target_chat and target_recipient != chat_id:
                        continue
                persisted = True
                break
            if not (allowlist_authorized or explicit_authorized or persisted):
                logger.warning(
                    "Refusing generic channel send outside "
                    "explicit allowlist/session context"
                )
                return False
        if channel_type == "telegram":
            recipient = str(recipient or "").strip()
            from openjarvis.tools.request_context import is_shared_personal_principal

            if requester_id and is_shared_personal_principal(requester_id):
                logger.warning(
                    "Refusing Telegram send for shared or synthetic principal"
                )
                return False
            if owner_id and is_shared_personal_principal(owner_id):
                logger.warning("Refusing Telegram send for shared or synthetic owner")
                return False
            if not self.is_telegram_recipient_allowed(
                recipient,
                requester_id=requester_id,
                chat_id=chat_id or recipient,
                owner_id=owner_id,
            ):
                logger.warning(
                    "Refusing Telegram send to recipient outside "
                    "explicit chat/user/session configuration"
                )
                return False
        if channel_type == "slack":
            if not self.is_slack_recipient_allowed(
                recipient,
                requester_id=requester_id,
                chat_id=chat_id or recipient,
                owner_id=owner_id,
            ):
                logger.warning(
                    "Refusing Slack send to recipient outside "
                    "explicit channel/user/session configuration"
                )
                return False
        return self._dispatch_channel_send(
            ch,
            channel_type,
            recipient,
            content,
            conversation_id=conversation_id,
            metadata={
                "requester_id": requester_id,
                "chat_id": chat_id,
                "correlation_id": correlation_id,
                "owner_id": owner_id,
            },
            ledger=_ledger,
            notification_dedup_key=notification_dedup_key,
        )

    # --------------------------------------------------------------
    # Delivery ledger helpers (Telegram response reliability)
    # --------------------------------------------------------------

    def _ledger_call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """Best-effort ledger access: a ledger fault must never lose a reply."""
        fn = getattr(self._session_store, method, None)
        if not callable(fn):
            return None
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            logger.warning(
                "telegram_event stage=ledger_error op=%s error_class=%s",
                method,
                type(exc).__name__,
            )
            return None

    def _ledger_cid_for_send(
        self,
        channel_type: str,
        recipient: str,
        chat_id: str,
        requester_id: str,
        owner_id: str,
        correlation_id: str,
    ) -> str:
        """Correlation id to ledger this send under (``""`` = not ledgered).

        Only the reply of the inbound update itself qualifies: the row must
        exist, still be awaiting its send and match the chat and requester
        recorded when the update was accepted.  A caller that merely reuses a
        correlation id (a webhook payload, another tool) cannot move the row.
        """
        cid = str(correlation_id or "").strip()
        if channel_type != "telegram" or not cid:
            return ""
        row = self._ledger_call("get_delivery_routing", "telegram", correlation_id=cid)
        if not isinstance(row, dict):
            return ""
        if row.get("state") not in ("reply_generated", "send_attempted"):
            return ""
        target = _normalize_telegram_chat_key(recipient)
        chat = _normalize_telegram_chat_key(chat_id) or target
        requester = str(requester_id or "").strip() or str(owner_id or "").strip()
        owner = str(owner_id or "").strip() or requester
        if str(row.get("chat_id") or "") != target or chat != target:
            return ""
        if str(row.get("requester_id") or "") != requester:
            return ""
        if str(row.get("owner_id") or "") != owner:
            return ""
        return cid

    def _dispatch_channel_send(
        self,
        ch: BaseChannel,
        channel_type: str,
        recipient: str,
        content: str,
        *,
        conversation_id: str,
        metadata: Dict[str, Any],
        ledger: Optional[_SendLedgerContext],
        notification_dedup_key: str = "",
    ) -> bool:
        """Hand the text to the adapter; for Telegram, record the typed outcome."""
        if ledger is not None:
            ledger.dispatched = True
        detailed = (
            getattr(type(ch), "send_detailed", None)
            if channel_type == "telegram"
            else None
        )
        if not callable(detailed):
            return ch.send(
                recipient,
                content,
                conversation_id=conversation_id,
                metadata=metadata,
            )
        cid = ledger.cid if ledger is not None else ""

        def mark_attempt(total_chunks: int) -> None:
            # Fired by the adapter immediately before its first API request.
            if notification_dedup_key:
                self._ledger_call(
                    "mark_notification_send_attempt",
                    notification_dedup_key,
                )
            if cid:
                self._ledger_call(
                    "advance_delivery",
                    "telegram",
                    cid,
                    "send_attempted",
                    expected_from="reply_generated",
                    total_chunks=total_chunks,
                )

        outcome = ch.send_detailed(  # type: ignore[attr-defined]
            recipient,
            content,
            conversation_id=conversation_id,
            metadata=metadata,
            on_attempt=mark_attempt if (cid or notification_dedup_key) else None,
        )
        if not _is_send_outcome(outcome):
            return bool(outcome)
        self._send_verdict.state = str(outcome.state)
        if ledger is not None and cid:
            self._ledger_record_outcome(ledger, outcome)
        return bool(outcome.accepted)

    def _ledger_record_outcome(
        self,
        ledger: _SendLedgerContext,
        outcome: SendOutcome,
    ) -> None:
        """Write the adapter's verdict.  ``delivered`` needs API acknowledgement."""
        state = (
            outcome.state
            if outcome.state in ("delivered", "delivery_failed", "delivery_unknown")
            else "delivery_unknown"
        )
        if outcome.partial:
            reason = "partial_delivery"
        elif state == "delivery_unknown":
            reason = "ambiguous_after_request"
        elif state == "delivery_failed":
            reason = "not_accepted"
        else:
            reason = ""
        fields: Dict[str, Any] = {
            "attempts": outcome.attempts,
            "accepted_chunks": outcome.accepted_chunks,
            "total_chunks": outcome.total_chunks,
            "message_ids": list(outcome.message_ids),
            "error_class": outcome.error_class,
            "http_status": outcome.http_status or None,
            "retry_after": outcome.retry_after,
            "reason": reason,
        }
        applied = self._ledger_call(
            "advance_delivery", "telegram", ledger.cid, state, **fields
        )
        if not applied:
            # The attempt hook may not have persisted (ledger fault): walk the
            # missing step so the verdict is still recorded.
            current = self._ledger_call(
                "get_delivery_routing", "telegram", correlation_id=ledger.cid
            )
            if isinstance(current, dict) and current.get("state") == "reply_generated":
                self._ledger_call(
                    "advance_delivery", "telegram", ledger.cid, "send_attempted"
                )
                self._ledger_call(
                    "advance_delivery", "telegram", ledger.cid, state, **fields
                )
        ledger.finalized = True

    def _ledger_send_returned(self, ledger: _SendLedgerContext, sent: Any) -> None:
        """Finalise a ledgered send whose adapter gave no typed outcome."""
        if not ledger.cid or ledger.finalized:
            return
        ledger.finalized = True
        if not ledger.dispatched:
            # Refused by the bridge's own authorisation checks: nothing reached
            # the adapter, so it is definitely not delivered.
            self._ledger_call(
                "advance_delivery",
                "telegram",
                ledger.cid,
                "delivery_failed",
                error_class="SendRefused",
                reason="refused_before_send",
            )
            return
        # An adapter that returns only a bool offers no API evidence: a True is
        # never promoted to ``delivered``.
        self._ledger_call(
            "advance_delivery",
            "telegram",
            ledger.cid,
            "send_attempted",
            expected_from="reply_generated",
        )
        self._ledger_call(
            "advance_delivery",
            "telegram",
            ledger.cid,
            "delivery_unknown" if sent else "delivery_failed",
            reason="adapter_without_outcome",
        )

    def _ledger_send_aborted(
        self,
        ledger: _SendLedgerContext,
        exc: BaseException,
    ) -> None:
        """Finalise a ledgered send that raised (class name only is stored)."""
        if not ledger.cid or ledger.finalized:
            return
        ledger.finalized = True
        if ledger.dispatched:
            # The request may or may not have gone out.
            self._ledger_call(
                "advance_delivery",
                "telegram",
                ledger.cid,
                "send_attempted",
                expected_from="reply_generated",
            )
            state = "delivery_unknown"
        else:
            state = "delivery_failed"
        self._ledger_call(
            "advance_delivery",
            "telegram",
            ledger.cid,
            state,
            error_class=type(exc).__name__,
            reason="send_exception",
        )

    def on_message(self, handler: Any) -> None:
        """Register an external ChannelMessage callback."""
        self._handlers.append(handler)

    def _on_telegram_update_received(self, msg: Any) -> bool:
        """Durably record an authorized Telegram update before session locking.

        This callback runs from the Telegram adapter immediately after allowlist
        and update-dedup checks, but before acquiring the per-session lock.
        It creates only the ``received`` ledger row; normal handling later moves
        it to ``processing`` and the reply states.
        """
        if getattr(msg, "channel", "") != "telegram":
            return False
        metadata = getattr(msg, "metadata", {}) or {}
        update_id = str(
            (metadata.get("update_id") if isinstance(metadata, dict) else "") or ""
        ).strip()
        correlation_id = str(
            (metadata.get("correlation_id") if isinstance(metadata, dict) else "")
            or msg.message_id
            or (update_id if update_id else uuid.uuid4().hex)
        ).strip()
        sender_id = str(getattr(msg, "sender", "") or "").strip()
        chat_id = str(getattr(msg, "conversation_id", "") or "").strip()
        if not update_id or not sender_id or not chat_id:
            return False
        claim_update = getattr(self._session_store, "claim_update", None)
        if callable(claim_update):
            try:
                if not claim_update("telegram", update_id):
                    return False
            except Exception:
                logger.exception("Failed to durably claim Telegram update at receipt")
                return False
        if str(getattr(msg, "content", "") or "").strip():
            with self._early_claim_lock:
                self._early_claimed_update_ids.add(update_id)
        requester_id = f"telegram:user:{sender_id}"
        session_key = f"telegram:user:{sender_id}:chat:{chat_id}"
        owner_id = requester_id
        self._ledger_call(
            "begin_delivery",
            "telegram",
            correlation_id,
            update_id=update_id,
            chat_id=chat_id,
            requester_id=requester_id,
            owner_id=owner_id,
            session_key=session_key,
            reply_to_message_id=str(getattr(msg, "message_id", "") or ""),
        )
        return True

    # --------------------------------------------------------------
    # Incoming message handling
    # --------------------------------------------------------------

    def _on_channel_message(self, msg: Any) -> Optional[str]:
        """Route an adapter ChannelMessage through the same chat bridge."""
        metadata = getattr(msg, "metadata", {}) or {}
        update_id = str(
            metadata.get("update_id", "") if isinstance(metadata, dict) else ""
        ).strip()
        owner_id = str(
            ((metadata or {}).get("owner_id") if isinstance(metadata, dict) else "")
            or ""
        ).strip()
        if msg.channel == "telegram":
            sender_id = str(msg.sender or "").strip()
            if not sender_id:
                logger.warning("Rejecting Telegram update without sender identity")
                return None
            authorization_id = sender_id
            requester_principal = f"telegram:user:{sender_id}"
            chat_id = str(msg.conversation_id or "").strip()
            if not chat_id:
                return None
            metadata = getattr(msg, "metadata", {}) or {}
            chat_type = str(metadata.get("chat_type", "")).strip()
            update_id = str(metadata.get("update_id", "")).strip()
            session_sender_id = _telegram_session_key(sender_id, chat_id)
        else:
            sender_id = str(msg.sender or msg.conversation_id or "").strip()
            authorization_id = sender_id
            requester_principal = f"{msg.channel}:user:{sender_id}" if sender_id else ""
            chat_id = str(msg.conversation_id or "").strip()
            chat_type = ""
            session_sender_id = (
                f"{msg.channel}:user:{sender_id}:chat:{chat_id}"
                if msg.channel in {"slack", "imessage"} and chat_id
                else sender_id
            )
        sender_allowed = self._sender_allowed(
            authorization_id,
            msg.channel,
            chat_id=chat_id,
            chat_type=chat_type,
        )
        correlation_id = str(
            (metadata.get("correlation_id") if isinstance(metadata, dict) else "")
            or msg.message_id
            or (update_id if msg.channel == "telegram" else "")
            or uuid.uuid4().hex
        ).strip()
        if not sender_allowed:
            return None
        if msg.channel == "telegram" and update_id:
            # Claim only authorized updates so a rejected sender leaves no trace.
            with self._early_claim_lock:
                early_claimed = update_id in self._early_claimed_update_ids
                if early_claimed:
                    self._early_claimed_update_ids.discard(update_id)
            if not early_claimed:
                claim_update = getattr(self._session_store, "claim_update", None)
                if callable(claim_update):
                    try:
                        if not claim_update("telegram", update_id):
                            return None
                    except Exception:
                        logger.exception("Failed to atomically claim Telegram update")
                        return None
        if not owner_id:
            owner_id = requester_principal or authorization_id or sender_id

        ledgered = msg.channel == "telegram"
        if ledgered:
            # Durable record that this authorised, claimed update was accepted.
            # ``begin_delivery`` is idempotent, so a duplicate can never add a
            # second row; unauthorised or duplicate updates never reach here.
            self._ledger_call(
                "begin_delivery",
                "telegram",
                correlation_id,
                update_id=update_id,
                chat_id=chat_id,
                requester_id=requester_principal,
                owner_id=owner_id,
                session_key=session_sender_id,
                reply_to_message_id=str(msg.message_id or ""),
            )
            self._ledger_call(
                "advance_delivery", "telegram", correlation_id, "processing"
            )
        try:
            response = self.handle_incoming(
                session_sender_id,
                msg.content,
                msg.channel,
                metadata={"chat_type": chat_type} if chat_type else None,
                max_length=_DEFAULT_MAX_LENGTH,
                authorization_id=authorization_id,
                chat_id=chat_id,
                requester_id=requester_principal,
                correlation_id=correlation_id,
                owner_id=owner_id,
            )
        except Exception as exc:
            if ledgered:
                self._ledger_call(
                    "advance_delivery",
                    "telegram",
                    correlation_id,
                    "delivery_failed",
                    error_class=type(exc).__name__,
                    reason="handler_error",
                )
            raise
        if not str(response or "").strip():
            if ledgered:
                with self._channel_request_lock:
                    long_request_active = correlation_id in self._channel_request_states
                if long_request_active:
                    # The 120-second progress window handed ownership to the
                    # durable background job; do not mark the update ignored.
                    return None
            if ledgered:
                self._ledger_call(
                    "advance_delivery",
                    "telegram",
                    correlation_id,
                    "ignored",
                    reason="empty_response",
                )
            return None
        if ledgered:
            self._ledger_call(
                "advance_delivery", "telegram", correlation_id, "reply_generated"
            )

        if msg.channel == "telegram":
            authorized_for_chat = self._authorized_telegram_recipients.setdefault(
                chat_id,
                set(),
            )
            authorized_for_chat.add(requester_principal)
        else:
            native_recipient = str(msg.conversation_id or sender_id or "").strip()
            if native_recipient:
                authorized = self._authorized_channel_recipients.setdefault(
                    (msg.channel, native_recipient),
                    set(),
                )
                authorized.add(requester_principal)
        delivered = self.send_to(
            msg.channel,
            msg.conversation_id or sender_id,
            _normalize_channel_response(response),
            conversation_id=msg.message_id,
            requester_id=requester_principal,
            chat_id=chat_id or msg.conversation_id or sender_id,
            correlation_id=correlation_id,
            owner_id=owner_id,
        )
        if delivered is False:
            logger.warning(
                "reply_not_delivered channel=%s cid=%s", msg.channel, correlation_id
            )
        for handler in self._handlers:
            try:
                handler(msg)
            except Exception:
                logger.exception("ChannelBridge external handler failed")
        return None

    def is_telegram_recipient_allowed(
        self,
        recipient: str,
        *,
        requester_id: str = "",
        chat_id: str = "",
        owner_id: str = "",
    ) -> bool:
        """Check whether a Telegram destination is explicitly authorized."""
        recipient = str(recipient or "").strip()
        if not recipient:
            return False
        if chat_id and recipient != chat_id:
            return False
        requester_id = str(requester_id or "").strip()
        chat_id = str(chat_id or "").strip()
        owner_id = str(owner_id or "").strip()
        from openjarvis.tools.request_context import is_shared_personal_principal

        if requester_id and is_shared_personal_principal(requester_id):
            return False
        if owner_id and is_shared_personal_principal(owner_id):
            return False

        if not requester_id:
            if recipient in self._authorized_telegram_recipients:
                return True

        if requester_id and requester_id in self._authorized_telegram_recipients.get(
            recipient,
            set(),
        ):
            if not owner_id or owner_id == requester_id:
                return True

        if requester_id and requester_id.startswith("rest:key:"):
            allowed_chats = {
                str(value).strip()
                for value in str(self._allowed_chat_ids.get("telegram", "")).split(",")
                if str(value).strip()
            }
            if recipient not in allowed_chats:
                return False

        if requester_id and chat_id:
            if recipient != chat_id:
                return False
            if requester_id in self._authorized_telegram_recipients.get(
                chat_id,
                set(),
            ):
                if not owner_id or owner_id == requester_id:
                    return True

        for (
            notification_sender,
            notification_recipient,
        ) in self._notification_recipients.items():
            if owner_id and owner_id != requester_id:
                continue
            if str(notification_recipient or "").strip() != recipient:
                continue
            notification_owner = ""
            if notification_sender.startswith("telegram:owner:"):
                notification_owner = notification_sender[
                    len("telegram:owner:") :
                ].split(":sender:", 1)[0]
            if owner_id and notification_owner and notification_owner != owner_id:
                continue
            target_requester = str(
                self._notification_requesters.get(notification_sender, "") or ""
            ).strip()
            if requester_id:
                if not target_requester or target_requester != requester_id:
                    continue
            if ":chat:" in notification_sender:
                target_chat = notification_sender.rsplit(":chat:", 1)[1]
                if chat_id and target_chat != chat_id:
                    continue
            return True
            sender_key = str(notification_sender or "")
            if ":chat:" in sender_key:
                if sender_key.rsplit(":chat:", 1)[1] == recipient:
                    if not requester_id:
                        return True

        try:
            targets = self._session_store.get_notification_targets()
        except Exception:
            logger.debug(
                "Unable to inspect Telegram notification sessions",
                exc_info=True,
            )
            targets = []
        for target in targets:
            if target.get("channel_type") != "telegram":
                continue
            if str(target.get("preferred_notification_channel") or "") != "telegram":
                continue
            if owner_id:
                target_owner = str(target.get("owner_id") or "").strip()
                if not target_owner or target_owner != owner_id:
                    continue
            session_recipient = str(target.get("notification_recipient") or "").strip()
            sender_key = str(target.get("sender_id") or "")
            target_requester = str(
                target.get("requester_id")
                or (sender_key.rsplit(":chat:", 1)[0] if ":chat:" in sender_key else "")
                or ""
            ).strip()
            if requester_id:
                if not target_requester or target_requester != requester_id:
                    continue
                if chat_id and ":chat:" in sender_key:
                    if sender_key.rsplit(":chat:", 1)[1] != chat_id:
                        continue
            if session_recipient == recipient:
                return True
            if ":chat:" in sender_key:
                if sender_key.rsplit(":chat:", 1)[1] == recipient:
                    return True

        if owner_id and owner_id != requester_id:
            return False

        allowed_chat_ids = self._allowed_chat_ids.get("telegram", "")
        allowed_user_ids = self._allowed_user_ids.get("telegram", "")
        allowed_senders = self._allowed_senders.get("telegram", "")
        if requester_id:
            if requester_id == "rest:local":
                return is_telegram_recipient_allowed(
                    recipient,
                    allowed_chat_ids=allowed_chat_ids,
                    allowed_user_ids=allowed_user_ids,
                    allowed_senders=allowed_senders,
                )
            if requester_id.startswith("telegram:user:"):
                telegram_sender = requester_id.removeprefix("telegram:user:")
                allowed_users = {
                    str(value).strip()
                    for value in str(allowed_user_ids or "").split(",")
                    if str(value).strip()
                }
                allowed_legacy = {
                    str(value).strip()
                    for value in str(allowed_senders or "").split(",")
                    if str(value).strip()
                }
                if allowed_users and telegram_sender not in allowed_users:
                    return False
                if allowed_legacy and telegram_sender not in allowed_legacy:
                    return False
                return is_telegram_recipient_allowed(
                    recipient,
                    allowed_chat_ids=allowed_chat_ids,
                    allowed_user_ids=allowed_user_ids,
                    allowed_senders=allowed_senders,
                )
            if requester_id.startswith("rest:key:"):
                # A shared bearer key is allowed only at an explicitly
                # configured household chat.  It is never a per-user Telegram
                # identity and must not use a personal sender allowlist.
                allowed_chats = {
                    str(value).strip()
                    for value in str(allowed_chat_ids or "").split(",")
                    if str(value).strip()
                }
                if recipient in allowed_chats:
                    return True
                return False
            return False
        return is_telegram_recipient_allowed(
            recipient,
            allowed_chat_ids=allowed_chat_ids,
            allowed_user_ids=allowed_user_ids,
            allowed_senders=allowed_senders,
        )

    def is_slack_recipient_allowed(
        self,
        recipient: str,
        *,
        requester_id: str = "",
        chat_id: str = "",
        owner_id: str = "",
    ) -> bool:
        """Check explicit Slack channel/user allowlists and persisted ownership."""
        recipient = str(recipient or "").strip()
        chat_id = str(chat_id or "").strip()
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip()
        if not recipient:
            return False
        if chat_id and recipient != chat_id:
            return False
        try:
            from openjarvis.tools.request_context import is_shared_personal_principal

            if requester_id and is_shared_personal_principal(requester_id):
                return False
            if owner_id and is_shared_personal_principal(owner_id):
                return False
        except Exception:
            if requester_id.startswith("rest:key:") or owner_id.startswith("rest:key:"):
                return False

        allowed_channels = {
            str(value).strip()
            for value in str(self._allowed_chat_ids.get("slack", "")).split(",")
            if str(value).strip()
        }
        allowed_users = {
            str(value).strip()
            for value in str(self._allowed_user_ids.get("slack", "")).split(",")
            if str(value).strip()
        }
        allowed_senders = {
            str(value).strip()
            for value in str(self._allowed_senders.get("slack", "")).split(",")
            if str(value).strip()
        }
        owner_matches_requester = (
            not owner_id or not requester_id or owner_id == requester_id
        )
        allowlist_match = False
        if allowed_channels and owner_matches_requester:
            if recipient not in allowed_channels:
                if not chat_id or chat_id not in allowed_channels:
                    return False
            allowlist_match = True
        if allowed_users and owner_matches_requester:
            native_requester = (
                requester_id.removeprefix("slack:user:")
                if requester_id.startswith("slack:user:")
                else ""
            )
            if not native_requester or native_requester not in allowed_users:
                return False
            allowlist_match = True
        if allowed_senders and owner_matches_requester:
            native_requester = (
                requester_id.removeprefix("slack:user:")
                if requester_id.startswith("slack:user:")
                else ""
            )
            if not native_requester or native_requester not in allowed_senders:
                return False
            allowlist_match = True
        if allowlist_match:
            return True

        if requester_id:
            authorized = self._authorized_channel_recipients.get(
                ("slack", recipient),
                set(),
            )
            if requester_id in authorized and owner_matches_requester:
                return True
        try:
            targets = self._session_store.get_notification_targets()
        except Exception:
            targets = []
        for target in targets:
            if str(target.get("channel_type") or "").strip() != "slack":
                continue
            if owner_id:
                target_owner = str(target.get("owner_id") or "").strip()
                if not target_owner or target_owner != owner_id:
                    continue
            target_recipient = str(
                target.get("notification_recipient") or target.get("sender_id") or ""
            ).strip()
            if chat_id:
                sender_key = str(target.get("sender_id") or "").strip()
                target_chat = (
                    sender_key.rsplit(":chat:", 1)[1] if ":chat:" in sender_key else ""
                )
                if target_chat and target_chat != chat_id:
                    continue
                if not target_chat and target_recipient != chat_id:
                    continue
            if target_recipient != recipient:
                continue
            target_requester = str(target.get("requester_id") or "").strip()
            if requester_id:
                if target_requester == requester_id:
                    return True
            else:
                return True
        if requester_id == "rest:local":
            return True
        return False

    def is_imessage_recipient_allowed(
        self,
        recipient: str,
        *,
        requester_id: str = "",
        chat_id: str = "",
        owner_id: str = "",
    ) -> bool:
        """Check iMessage DM/group chat and sender allowlists."""
        recipient = str(recipient or "").strip()
        chat_id = str(chat_id or "").strip() or recipient
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip()
        if not recipient:
            return False
        try:
            from openjarvis.tools.request_context import is_shared_personal_principal

            if requester_id and is_shared_personal_principal(requester_id):
                return False
            if owner_id and is_shared_personal_principal(owner_id):
                return False
        except Exception:
            if requester_id.startswith("rest:key:") or owner_id.startswith("rest:key:"):
                return False
        if owner_id and requester_id and owner_id != requester_id:
            return False
        allowed_chats = {
            str(value).strip()
            for value in str(self._allowed_chat_ids.get("imessage", "")).split(",")
            if str(value).strip()
        }
        allowed_senders = {
            str(value).strip()
            for value in str(self._allowed_senders.get("imessage", "")).split(",")
            if str(value).strip()
        }
        allowed_users = {
            str(value).strip()
            for value in str(self._allowed_user_ids.get("imessage", "")).split(",")
            if str(value).strip()
        }
        if allowed_chats and chat_id not in allowed_chats:
            return False
        combined_senders = allowed_senders | allowed_users
        if requester_id.startswith("imessage:user:"):
            native_sender = requester_id.removeprefix("imessage:user:")
            if combined_senders and native_sender not in combined_senders:
                return False
        if allowed_chats or combined_senders:
            return True
        if requester_id:
            authorized = self._authorized_channel_recipients.get(
                ("imessage", recipient),
                set(),
            )
            if requester_id in authorized:
                return True
        return False

    def _telegram_recipient_allowed(self, recipient: str) -> bool:
        """Backward-compatible private alias for Telegram recipient checks."""
        return self.is_telegram_recipient_allowed(recipient)

    def _sender_allowed(
        self,
        sender_id: str,
        channel_type: str,
        chat_id: str = "",
        chat_type: str = "",
    ) -> bool:
        """Apply a channel-specific sender allowlist, when configured."""
        from openjarvis.smart_home.auth import is_sender_allowed

        if channel_type == "telegram":
            return is_telegram_sender_allowed(
                chat_id,
                sender_id,
                chat_type,
                allowed_chat_ids=self._allowed_chat_ids.get(channel_type, ""),
                allowed_user_ids=self._allowed_user_ids.get(channel_type, ""),
                allowed_senders=self._allowed_senders.get(channel_type, ""),
                require_authorized_senders=bool(
                    self._require_authorized_senders.get(channel_type, False)
                ),
                require_chat_id=bool(str(chat_id or "").strip()),
            )

        if channel_type == "slack":
            allowed_channels = {
                str(value).strip()
                for value in str(self._allowed_chat_ids.get("slack", "")).split(",")
                if str(value).strip()
            }
            allowed_users = {
                str(value).strip()
                for value in str(self._allowed_user_ids.get("slack", "")).split(",")
                if str(value).strip()
            }
            if allowed_channels and chat_id not in allowed_channels:
                return False
            if allowed_users and sender_id not in allowed_users:
                return False

        if channel_type == "imessage":
            allowed_chats = {
                str(value).strip()
                for value in str(self._allowed_chat_ids.get("imessage", "")).split(",")
                if str(value).strip()
            }
            allowed_senders = {
                str(value).strip()
                for value in str(self._allowed_senders.get("imessage", "")).split(",")
                if str(value).strip()
            }
            allowed_users = {
                str(value).strip()
                for value in str(self._allowed_user_ids.get("imessage", "")).split(",")
                if str(value).strip()
            }
            if allowed_chats and chat_id not in allowed_chats:
                return False
            combined_senders = allowed_senders | allowed_users
            if combined_senders and sender_id not in combined_senders:
                return False

        return is_sender_allowed(
            sender_id,
            self._allowed_senders.get(channel_type, ""),
            require_authorization=bool(
                self._require_authorized_senders.get(channel_type, False)
            ),
        )

    def handle_incoming(
        self,
        sender_id: str,
        content: str,
        channel_type: str,
        metadata: Optional[Dict[str, Any]] = None,
        max_length: int = _DEFAULT_MAX_LENGTH,
        authorization_id: str = "",
        chat_id: str = "",
        requester_id: str = "",
        correlation_id: str = "",
        owner_id: str = "",
    ) -> str:
        authorization_id = str(authorization_id or sender_id).strip()
        if not requester_id:
            requester_id = (
                f"{channel_type}:user:{authorization_id}"
                if channel_type == "telegram" and chat_id
                else authorization_id
            )
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        chat_id = str(chat_id or "").strip()
        correlation_id = str(correlation_id or uuid.uuid4().hex).strip()
        try:
            from openjarvis.tools.request_context import is_shared_personal_principal

            if is_shared_personal_principal(requester_id) or (
                owner_id and is_shared_personal_principal(owner_id)
            ):
                return ""
        except Exception:
            if requester_id.startswith("rest:key:"):
                return ""
        if channel_type == "telegram" and chat_id and requester_id:
            authorized_for_chat = self._authorized_telegram_recipients.setdefault(
                chat_id,
                set(),
            )
            authorized_for_chat.add(requester_id)
        chat_type = str((metadata or {}).get("chat_type", "")).strip()
        if not self._sender_allowed(
            authorization_id or sender_id,
            channel_type,
            chat_id=chat_id,
            chat_type=chat_type,
        ):
            return ""

        session_sender_id = sender_id
        if channel_type == "telegram" and chat_id:
            if str(sender_id).startswith("telegram:user:") and ":chat:" in str(
                sender_id
            ):
                session_sender_id = sender_id
            else:
                raw_sender = requester_id
                if raw_sender.startswith("telegram:user:"):
                    raw_sender = raw_sender.removeprefix("telegram:user:")
                session_sender_id = _telegram_session_key(
                    raw_sender or sender_id,
                    chat_id,
                )
        self._session_store.get_or_create(
            session_sender_id,
            channel_type,
            requester_id=requester_id,
            owner_id=owner_id,
        )

        # Command routing
        stripped = content.strip()
        approval_reply = None
        try:
            from openjarvis.tools.request_context import execution_deadline

            with execution_deadline(_OLLAMA_REQUEST_TIMEOUT_SECONDS):
                approval_reply = self._handle_approval_reply(
                    stripped,
                    requester_id=requester_id or authorization_id or sender_id,
                    chat_id=chat_id,
                )
        except Exception:
            logger.exception("Failed to execute approval reply")
            approval_reply = "לא הצלחתי לעבד את האישור. הפעולה לא בוצעה."
        if approval_reply is not None:
            return approval_reply

        if stripped.startswith("/"):
            result = self._handle_command(
                session_sender_id,
                stripped,
                channel_type,
                requester_id=requester_id or authorization_id or sender_id,
                chat_id=chat_id,
                correlation_id=correlation_id,
                owner_id=owner_id,
            )
            if result is not None:
                return result

        # Explicit-only memory: store/correct/forget/recall run without the model.
        try:
            from openjarvis.server.explicit_memory import handle_memory_command

            memory_reply = handle_memory_command(
                stripped, requester_id or authorization_id or sender_id
            )
        except Exception:
            logger.exception("Explicit memory command failed")
            memory_reply = None
        if memory_reply is not None:
            return memory_reply

        # "Keep in mind ..." style phrasing is not a supported save command. It
        # must never reach the model, which could claim the note was stored.
        try:
            from openjarvis.server.explicit_memory import (
                unsupported_memory_intent_reply,
            )

            memory_hint = unsupported_memory_intent_reply(
                stripped, requester_id or authorization_id or sender_id
            )
        except Exception:
            logger.exception("Unsupported-memory check failed")
            memory_hint = None
        if memory_hint is not None:
            return memory_hint

        # Regular chat — route to JarvisSystem.ask()
        return self._handle_chat(
            session_sender_id,
            stripped,
            channel_type,
            max_length,
            requester_id=requester_id or authorization_id or sender_id,
            chat_id=chat_id,
            correlation_id=correlation_id,
            owner_id=owner_id,
        )

    @staticmethod
    def _is_deterministic_ha_outcome(result: Any) -> bool:
        """Whether the agent answered a device command itself (not the model)."""
        metadata = result.get("metadata") if isinstance(result, dict) else None
        return isinstance(metadata, dict) and bool(metadata.get("ha_outcome"))

    @staticmethod
    def _claims_unverified_device_action(
        user_text: str,
        reply_text: str,
        tool_results: Any,
    ) -> bool:
        """A model reply that says it changed a device without a verified write.

        Only applies when the user's message is a device command (or a negated,
        deferred or ambiguous one: no write is justified there either) or an
        imperative request to lock/open/close/arm a door, gate, window or alarm,
        so ordinary sentences that happen to contain "turned off" are never touched.
        """
        reply = unicodedata.normalize("NFKC", str(reply_text or "")).replace("’", "'")
        if not _DEVICE_ACTION_CLAIM_RE.search(reply):
            return False
        user = unicodedata.normalize("NFKC", str(user_text or "")).replace("’", "'")
        try:
            from openjarvis.smart_home.intents import parse_home_command

            command = parse_home_command(user_text)
        except Exception:
            command = None
        guarded_command = (
            command is not None and command.kind in _DEVICE_CLAIM_GUARDED_KINDS
        )
        if not guarded_command and not _SENSITIVE_DEVICE_REQUEST_RE.search(user):
            return False
        for item in tool_results if isinstance(tool_results, list) else []:
            if not isinstance(item, dict) or item.get("success") is not True:
                continue
            name = str(item.get("tool_name", "")).lower()
            if "write" in name or "call_service" in name:
                return False
        return True

    @staticmethod
    def _no_device_action_notice(user_text: str) -> str:
        if re.search(r"[א-ת]", str(user_text or "")):
            return (
                "לא ביצעתי שום פעולה במכשיר (לא אומת שינוי). "
                "ציין את שם המכשיר בדיוק ונסה שוב."
            )
        return (
            "I did not change any device (no verified change). "
            "Please give the exact device name and try again."
        )

    def _pending_approval_notice(
        self,
        tool_results: Any,
        user_text: str,
        store: Any = None,
        requester_id: str = "",
        chat_id: str = "",
    ) -> str:
        """Tell the user which action waits for approval (model-driven path).

        The text of each pending action comes from the approval store (built by
        the server-side policy), never from the model, so the human sees what
        they are about to approve and not just an id.
        """
        if not isinstance(tool_results, list):
            return ""
        pending = [
            item["approval"]
            for item in tool_results
            if isinstance(item, dict)
            and isinstance(item.get("approval"), dict)
            and item["approval"].get("action_id")
        ]
        if not pending:
            return ""
        action_ids = [str(p["action_id"]) for p in pending]
        if requester_id:
            if store is not None:
                for action_id in action_ids:
                    store.present_action(
                        action_id,
                        requester_id=requester_id,
                        chat_id=str(chat_id or "").strip(),
                    )
            context_key = (
                str(requester_id).strip(),
                str(chat_id or "").strip(),
            )
            self._bounded_cache_put(
                self._approval_context_ids,
                context_key,
                {action_id for action_id in action_ids},
            )
        if store is None:
            try:
                from openjarvis.tools.proactive_tools import get_store

                store = get_store()
            except Exception:
                store = None
        if requester_id and store is not None:
            from openjarvis.tools.approval_store import TIER_MEDIUM

            medium_ids = []
            for action_id in action_ids:
                action = store.get_action(action_id)
                if action is not None and action.tier == TIER_MEDIUM:
                    medium_ids.append(action_id)
            batch_id = store.create_approval_batch(
                requester_id,
                medium_ids,
                chat_id=chat_id,
            )
            if batch_id:
                self._bounded_cache_put(
                    self._approval_batch_ids,
                    (
                        str(requester_id).strip(),
                        str(chat_id or "").strip(),
                    ),
                    batch_id,
                )
            else:
                self._approval_batch_ids.pop(
                    (
                        str(requester_id).strip(),
                        str(chat_id or "").strip(),
                    ),
                    None,
                )
        lines = []
        for action_id in action_ids:
            description = ""
            if store is not None:
                try:
                    action = store.get_action(action_id)
                    description = str(getattr(action, "description", "") or "")
                except Exception:
                    description = ""
            lines.append(
                f"- {action_id}: {description}" if description else f"- {action_id}"
            )
        listing = "\n".join(lines)
        first = action_ids[0]
        if re.search(r"[א-ת]", str(user_text or "")):
            return (
                f"הפעולה לא בוצעה והיא ממתינה לאישור שלך:\n{listing}\n"
                f"אשר עם /approve {first} או דחה עם /deny {first}. הרשימה: /pending."
            )
        return (
            f"The action was not performed; it is waiting for your approval:\n"
            f"{listing}\n"
            f"Approve with /approve {first} or reject with /deny {first}. "
            "List: /pending."
        )

    @staticmethod
    def _sensitive_bulk_approval_notice(
        content: str,
        store: Any,
        requester_id: str,
    ) -> Optional[str]:
        """Explain why "yes all" did not approve sensitive actions."""
        if not re.search(
            r"(?i)\b(?:yes|approve|כן|אשר|אישור|מאשר)\s+all\b"
            r"|\ball\s+(?:yes|approve|כן|אשר|אישור|מאשר)\b",
            content,
        ):
            return None
        try:
            from openjarvis.tools.approval_store import TIER_HIGH

            sensitive = [
                a
                for a in store.list_pending(requester_id=requester_id)
                if a.tier == TIER_HIGH
            ]
        except Exception:
            return None
        if not sensitive:
            return None
        return (
            "פעולות רגישות (מנעולים, אזעקות, אוטומציות) לא מאושרות בבת אחת. "
            "אשר כל אחת לפי מזהה: /approve <id>. הרשימה: /pending."
        )

    @classmethod
    def _unprocessed_approval_notice(
        cls,
        content: str,
        store: Any,
        requester_id: str,
    ) -> Optional[str]:
        """Say why a message that looked like an approval changed nothing."""
        bulk = cls._sensitive_bulk_approval_notice(content, store, requester_id)
        if bulk:
            return bulk
        try:
            from openjarvis.tools.proactive_tools import parse_approval_text

            parsed = parse_approval_text(content)
        except Exception:
            parsed = None
        if parsed is not None:
            # A clear decision for an action that is not (or no longer) open.
            if parsed["target"] == "all":
                return "אין פעולות ממתינות לאישור."
            return (
                f"לא נמצאה פעולה ממתינה עם המזהה {parsed['target']} "
                "(ייתכן שפג תוקפה או שכבר טופלה). הרשימה: /pending."
            )
        return cls._ambiguous_approval_notice(content, store, requester_id)

    @staticmethod
    def _ambiguous_approval_notice(
        content: str,
        store: Any,
        requester_id: str,
    ) -> Optional[str]:
        """Approval-looking text that is not a clear decision approves nothing."""
        try:
            from openjarvis.tools.proactive_tools import looks_like_approval
        except Exception:
            return None
        if content.lstrip().startswith("/") or not looks_like_approval(content):
            return None
        try:
            has_pending = bool(store.list_pending(requester_id=requester_id))
        except Exception:
            has_pending = False
        has_id = re.search(r"\b[a-f0-9]{12}\b", content.lower()) is not None
        if not (has_id or has_pending):
            return None
        return (
            "לא זיהיתי אישור חד-משמעי, ולכן לא בוצע דבר. כדי לאשר שלח רק: "
            "/approve <id> — לדחות: /deny <id>. הרשימה: /pending."
        )

    def _execute_approved(
        self,
        store: Any,
        action: Any,
        requester_id: str,
    ) -> str:
        """Run one approved action through the single guarded execution path."""
        from openjarvis.tools.approval_execution import (
            OUTCOME_NOT_CLAIMED,
            execute_approved_action,
        )
        from openjarvis.tools.approval_store import (
            OUTCOME_EXECUTED,
            OUTCOME_FAILED,
            OUTCOME_NOT_EXECUTED,
        )

        action_id = str(action.id)
        if self._approval_executor is None:
            return f"⚠️ הפעולה {action_id} אושרה אך לא בוצעה: אין משגר פעולות מאושר."
        report = execute_approved_action(
            store,
            action_id,
            requester_id=requester_id,
            executor=self._approval_executor,
        )
        detail = str(report.message or "").strip()[:200]
        if report.outcome == OUTCOME_EXECUTED:
            return f"✅ הפעולה {action_id} בוצעה: {action.description}"
        if report.outcome == OUTCOME_NOT_CLAIMED:
            return f"⚠️ הפעולה {action_id} כבר בביצוע או אינה מאושרת."
        if report.outcome == OUTCOME_NOT_EXECUTED:
            return (
                f"⚠️ הפעולה {action_id} אושרה אך לא בוצעה (לא בוצע שום שינוי): "
                f"{detail}. אפשר לשלוח את הפקודה שוב."
            )
        if report.outcome == OUTCOME_FAILED:
            return f"⚠️ הפעולה {action_id} נכשלה: {detail}. לא ניסיתי שוב."
        return (
            f"⚠️ לא ברור אם הפעולה {action_id} בוצעה: {detail}. "
            "לא ניסיתי שוב אוטומטית. בדוק את המכשיר; אם צריך — שלח את הפקודה "
            "מחדש (תידרש אישור חדש)."
        )

    def _handle_approval_reply(
        self,
        content: str,
        requester_id: str = "",
        chat_id: str = "",
    ) -> Optional[str]:
        """Process WhatsApp approval tokens before normal agent routing."""
        try:
            from openjarvis.tools.proactive_tools import (
                get_store,
                parse_approval_response,
            )

            store = self._approval_store or get_store()
            context_key = (
                str(requester_id).strip(),
                str(chat_id or "").strip(),
            )
            presented_ids = self._approval_context_ids.get(context_key)
            if not presented_ids:
                try:
                    presented_ids = (
                        store.list_presented_actions(
                            requester_id=str(requester_id).strip(),
                            chat_id=str(chat_id or "").strip(),
                        )
                        if hasattr(store, "list_presented_actions")
                        else set()
                    )
                    if presented_ids:
                        self._bounded_cache_put(
                            self._approval_context_ids,
                            context_key,
                            presented_ids,
                        )
                except Exception:
                    presented_ids = None
            batch_id = self._approval_batch_ids.get(context_key, "")
            if not batch_id:
                try:
                    live_batch = store.get_live_approval_batch(
                        str(requester_id).strip()
                    )
                    if (
                        isinstance(live_batch, dict)
                        and str(live_batch.get("chat_id") or "").strip()
                        == str(chat_id or "").strip()
                    ):
                        batch_id = str(live_batch.get("batch_id") or "").strip()
                        if batch_id:
                            self._bounded_cache_put(
                                self._approval_batch_ids,
                                context_key,
                                batch_id,
                            )
                except Exception:
                    batch_id = ""
            processed = parse_approval_response(
                content,
                store,
                requester_id=requester_id,
                batch_id=batch_id,
                presented_action_ids=presented_ids,
                chat_id=chat_id,
            )
        except Exception:
            logger.exception("Failed to process approval reply")
            from openjarvis.tools.proactive_tools import looks_like_approval

            if looks_like_approval(content):
                # Fail closed: never forward an approval phrase to the model.
                return "⚠️ לא ניתן היה לעבד את האישור. הפעולה לא בוצעה."
            return None

        if not processed:
            return self._unprocessed_approval_notice(content, store, requester_id)

        lines: List[str] = []
        for decision in processed:
            action_id = str(decision.get("id", ""))
            approved = bool(decision.get("approved"))
            action = store.get_action(action_id)
            if action is None:
                continue
            if (
                not requester_id
                or not action.requester_id
                or action.requester_id != requester_id
            ):
                lines.append(f"🚫 הפעולה {action_id} אינה מורשית למשתמש הנוכחי.")
                continue

            if not approved:
                lines.append(f"🚫 הפעולה {action_id} נדחתה.")
                continue

            lines.append(self._execute_approved(store, action, requester_id))

        bulk_notice = self._sensitive_bulk_approval_notice(content, store, requester_id)
        if bulk_notice and lines:
            lines.append(bulk_notice)
        return "\n".join(lines) if lines else None

    # --------------------------------------------------------------
    # Command parsing
    # --------------------------------------------------------------

    def _handle_command(
        self,
        sender_id: str,
        content: str,
        channel_type: str,
        requester_id: str = "",
        chat_id: str = "",
        correlation_id: str = "",
        owner_id: str = "",
    ) -> Optional[str]:
        owner_id = str(owner_id or "").strip() or str(requester_id or "").strip()
        parts = content.split(None, 2)
        cmd = parts[0].lower().split("@", 1)[0]

        if cmd in {"/start", "/help"}:
            return _HELP_TEXT

        if cmd == "/more":
            return self._handle_more(
                sender_id,
                channel_type,
                requester_id=requester_id,
                owner_id=owner_id,
            )

        if cmd == "/cancel":
            if channel_type != "telegram":
                return None
            return self._cancel_channel_request(
                chat_id=chat_id,
                requester_id=requester_id,
                owner_id=owner_id,
            )

        if cmd == "/status":
            return self._handle_chat(
                sender_id,
                "תן סיכום קצר בעברית של מצב הבית החכם: תאורה, מזגנים, "
                "אזעקה וחיישנים חשובים. בדוק מצב אמיתי דרך הכלים "
                "ואל תציג פעולה כבוצעה.",
                channel_type,
                _DEFAULT_MAX_LENGTH,
                requester_id=requester_id,
                stored_user_content="/status",
                correlation_id=correlation_id,
                chat_id=chat_id,
                owner_id=owner_id,
            )

        if cmd == "/lights":
            return self._handle_chat(
                sender_id,
                "בדוק ודווח בעברית קצרה מהם מצבי הנורות "
                "והמפסקים הדומיננטיים בבית. אל תשנה שום מצב.",
                channel_type,
                _DEFAULT_MAX_LENGTH,
                requester_id=requester_id,
                stored_user_content="/lights",
                correlation_id=correlation_id,
                chat_id=chat_id,
                owner_id=owner_id,
            )

        if cmd == "/climate":
            return self._handle_chat(
                sender_id,
                "בדוק ודווח בעברית קצרה את מצבי המזגנים "
                "והטמפרטורות הזמינות בבית. אל תשנה שום ערך.",
                channel_type,
                _DEFAULT_MAX_LENGTH,
                requester_id=requester_id,
                stored_user_content="/climate",
                correlation_id=correlation_id,
                chat_id=chat_id,
                owner_id=owner_id,
            )

        if cmd == "/security":
            return self._handle_chat(
                sender_id,
                "בדוק ודווח בעברית קצרה את מצב אזעקת הבית, מנעולים אם "
                "קיימים, דלתות וחיישני תנועה/מים/עשן. אל תבצע שינוי.",
                channel_type,
                _DEFAULT_MAX_LENGTH,
                requester_id=requester_id,
                stored_user_content="/security",
                correlation_id=correlation_id,
                chat_id=chat_id,
                owner_id=owner_id,
            )

        if cmd == "/home":
            return self._handle_chat(
                sender_id,
                "תן סיכום קצר בעברית של מצב הבית החכם. "
                "בדוק מצב אמיתי דרך הכלים ואל תציג פעולה כבוצעה.",
                channel_type,
                _DEFAULT_MAX_LENGTH,
                requester_id=requester_id,
                stored_user_content="/home",
                correlation_id=correlation_id,
                chat_id=chat_id,
                owner_id=owner_id,
            )

        if cmd in {"/history", "/export", "/settings"}:
            if cmd == "/history":
                session = self._session_store.get_or_create(
                    sender_id,
                    channel_type,
                    requester_id=requester_id,
                    owner_id=owner_id,
                )
                history = session.get("conversation_history", [])
                if not history:
                    return "אין היסטוריית שיחה זמינה כרגע."
                lines = ["היסטוריית השיחה האחרונה:"]
                for item in history[-10:]:
                    role = "משתמש" if item.get("role") == "user" else "Jarvis"
                    content = str(item.get("content", "")).strip()
                    if content:
                        lines.append(f"{role}: {content}")
                return "\n".join(lines)
            if cmd == "/export":
                return "הייצוא עדיין אינו זמין בשלב זה."
            return "הגדרות אדמיניסטרטוריות והעדפת שיחה יתווספו בשלבים הבאים."

        if cmd == "/pending":
            return self._handle_pending_actions(
                requester_id=requester_id,
                chat_id=chat_id,
            )

        if cmd in {"/approve", "/deny"}:
            if len(parts) < 2:
                action = "לאשר" if cmd == "/approve" else "לדחות"
                command_name = "/approve" if cmd == "/approve" else "/deny"
                return (
                    f"שלח {command_name} <id> כדי {action} פעולה, "
                    "או /pending לרשימת הפעולות."
                )
        if cmd in {"/approve", "/deny"} and len(parts) >= 2:
            action_id = parts[1].strip().lower()
            if action_id:
                decision = "כן" if cmd == "/approve" else "לא"
                return self._handle_approval_reply(
                    f"{action_id} {decision}",
                    requester_id=requester_id,
                    chat_id=chat_id,
                ) or (
                    f"לא נמצאה פעולה ממתינה עם מזהה {action_id}. "
                    "השתמש ב-/pending לרשימת הפעולות."
                )

        if cmd == "/notify" and len(parts) < 2:
            return "שלח /notify <telegram|slack|...> או /unsubscribe לביטול התראות."
        if cmd == "/notify" and len(parts) >= 2:
            pref = parts[1]
            notification_sender = sender_id
            if pref.lower() in {"none", "off", "clear", "unsubscribe"}:
                self._session_store.clear_notification_preference(
                    notification_sender,
                    channel_type,
                    requester_id=requester_id,
                    owner_id=owner_id,
                )
                notification_key = (
                    f"{channel_type}:owner:{owner_id}:sender:{notification_sender}"
                    if owner_id
                    else notification_sender
                )
                self._notification_recipients.pop(notification_key, None)
                self._notification_requesters.pop(notification_key, None)
                return "Notification preferences cleared for this chat."
            recipient = chat_id or requester_id or sender_id
            if channel_type == "telegram":
                if not self.is_telegram_recipient_allowed(
                    recipient,
                    requester_id=requester_id,
                    chat_id=chat_id or recipient,
                    owner_id=owner_id,
                ):
                    return (
                        "Telegram notification recipient is not authorized "
                        "for this chat."
                    )
            self._session_store.set_notification_preference(
                notification_sender,
                channel_type,
                pref,
                recipient=recipient,
                requester_id=requester_id,
                owner_id=owner_id,
            )
            notification_key = (
                f"{channel_type}:owner:{owner_id}:sender:{notification_sender}"
                if owner_id
                else notification_sender
            )
            self._notification_recipients[notification_key] = recipient
            if requester_id:
                self._notification_requesters[notification_key] = requester_id
            return f"Notifications will be sent to {pref}."

        if cmd == "/unsubscribe":
            self._session_store.clear_notification_preference(
                sender_id,
                channel_type,
                requester_id=requester_id,
                owner_id=owner_id,
            )
            notification_key = (
                f"{channel_type}:owner:{owner_id}:sender:{sender_id}"
                if owner_id
                else sender_id
            )
            self._notification_recipients.pop(notification_key, None)
            self._notification_requesters.pop(notification_key, None)
            return "Notification preferences cleared for this chat."

        if cmd == "/sessions":
            return self._handle_sessions(sender_id)

        if cmd == "/agents":
            return self._handle_agents_list(requester_id=requester_id)

        if cmd == "/agent" and len(parts) < 2:
            return "שלח /agent <id> status|pause|resume|message."
        if cmd == "/agent" and len(parts) >= 2:
            agent_id = parts[1]
            rest = parts[2] if len(parts) > 2 else "status"
            return self._handle_agent_command(
                agent_id,
                rest,
                requester_id=requester_id,
                chat_id=chat_id,
                correlation_id=correlation_id,
                owner_id=owner_id,
            )

        # Unknown commands must not be sent to the model or HA routing.
        return "פקודה לא מוכרת. שלח /help לרשימת הפקודות הזמינות."

    def _handle_more(
        self,
        sender_id: str,
        channel_type: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
    ) -> str:
        owner_id = str(owner_id or "").strip() or str(requester_id or "").strip()
        session = self._session_store.get_or_create(
            sender_id,
            channel_type,
            requester_id=requester_id,
            owner_id=owner_id,
        )
        pending = session.get("pending_response")
        if pending:
            self._session_store.clear_pending_response(
                sender_id,
                channel_type,
                requester_id=requester_id,
                owner_id=owner_id,
            )
            return pending
        return "No pending response."

    def _handle_pending_actions(
        self,
        requester_id: str = "",
        chat_id: str = "",
    ) -> str:
        try:
            from openjarvis.tools.proactive_tools import get_store

            store = self._approval_store or get_store()
            chat_id_value = str(chat_id or "").strip()
            pending = store.list_pending(
                requester_id=requester_id,
                chat_id=chat_id_value,
            )
            uncertain = store.list_uncertain(
                requester_id=requester_id,
                chat_id=chat_id_value,
            )
        except Exception:
            logger.exception("Failed to list pending actions")
            return "לא הצלחתי לקרוא את רשימת הפעולות הממתינות."
        if requester_id:
            from openjarvis.tools.approval_store import TIER_MEDIUM

            if store is not None:
                for action in pending:
                    store.present_action(
                        action.id,
                        requester_id=requester_id,
                        chat_id=str(chat_id or "").strip(),
                    )
            context_key = (
                str(requester_id).strip(),
                str(chat_id or "").strip(),
            )
            self._bounded_cache_put(
                self._approval_context_ids,
                context_key,
                {str(action.id) for action in pending},
            )
            medium_ids = [
                str(action.id) for action in pending if action.tier == TIER_MEDIUM
            ]
            batch_id = store.create_approval_batch(
                requester_id,
                medium_ids,
                chat_id=chat_id,
            )
            if batch_id:
                self._bounded_cache_put(
                    self._approval_batch_ids,
                    (
                        str(requester_id).strip(),
                        str(chat_id or "").strip(),
                    ),
                    batch_id,
                )
            else:
                self._approval_batch_ids.pop(
                    (
                        str(requester_id).strip(),
                        str(chat_id or "").strip(),
                    ),
                    None,
                )
        if not pending and not uncertain:
            return "אין פעולות רגישות ממתינות לאישור."

        lines: List[str] = []
        if pending:
            lines.append("פעולות ממתינות:")
            for action in pending:
                lines.append(f"- {action.id}: {action.description}")
            lines.append("אשר/דחה עם: /approve <id> או /deny <id>")
        if uncertain:
            lines.append("⚠️ פעולות שלא ברור אם בוצעו (לא נוסו שוב אוטומטית):")
            for action in uncertain:
                lines.append(f"- {action.id}: {action.description}")
            lines.append(
                "בדוק את המכשיר ידנית; אם צריך — שלח את הפקודה מחדש (תידרש אישור חדש)."
            )
        return "\n".join(lines)

    def _handle_agents_list(self, requester_id: str = "") -> str:
        if not self._agent_manager:
            return "No agent manager configured."
        list_agents = getattr(self._agent_manager, "list_agents", None)
        if callable(list_agents):
            try:
                agents = list_agents(requester_id=requester_id)
            except TypeError:
                all_agents = list_agents()
                agents = [
                    agent
                    for agent in all_agents
                    if str(
                        agent.get("owner_id")
                        or (agent.get("config", {}) or {}).get(
                            "_openjarvis_owner_id",
                            "",
                        )
                        or (agent.get("config", {}) or {}).get(
                            "_openjarvis_requester_id",
                            "",
                        )
                        or ""
                    ).strip()
                    == requester_id
                ]
        else:
            agents = []
        if not agents:
            return "No agents currently running."
        lines = []
        for a in agents:
            name = a.get("name", a.get("agent_id", "unknown"))
            status = a.get("status", "unknown")
            lines.append(f"  {name} — {status}")
        return "Running agents:\n" + "\n".join(lines)

    def _handle_agent_command(
        self,
        agent_id: str,
        action: str,
        *,
        requester_id: str = "",
        chat_id: str = "",
        correlation_id: str = "",
        owner_id: str = "",
    ) -> str:
        if not self._agent_manager:
            return "No agent manager configured."
        action_lower = action.strip().lower()
        state = self._agent_manager.get_agent(agent_id)
        if state is None:
            return f"Agent '{agent_id}' not found."
        owner_id = str(
            state.get("owner_id")
            or (state.get("config", {}) or {}).get("_openjarvis_owner_id")
            or (state.get("config", {}) or {}).get("_openjarvis_requester_id")
            or ""
        ).strip()
        if not requester_id or requester_id.startswith("rest:key:"):
            return f"Agent '{agent_id}' not found."
        if owner_id and owner_id != requester_id:
            return f"Agent '{agent_id}' not found."
        if action_lower == "status":
            name = state.get("name", agent_id)
            status = state.get("status", "unknown")
            return f"Agent '{name}': {status}"
        if action_lower == "pause":
            self._agent_manager.pause_agent(agent_id)
            return f"Agent '{agent_id}' paused."
        if action_lower == "resume":
            self._agent_manager.resume_agent(agent_id)
            return f"Agent '{agent_id}' resumed."
        # Treat as a message to the agent
        result = self._agent_manager.send_message(
            agent_id,
            action,
            requester_id=requester_id or None,
            chat_id=chat_id,
            correlation_id=correlation_id,
            owner_id=owner_id or requester_id,
        )
        return str(result) if result else f"Message sent to agent '{agent_id}'."

    # --------------------------------------------------------------
    # Chat handling
    # --------------------------------------------------------------

    def _handle_sessions(self, sender_id: str) -> str:
        targets = self._session_store.get_notification_targets()
        user_sessions = [t for t in targets if t["sender_id"] == sender_id]
        if not user_sessions:
            return "No active sessions with notification preferences."
        lines = []
        for s in user_sessions:
            lines.append(
                f"  {s['channel_type']} -> "
                f"notifications: {s['preferred_notification_channel']}"
            )
        return "Your sessions:\n" + "\n".join(lines)

    def _general_ha_tool_results_verified(
        self,
        tool_results: Any,
    ) -> bool:
        if not isinstance(tool_results, list):
            return True

        ha_results = [
            item
            for item in tool_results
            if isinstance(item, dict)
            and (
                "ha_" in str(item.get("tool_name", "")).lower()
                or "homeassistant" in str(item.get("tool_name", "")).lower()
                or str(item.get("tool_name", "")).lower().startswith("hass")
            )
        ]
        if not ha_results:
            return True

        for tool_result in ha_results:
            if tool_result.get("success") is not True:
                return False

            tool_name = str(tool_result.get("tool_name", "")).lower()
            if "read" in tool_name or "get_state" in tool_name:
                arguments = tool_result.get("arguments", {})
                argument_entity_id = ""
                top_entity_id = ""
                nested_entity_id = ""
                top_state = ""
                nested_state = ""
                top_service = ""
                nested_service = ""
                if isinstance(arguments, dict):
                    nested = arguments.get("arguments")
                    if isinstance(nested, dict):
                        argument_entity_id = (
                            str(nested.get("entity_id", "")).strip().lower()
                        )
                        nested_entity_id = argument_entity_id
                        nested_state = str(nested.get("state", "")).strip().lower()
                        nested_service = str(nested.get("service", "")).strip().lower()
                    else:
                        argument_entity_id = (
                            str(arguments.get("entity_id", "")).strip().lower()
                        )
                    top_entity_id = str(arguments.get("entity_id", "")).strip().lower()
                    top_state = str(arguments.get("state", "")).strip().lower()
                    top_service = str(arguments.get("service", "")).strip().lower()
                if (
                    top_entity_id
                    and nested_entity_id
                    and (top_entity_id != nested_entity_id)
                ):
                    return False
                if top_state and nested_state and (top_state != nested_state):
                    return False
                if top_service and nested_service and (top_service != nested_service):
                    return False
                if not argument_entity_id:
                    return False
                returned_entity = _ha_payload_entity_id(tool_result.get("content"))
                returned_state = _ha_payload_state(tool_result.get("content"))
                if not returned_entity or returned_entity != argument_entity_id:
                    return False
                if not returned_state:
                    return False
                continue
            if "write" not in tool_name and "call_service" not in tool_name:
                continue

            expected_state = ""
            argument_entity_id = ""
            top_entity_id = ""
            nested_entity_id = ""
            top_state = ""
            nested_state = ""
            top_service = ""
            nested_service = ""
            arguments = tool_result.get("arguments", {})
            if isinstance(arguments, dict):
                nested = arguments.get("arguments")
                if isinstance(nested, dict):
                    service = str(nested.get("service", "")).strip().lower()
                    argument_entity_id = (
                        str(nested.get("entity_id", "")).strip().lower()
                    )
                    nested_entity_id = argument_entity_id
                    nested_state = str(nested.get("state", "")).strip().lower()
                    nested_service = service
                    if service == "turn_on":
                        expected_state = "on"
                    elif service == "turn_off":
                        expected_state = "off"
                else:
                    service = str(arguments.get("service", "")).strip().lower()
                    argument_entity_id = (
                        str(arguments.get("entity_id", "")).strip().lower()
                    )
                    top_service = service
                    if service == "turn_on":
                        expected_state = "on"
                    elif service == "turn_off":
                        expected_state = "off"
                top_entity_id = str(arguments.get("entity_id", "")).strip().lower()
                top_state = str(arguments.get("state", "")).strip().lower()
            if isinstance(arguments, dict):
                top_entity_id = str(arguments.get("entity_id", "")).strip().lower()
                top_state = str(arguments.get("state", "")).strip().lower()
                top_service = str(arguments.get("service", "")).strip().lower()
            if top_entity_id and nested_entity_id and top_entity_id != nested_entity_id:
                return False
            if top_state and nested_state and top_state != nested_state:
                return False
            if top_service and nested_service and (top_service != nested_service):
                return False

            if not argument_entity_id:
                return False
            verified_entity_id = _ha_payload_entity_id(tool_result.get("content"))
            if not verified_entity_id or verified_entity_id != argument_entity_id:
                return False
            verified_state = _ha_payload_state(tool_result.get("content"))
            if not verified_state:
                return False
            if expected_state and verified_state != expected_state:
                return False
            explicit_state = nested_state or top_state
            if explicit_state and explicit_state != verified_state:
                return False
        return True

    def _queue_long_request_progress(
        self,
        correlation_id: str,
        chat_id: str,
        requester_id: str,
        owner_id: str,
        content: str,
    ) -> bool:
        correlation_id = str(correlation_id or "").strip()
        chat_id = _normalize_telegram_chat_key(chat_id)
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        if not correlation_id or not chat_id or not requester_id:
            return False
        message = (
            _LONG_REQUEST_PROGRESS_HE
            if re.search(r"[א-ת]", content)
            else _LONG_REQUEST_PROGRESS_EN
        )
        dedup_key = f"{_LONG_REQUEST_PROGRESS_DEDUP_PREFIX}{correlation_id}"
        queued = self._ledger_call(
            "queue_notification",
            dedup_key,
            "telegram",
            chat_id,
            message,
            requester_id=requester_id,
            owner_id=owner_id,
        )
        if queued:
            self._ledger_call(
                "advance_channel_request",
                correlation_id,
                "progress",
                expected_from="queued",
                progress_sent=True,
            )
        return bool(queued)

    def _queue_long_request_result(
        self,
        correlation_id: str,
        chat_id: str,
        requester_id: str,
        owner_id: str,
        message: str,
    ) -> bool:
        correlation_id = str(correlation_id or "").strip()
        chat_id = _normalize_telegram_chat_key(chat_id)
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        message = _normalize_channel_response(message)
        if not correlation_id or not chat_id or not requester_id or not message:
            return False
        return bool(
            self._ledger_call(
                "queue_notification",
                f"{_LONG_REQUEST_RESULT_DEDUP_PREFIX}{correlation_id}",
                "telegram",
                chat_id,
                message,
                requester_id=requester_id,
                owner_id=owner_id,
            )
        )

    def _channel_request_accepting_result(
        self,
        *,
        channel_type: str,
        correlation_id: str,
    ) -> bool:
        """Whether a Telegram worker may still publish or persist a result."""
        if str(channel_type or "").strip() != "telegram":
            return True
        if self._closing:
            return False
        correlation_id = str(correlation_id or "").strip()
        if not correlation_id:
            return True
        with self._channel_request_lock:
            state = self._channel_request_states.get(correlation_id)
        if state is not None:
            if state.get("completion_won"):
                return True
            deadline_at = float(state.get("deadline_at") or 0.0)
            return deadline_at <= 0.0 or time.time() < deadline_at
        job = self._ledger_call(
            "get_channel_request",
            correlation_id,
        )
        if not isinstance(job, dict):
            return True
        return str(job.get("state") or "") in {"queued", "progress"}

    def _append_channel_assistant_if_active(
        self,
        *,
        sender_id: str,
        channel_type: str,
        content: str,
        correlation_id: str,
        action_outcome: str,
        requester_id: str,
        owner_id: str,
    ) -> bool:
        """Atomically claim completion and append the Telegram assistant result."""
        correlation_id = str(correlation_id or "").strip()
        if str(channel_type or "").strip() != "telegram":
            self._session_store.append_message(
                sender_id,
                channel_type,
                "assistant",
                content,
                correlation_id=correlation_id,
                action_outcome=action_outcome,
                requester_id=requester_id,
                owner_id=owner_id,
            )
            return True
        with self._channel_request_lock:
            state = self._channel_request_states.get(correlation_id)
            if state is None:
                job = self._ledger_call(
                    "get_channel_request",
                    correlation_id,
                )
                if isinstance(job, dict) and str(job.get("state") or "") not in {
                    "queued",
                    "progress",
                }:
                    return False
            elif state.get("completion_won"):
                pass
            else:
                if time.time() >= float(state.get("deadline_at") or 0.0):
                    return False
                completed = self._ledger_call(
                    "advance_channel_request",
                    correlation_id,
                    "completed",
                    expected_from=(
                        "progress"
                        if state.get("progress_sent")
                        else "queued"
                    ),
                )
                if completed is not True:
                    return False
                state["completion_won"] = True
            self._session_store.append_message(
                sender_id,
                channel_type,
                "assistant",
                content,
                correlation_id=correlation_id,
                action_outcome=action_outcome,
                requester_id=requester_id,
                owner_id=owner_id,
            )
        return True

    def _on_channel_request_done(
        self,
        correlation_id: str,
        future: concurrent.futures.Future[Any],
    ) -> None:
        correlation_id = str(correlation_id or "").strip()
        with self._channel_request_lock:
            state = self._channel_request_states.get(correlation_id)
        if state is None:
            return
        if future.cancelled():
            cancel_transition = self._ledger_call(
                "advance_channel_request",
                correlation_id,
                "cancelled",
                expected_from=(
                    "progress"
                    if state.get("progress_sent")
                    else "queued"
                ),
                reason="future_cancelled",
            )
            if cancel_transition is not True:
                return
            with self._channel_request_lock:
                self._channel_request_states.pop(correlation_id, None)
                self._channel_request_futures.pop(correlation_id, None)
            timer = state.get("timer")
            if isinstance(timer, threading.Timer):
                timer.cancel()
            return
        try:
            response = future.result()
            if (
                hasattr(response, "metadata")
                and isinstance(getattr(response, "metadata", None), dict)
                and getattr(response, "metadata", {}).get("deadline_expired")
                is True
            ):
                self._expire_channel_request(correlation_id)
                return
        except concurrent.futures.CancelledError:
            return
        except BaseException as exc:
            with self._channel_request_lock:
                if self._channel_request_states.get(correlation_id) is not state:
                    return
                self._channel_request_states.pop(correlation_id, None)
                self._channel_request_futures.pop(correlation_id, None)
            timer = state.get("timer")
            if isinstance(timer, threading.Timer):
                timer.cancel()
            deadline_expired = (
                time.time() >= float(state.get("deadline_at") or 0.0)
            )
            timed_out = deadline_expired and isinstance(exc, TimeoutError)
            if deadline_expired and not timed_out:
                try:
                    from openjarvis.agents._utility_commands import is_timeout_error

                    timed_out = is_timeout_error(exc)
                except Exception:
                    timed_out = False
            new_state = "timed_out" if timed_out else "interrupted"
            self._ledger_call(
                "advance_channel_request",
                correlation_id,
                new_state,
                expected_from=(
                    "progress"
                    if state.get("progress_sent")
                    else "queued"
                ),
                reason=(
                    "absolute_deadline"
                    if timed_out
                    else (
                        "worker_timeout"
                        if isinstance(exc, TimeoutError)
                        else "worker_error"
                    )
                ),
            )
            if isinstance(exc, BaseException) and not isinstance(exc, Exception):
                # A process-level crash (for example an injected
                # ``BaseException``) leaves the delivery ledger unchanged so
                # the existing restart recovery can mark it interrupted and
                # tell the sender to resend.  It must never be reclassified
                # as a normal delivery failure inside the crashed process.
                return
            if timed_out:
                self._ledger_call(
                    "advance_delivery",
                    "telegram",
                    correlation_id,
                    "delivery_failed",
                    expected_from="processing",
                    error_class="TimeoutError",
                    reason="absolute_300_seconds",
                    recovery_action="notice_pending",
                )
            else:
                self._ledger_call(
                    "advance_delivery",
                    "telegram",
                    correlation_id,
                    "delivery_failed",
                    expected_from="processing",
                    error_class=type(exc).__name__,
                    reason=(
                        "worker_timeout"
                        if isinstance(exc, TimeoutError)
                        else "worker_error"
                    ),
                    recovery_action="notice_pending",
                )
            if state.get("progress_sent"):
                hebrew = bool(re.search(r"[א-ת]", str(state.get("content") or "")))
                message = (
                    _LONG_REQUEST_TIMEOUT_HE
                    if timed_out and hebrew
                    else (
                        _LONG_REQUEST_TIMEOUT_EN
                        if timed_out
                        else _failure_reply(exc, str(state.get("content") or ""))
                    )
                )
                self._session_store.append_message(
                    str(state.get("sender_id") or ""),
                    "telegram",
                    "assistant",
                    message,
                    correlation_id=correlation_id,
                    action_outcome="failed",
                    requester_id=str(state.get("requester_id") or ""),
                    owner_id=str(state.get("owner_id") or ""),
                )
                self._queue_long_request_result(
                    correlation_id,
                    str(state.get("chat_id") or ""),
                    str(state.get("requester_id") or ""),
                    str(state.get("owner_id") or ""),
                    message,
                )
            return

        with self._channel_request_lock:
            active = self._channel_request_states.get(correlation_id)
            if active is not state:
                return
            if time.time() >= float(state.get("deadline_at") or 0.0):
                expired = True
            else:
                expired = False
            if not expired and state.get("progress_sent"):
                self._channel_request_states.pop(correlation_id, None)
                self._channel_request_futures.pop(correlation_id, None)
        if expired:
            self._expire_channel_request(correlation_id)
            return

        completed_transition = self._ledger_call(
            "advance_channel_request",
            correlation_id,
            "completed",
            expected_from=(
                "progress"
                if state.get("progress_sent")
                else "queued"
            ),
        )
        if state.get("progress_sent"):
            self._ledger_call(
                "advance_delivery",
                "telegram",
                correlation_id,
                "reply_generated",
                expected_from="processing",
            )
            self._queue_long_request_result(
                correlation_id,
                str(state.get("chat_id") or ""),
                str(state.get("requester_id") or ""),
                str(state.get("owner_id") or ""),
                response,
            )
            with self._channel_request_lock:
                self._channel_request_states.pop(correlation_id, None)
                self._channel_request_futures.pop(correlation_id, None)
            timer = state.get("timer")
            if isinstance(timer, threading.Timer):
                timer.cancel()

    def _expire_channel_request(self, correlation_id: str) -> None:
        correlation_id = str(correlation_id or "").strip()
        with self._channel_request_lock:
            state = self._channel_request_states.pop(correlation_id, None)
            future = self._channel_request_futures.pop(correlation_id, None)
        if state is None:
            return
        if state.get("completion_won"):
            return
        cancel_event = state.get("cancel_event")
        if hasattr(cancel_event, "set"):
            cancel_event.set()
        if future is not None:
            future.cancel()
        timer = state.get("timer")
        if isinstance(timer, threading.Timer):
            timer.cancel()
        timed_transition = self._ledger_call(
            "advance_channel_request",
            correlation_id,
            "timed_out",
            expected_from=(
                "progress"
                if state.get("progress_sent")
                else "queued"
            ),
            reason="absolute_deadline",
        )
        if timed_transition is not True:
            return
        self._ledger_call(
            "advance_delivery",
            "telegram",
            correlation_id,
            "delivery_failed",
            expected_from="processing",
            error_class="TimeoutError",
            reason="absolute_300_seconds",
            recovery_action="notice_pending",
        )
        hebrew = bool(re.search(r"[א-ת]", str(state.get("content") or "")))
        message = (
            _LONG_REQUEST_TIMEOUT_HE
            if hebrew
            else _LONG_REQUEST_TIMEOUT_EN
        )
        self._session_store.append_message(
            str(state.get("sender_id") or ""),
            "telegram",
            "assistant",
            message,
            correlation_id=correlation_id,
            action_outcome="failed",
            requester_id=str(state.get("requester_id") or ""),
            owner_id=str(state.get("owner_id") or ""),
        )
        self._queue_long_request_result(
            correlation_id,
            str(state.get("chat_id") or ""),
            str(state.get("requester_id") or ""),
            str(state.get("owner_id") or ""),
            message,
        )

    def _cancel_channel_request(
        self,
        *,
        chat_id: str,
        requester_id: str,
        owner_id: str,
    ) -> str:
        chat_id = _normalize_telegram_chat_key(chat_id)
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        active = self._ledger_call(
            "get_active_channel_request",
            chat_id=chat_id,
            requester_id=requester_id,
            owner_id=owner_id,
        )
        correlation_id = (
            str(active.get("correlation_id") or "").strip()
            if isinstance(active, dict)
            else ""
        )
        if not correlation_id:
            return "אין כרגע בקשה פעילה לביטול." if chat_id else "No active request to cancel."
        hebrew = True
        with self._channel_request_lock:
            state = self._channel_request_states.get(correlation_id)
            if state is not None and state.get("completion_won"):
                return "הבקשה כבר הושלמה ולא ניתנת לביטול." if chat_id else "The request already completed and cannot be cancelled."
            state = self._channel_request_states.pop(correlation_id, None)
            future = self._channel_request_futures.pop(correlation_id, None)
        if state is not None:
            hebrew = bool(re.search(r"[א-ת]", str(state.get("content") or "")))
            cancel_event = state.get("cancel_event")
            if hasattr(cancel_event, "set"):
                cancel_event.set()
            timer = state.get("timer")
            if isinstance(timer, threading.Timer):
                timer.cancel()
        if future is not None:
            future.cancel()
        cancel_transition = self._ledger_call(
            "advance_channel_request",
            correlation_id,
            "cancelled",
            expected_from=("progress" if state and state.get("progress_sent") else "queued"),
            reason="user_cancel",
        )
        if cancel_transition is not True:
            return "הבקשה כבר הושלמה ולא ניתנת לביטול." if chat_id else "The request already completed and cannot be cancelled."
        self._ledger_call(
            "advance_delivery",
            "telegram",
            correlation_id,
            "delivery_failed",
            expected_from="processing",
            error_class="CancelledError",
            reason="user_cancel",
            recovery_action="notice_pending",
        )
        message = _LONG_REQUEST_CANCELLED_HE if hebrew else _LONG_REQUEST_CANCELLED_EN
        self._session_store.append_message(
            str((state or {}).get("sender_id") or ""),
            "telegram",
            "assistant",
            message,
            correlation_id=correlation_id,
            action_outcome="cancelled",
            requester_id=requester_id,
            owner_id=owner_id,
        )
        return message

    def _handle_chat(
        self,
        sender_id: str,
        content: str,
        channel_type: str,
        max_length: int,
        requester_id: str = "",
        stored_user_content: str = "",
        correlation_id: str = "",
        chat_id: str = "",
        owner_id: str = "",
    ) -> str:
        """Enforce one outer wall-clock budget across every channel route."""
        correlation_id = str(correlation_id or uuid.uuid4().hex).strip()
        if channel_type == "telegram" and chat_id:
            with self._channel_request_lock:
                if self._closing or len(
                    self._channel_request_states
                ) >= _LONG_REQUEST_MAX_ACTIVE:
                    self._ledger_call(
                        "advance_delivery",
                        "telegram",
                        correlation_id,
                        "delivery_failed",
                        expected_from="processing",
                        error_class="Overload",
                        reason="capacity_overload",
                        recovery_action="notice_pending",
                    )
                    return (
                        _LONG_REQUEST_OVERLOAD_HE
                        if re.search(r"[א-ת]", content)
                        else _LONG_REQUEST_OVERLOAD_EN
                    )
            state: Dict[str, Any] = {
                "progress_sent": False,
                "future": None,
                "timer": None,
                "cancel_event": threading.Event(),
                "sender_id": str(sender_id or "").strip(),
                "chat_id": _normalize_telegram_chat_key(chat_id),
                "requester_id": str(requester_id or "").strip(),
                "owner_id": str(owner_id or "").strip()
                or str(requester_id or "").strip(),
                "content": str(stored_user_content or content or "").strip(),
                "deadline_at": time.time() + _MAX_LONG_REQUEST_SECONDS,
            }
            try:
                from openjarvis.tools.request_context import request_context
                from openjarvis.tools.request_context import set_tool_cancel_event

                routing = self._ledger_call(
                    "get_delivery_routing",
                    "telegram",
                    correlation_id=correlation_id,
                )
                update_id = (
                    str(routing.get("update_id") or "").strip()
                    if isinstance(routing, dict)
                    else ""
                )
                session_key = str(sender_id or "").strip()
                self._ledger_call(
                    "begin_channel_request",
                    correlation_id,
                    channel_type="telegram",
                    chat_id=state["chat_id"],
                    sender_id=session_key,
                    requester_id=state["requester_id"],
                    owner_id=state["owner_id"],
                    session_key=session_key,
                    update_id=update_id,
                    absolute_deadline=state["deadline_at"],
                )

                def terminalize_capacity_rejection() -> None:
                    self._ledger_call(
                        "advance_channel_request",
                        correlation_id,
                        "cancelled",
                        expected_from="queued",
                        reason="capacity_overload",
                    )
                    self._ledger_call(
                        "advance_delivery",
                        "telegram",
                        correlation_id,
                        "delivery_failed",
                        expected_from="processing",
                        error_class="Overload",
                        reason="capacity_overload",
                        recovery_action="notice_pending",
                    )

                def run_request() -> str:
                    with request_context(
                        requester_id=requester_id,
                        chat_id=chat_id,
                        correlation_id=correlation_id,
                        owner_id=owner_id,
                        lane="interactive",
                        deadline_timeout=_MAX_LONG_REQUEST_SECONDS,
                    ):
                        set_tool_cancel_event(state["cancel_event"])
                        if (
                            state["cancel_event"].is_set()
                            or time.time() >= float(state["deadline_at"])
                        ):
                            return ""
                        return self._handle_chat_impl(
                            sender_id,
                            content,
                            channel_type,
                            max_length,
                            requester_id=requester_id,
                            stored_user_content=content,
                            correlation_id=correlation_id,
                            chat_id=chat_id,
                            owner_id=owner_id,
                        )

                with self._channel_request_lock:
                    if self._closing or len(
                        self._channel_request_states
                    ) >= _LONG_REQUEST_MAX_ACTIVE:
                        terminalize_capacity_rejection()
                        return (
                            _LONG_REQUEST_OVERLOAD_HE
                            if re.search(r"[א-ת]", content)
                            else _LONG_REQUEST_OVERLOAD_EN
                        )
                    try:
                        future = self._channel_request_executor.submit(
                            run_request,
                            _context=contextvars.copy_context(),
                            _tool_name="telegram_request",
                        )
                    except RuntimeError:
                        terminalize_capacity_rejection()
                        return (
                            _LONG_REQUEST_OVERLOAD_HE
                            if re.search(r"[א-ת]", content)
                            else _LONG_REQUEST_OVERLOAD_EN
                        )
                    if future is None:
                        terminalize_capacity_rejection()
                        return (
                            _LONG_REQUEST_OVERLOAD_HE
                            if re.search(r"[א-ת]", content)
                            else _LONG_REQUEST_OVERLOAD_EN
                        )
                    state["future"] = future
                    self._channel_request_states[correlation_id] = state
                    self._channel_request_futures[correlation_id] = future
                future.add_done_callback(
                    lambda completed: self._on_channel_request_done(
                        correlation_id,
                        completed,
                    )
                )
                timer = threading.Timer(
                    _MAX_LONG_REQUEST_SECONDS,
                    lambda: self._expire_channel_request(correlation_id),
                )
                timer.daemon = True
                state["timer"] = timer
                timer.start()

                try:
                    response = future.result(
                        timeout=_INITIAL_TELEGRAM_RESPONSE_SECONDS
                    )
                    if (
                        hasattr(response, "metadata")
                        and isinstance(getattr(response, "metadata", None), dict)
                        and getattr(response, "metadata", {}).get(
                            "deadline_expired"
                        )
                        is True
                    ):
                        self._expire_channel_request(correlation_id)
                        return ""
                    if time.time() >= float(state["deadline_at"]):
                        self._expire_channel_request(correlation_id)
                        return ""
                    with self._channel_request_lock:
                        active = self._channel_request_states.get(correlation_id)
                        if active is not state:
                            return ""
                        self._channel_request_states.pop(correlation_id, None)
                        self._channel_request_futures.pop(correlation_id, None)
                    self._ledger_call(
                        "advance_channel_request",
                        correlation_id,
                        "completed",
                        expected_from=(
                            "progress"
                            if state.get("progress_sent")
                            else "queued"
                        ),
                    )
                    timer.cancel()
                    return response
                except concurrent.futures.CancelledError:
                    with self._channel_request_lock:
                        self._channel_request_states.pop(correlation_id, None)
                        self._channel_request_futures.pop(correlation_id, None)
                    timer.cancel()
                    return ""
                except concurrent.futures.TimeoutError:
                    if future.done():
                        try:
                            response = future.result()
                        except BaseException:
                            return ""
                        if time.time() >= float(state["deadline_at"]):
                            self._expire_channel_request(correlation_id)
                            return ""
                        with self._channel_request_lock:
                            active = self._channel_request_states.get(correlation_id)
                            if active is not state:
                                return ""
                            self._channel_request_states.pop(correlation_id, None)
                            self._channel_request_futures.pop(correlation_id, None)
                        self._ledger_call(
                            "advance_channel_request",
                            correlation_id,
                            "completed",
                            expected_from=(
                                "progress"
                                if state.get("progress_sent")
                                else "queued"
                            ),
                        )
                        timer.cancel()
                        return response
                    state["progress_sent"] = True
                    self._ledger_call(
                        "mark_delivery_progress",
                        "telegram",
                        correlation_id,
                        progress_text=(
                            _LONG_REQUEST_PROGRESS_HE
                            if re.search(r"[א-ת]", content)
                            else _LONG_REQUEST_PROGRESS_EN
                        ),
                    )
                    self._queue_long_request_progress(
                        correlation_id,
                        chat_id,
                        requester_id,
                        owner_id,
                        content,
                    )
                    return ""
            except Exception as exc:
                try:
                    from openjarvis.agents._utility_commands import is_timeout_error

                    timed_out = is_timeout_error(exc)
                except Exception:
                    timed_out = False
                if timed_out:
                    if channel_type == "telegram":
                        return ""
                    return _failure_reply(exc, content)
                logger.exception("Channel long-request dispatch failed")
                return _EMPTY_RESPONSE_FALLBACK
        try:
            from openjarvis.tools.request_context import execution_deadline

            with execution_deadline(_OLLAMA_REQUEST_TIMEOUT_SECONDS):
                return self._handle_chat_impl(
                    sender_id,
                    content,
                    channel_type,
                    max_length,
                    requester_id=requester_id,
                    stored_user_content=stored_user_content,
                    correlation_id=correlation_id,
                    chat_id=chat_id,
                    owner_id=owner_id,
                )
        except Exception as exc:
            try:
                from openjarvis.agents._utility_commands import is_timeout_error

                timed_out = is_timeout_error(exc)
            except Exception:
                timed_out = False
            if timed_out:
                return _failure_reply(exc, content)
            raise

    def _handle_chat_impl(
        self,
        sender_id: str,
        content: str,
        channel_type: str,
        max_length: int,
        requester_id: str = "",
        stored_user_content: str = "",
        correlation_id: str = "",
        chat_id: str = "",
        owner_id: str = "",
    ) -> str:
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        chat_id = str(
            chat_id
            or (sender_id.rsplit(":chat:", 1)[1] if ":chat:" in sender_id else "")
        ).strip()
        correlation_id = str(correlation_id or uuid.uuid4().hex).strip()
        stored_content = stored_user_content or content
        if not self._channel_request_accepting_result(
            channel_type=channel_type,
            correlation_id=correlation_id,
        ):
            return ""
        get_or_create = getattr(self._session_store, "get_or_create", None)
        if callable(get_or_create):
            try:
                session = get_or_create(
                    sender_id,
                    channel_type,
                    requester_id=requester_id,
                    owner_id=owner_id,
                )
            except TypeError:
                session = get_or_create(sender_id, channel_type)
        else:
            session = {}
        history = session.get("conversation_history", [])
        cache_key = (
            str(sender_id or "").strip(),
            str(channel_type or "").strip(),
            owner_id,
        )
        cached_history = list(self._chat_history_cache.get(cache_key, []))
        if not history and cached_history:
            history = cached_history
        prior_messages: List[Message] = []
        for item in history:
            try:
                role = Role(item.get("role", "user"))
            except (TypeError, ValueError):
                role = Role.USER
            prior_messages.append(
                Message(role=role, content=str(item.get("content", "")))
            )
        prior_messages = prior_messages[-6:]
        try:
            from openjarvis.server.explicit_memory import memory_context_for

            memory_block = memory_context_for(requester_id, content)
        except Exception:
            logger.exception("Explicit memory context failed")
            memory_block = ""
        if memory_block:
            prior_messages = [
                Message(role=Role.SYSTEM, content=memory_block),
                *prior_messages,
            ]
        self._session_store.append_message(
            sender_id,
            channel_type,
            "user",
            stored_content,
            correlation_id=correlation_id,
            requester_id=requester_id,
            owner_id=owner_id,
        )
        cached_history.append({"role": "user", "content": str(stored_content or "")})

        try:
            get_orchestrator = getattr(self._system, "_get_orchestrator", None)
            if callable(get_orchestrator):
                from openjarvis.tools.request_context import (
                    get_execution_deadline,
                    request_context,
                )

                with request_context(
                    requester_id=requester_id,
                    chat_id=chat_id,
                    correlation_id=correlation_id,
                    owner_id=owner_id,
                    lane="interactive",
                    deadline_timeout=_OLLAMA_REQUEST_TIMEOUT_SECONDS,
                ):
                    deadline = get_execution_deadline()
                    timeout_override = (
                        max(0.0, float(deadline) - time.monotonic())
                        if deadline is not None
                        else None
                    )
                    ha_read = get_orchestrator()._try_home_assistant_read(
                        content,
                        prior_messages=prior_messages,
                        timeout_override=timeout_override,
                    )
                if isinstance(ha_read, dict) and ha_read:
                    if not self._channel_request_accepting_result(
                        channel_type=channel_type,
                        correlation_id=correlation_id,
                    ):
                        return ""
                    response_text = _normalize_channel_response(
                        ha_read.get("content", "")
                    )
                    if len(response_text) > max_length:
                        self._session_store.set_pending_response(
                            sender_id,
                            channel_type,
                            response_text,
                            requester_id=requester_id,
                            owner_id=owner_id,
                        )
                        response_text = (
                            response_text[:max_length].rsplit("\n", 1)[0]
                            + "\n... "
                            + "Send /more for the rest."
                        )
                    else:
                        self._session_store.clear_pending_response(
                            sender_id,
                            channel_type,
                            requester_id=requester_id,
                            owner_id=owner_id,
                        )
                    if not self._append_channel_assistant_if_active(
                        sender_id=sender_id,
                        channel_type=channel_type,
                        content=response_text,
                        correlation_id=correlation_id,
                        action_outcome="verified",
                        requester_id=requester_id,
                        owner_id=owner_id,
                    ):
                        return ""
                    return response_text
        except Exception:
            logger.exception("Channel HA live-read routing failed")

        # Try DeepResearchAgent first
        if self._deep_research_agent is not None:
            try:
                from openjarvis.tools.request_context import request_context

                with request_context(
                    requester_id=requester_id,
                    chat_id=chat_id,
                    correlation_id=correlation_id,
                    owner_id=owner_id,
                    lane="interactive",
                ):
                    result = self._deep_research_agent.run(
                        content,
                        timeout=_OLLAMA_REQUEST_TIMEOUT_SECONDS,
                    )
                if not self._channel_request_accepting_result(
                    channel_type=channel_type,
                    correlation_id=correlation_id,
                ):
                    return ""
                response_text = _normalize_channel_response(
                    result.content if hasattr(result, "content") else ""
                )
            except Exception as exc:
                logger.error("DeepResearch agent failed: %s", exc)
                if not self._channel_request_accepting_result(
                    channel_type=channel_type,
                    correlation_id=correlation_id,
                ):
                    return ""
                response_text = _EMPTY_RESPONSE_FALLBACK
        elif self._system is not None:
            try:
                before_tool_call = getattr(
                    self._system,
                    "before_tool_call",
                    None,
                )
                set_requester = getattr(
                    before_tool_call,
                    "set_requester",
                    None,
                )
                if callable(set_requester):
                    set_requester(requester_id)
                approval_tools = list(getattr(self._system, "tools", []) or [])
                approval_tools.extend(getattr(self._system, "mcp_tools", []) or [])
                for approval_tool in approval_tools:
                    set_tool_requester = getattr(
                        approval_tool,
                        "set_requester",
                        None,
                    )
                    if callable(set_tool_requester):
                        set_tool_requester(requester_id)
                try:
                    from openjarvis.tools.request_context import request_context

                    with request_context(
                        requester_id=requester_id,
                        chat_id=chat_id,
                        correlation_id=correlation_id,
                        owner_id=owner_id,
                        lane="interactive",
                    ):
                        result = self._system.ask(
                            content,
                            prior_messages=prior_messages,
                            timeout=_OLLAMA_REQUEST_TIMEOUT_SECONDS,
                            requester_id=requester_id,
                            chat_id=chat_id,
                            correlation_id=correlation_id,
                        )
                finally:
                    if callable(set_requester):
                        set_requester("")
                    for approval_tool in approval_tools:
                        clear_tool_requester = getattr(
                            approval_tool,
                            "set_requester",
                            None,
                        )
                        if callable(clear_tool_requester):
                            clear_tool_requester("")
                response_text = (
                    result.get("content", str(result))
                    if isinstance(result, dict)
                    else str(result or "")
                )
                response_text = _normalize_channel_response(response_text)
                if not self._channel_request_accepting_result(
                    channel_type=channel_type,
                    correlation_id=correlation_id,
                ):
                    return ""
                tool_results = (
                    result.get("tool_results", []) if isinstance(result, dict) else []
                )
                if self._is_deterministic_ha_outcome(result):
                    # Produced and verified by the deterministic router (it
                    # states verified / approval needed / denied / timeout /
                    # unavailable / mismatch itself); a model cannot set it.
                    pass
                else:
                    approval_notice = self._pending_approval_notice(
                        tool_results,
                        content,
                        self._approval_store,
                        requester_id=requester_id,
                        chat_id=chat_id,
                    )
                    if approval_notice:
                        response_text = approval_notice
                    elif not self._general_ha_tool_results_verified(tool_results):
                        response_text = "לא הצלחתי לאמת את תוצאת הפעולה או המכשיר כרגע."
                    elif self._claims_unverified_device_action(
                        content, response_text, tool_results
                    ):
                        response_text = self._no_device_action_notice(content)
                # No model-callable memory write exists on the channel, so a
                # "saved/I'll remember" claim here can never be true.
                try:
                    from openjarvis.server.explicit_memory import (
                        guard_false_memory_claim,
                    )

                    response_text = guard_false_memory_claim(
                        content, response_text, stored_this_turn=False
                    )
                except Exception:
                    logger.exception("Memory claim guard failed")
            except Exception as exc:
                logger.exception("Error in JarvisSystem.ask()")
                if not self._channel_request_accepting_result(
                    channel_type=channel_type,
                    correlation_id=correlation_id,
                ):
                    return ""
                error_msg = _failure_reply(exc, content)
                if not self._append_channel_assistant_if_active(
                    sender_id=sender_id,
                    channel_type=channel_type,
                    content=error_msg,
                    correlation_id=correlation_id,
                    action_outcome="failed",
                    requester_id=requester_id,
                    owner_id=owner_id,
                ):
                    return ""
                return error_msg
        else:
            if not self._channel_request_accepting_result(
                channel_type=channel_type,
                correlation_id=correlation_id,
            ):
                return ""
            error_msg = _EMPTY_RESPONSE_FALLBACK
            if not self._append_channel_assistant_if_active(
                sender_id=sender_id,
                channel_type=channel_type,
                content=error_msg,
                correlation_id=correlation_id,
                action_outcome="failed",
                requester_id=requester_id,
                owner_id=owner_id,
            ):
                return ""
            return error_msg

        if not self._channel_request_accepting_result(
            channel_type=channel_type,
            correlation_id=correlation_id,
        ):
            return ""

        # Format and possibly truncate
        formatted = self._format_response(
            sender_id,
            channel_type,
            response_text,
            max_length,
            requester_id=requester_id,
            owner_id=owner_id,
        )
        if not self._append_channel_assistant_if_active(
            sender_id=sender_id,
            channel_type=channel_type,
            content=response_text,
            correlation_id=correlation_id,
            action_outcome="responded",
            requester_id=requester_id,
            owner_id=owner_id,
        ):
            return ""
        cached_history.append(
            {"role": "assistant", "content": str(response_text or "")}
        )
        self._bounded_cache_put(
            self._chat_history_cache,
            cache_key,
            cached_history,
        )
        return formatted

    def _format_response(
        self,
        sender_id: str,
        channel_type: str,
        response: str,
        max_length: int,
        *,
        requester_id: str = "",
        owner_id: str = "",
    ) -> str:
        if len(response) <= max_length:
            return response
        # Truncate and store full response for /more retrieval
        truncation_notice = "\n\n... (reply /more for full response)"
        cut_at = max_length - len(truncation_notice)
        truncated = response[:cut_at] + truncation_notice
        self._session_store.set_pending_response(
            sender_id,
            channel_type,
            response,
            requester_id=requester_id,
            owner_id=owner_id,
        )
        return truncated

    # --------------------------------------------------------------
    # Notifications
    # --------------------------------------------------------------

    def _bounded_cache_put(
        self,
        cache: Dict[Any, Any],
        key: Any,
        value: Any,
    ) -> None:
        cache[key] = value
        while len(cache) > self._cache_max_entries:
            try:
                oldest = next(iter(cache))
            except StopIteration:
                break
            cache.pop(oldest, None)

    def _prune_notification_timestamps(self, now: float) -> None:
        cutoff = now - self._notification_timestamp_ttl_seconds
        stale = [
            key
            for key, timestamp in self._notification_timestamps.items()
            if float(timestamp) < cutoff
        ]
        for key in stale:
            self._notification_timestamps.pop(key, None)

    def _subscribe_notifications(self) -> None:
        if self._notifications_subscribed:
            return
        for event_type in _NOTIFICATION_EVENTS:
            self._bus.subscribe(event_type, self._on_notification_event)
        self._notifications_subscribed = True

    def _unsubscribe_notifications(self) -> None:
        if not self._notifications_subscribed:
            return
        for event_type in _NOTIFICATION_EVENTS:
            self._bus.unsubscribe(event_type, self._on_notification_event)
        self._notifications_subscribed = False

    def _on_notification_event(self, event) -> None:  # noqa: ANN001
        data = event.data or {}
        canonical = json.dumps(
            data,
            sort_keys=True,
            ensure_ascii=False,
            default=str,
        )
        event_key = hashlib.sha256(
            f"{event.event_type}:{canonical}".encode("utf-8")
        ).hexdigest()
        now = time.time()

        message = self._format_notification(event)
        if not message:
            return

        event_requester = str(
            data.get("requester_id")
            or data.get("requester")
            or data.get("namespace")
            or ""
        ).strip()
        event_owner = str(
            data.get("owner_id") or data.get("process_owner_id") or ""
        ).strip()
        event_chat_id = str(
            data.get("chat_id")
            or data.get("conversation_id")
            or data.get("chat_identifier")
            or ""
        ).strip()
        event_process_id = str(data.get("process_id") or "").strip()
        if not event_process_id:
            process_owner = str(
                data.get("process_owner_id") or data.get("process") or ""
            ).strip()
            if process_owner.lower().startswith("process:"):
                event_process_id = process_owner

        targets = self._session_store.get_notification_targets()
        delivered_any = False
        for target in targets:
            pref_channel = target["preferred_notification_channel"]
            sender_id = target["sender_id"]
            target_requester = str(target.get("requester_id") or "").strip()
            target_owner = str(target.get("owner_id") or "").strip()
            if event_requester:
                if not target_requester or target_requester != event_requester:
                    continue
            elif event_owner:
                if not target_owner or target_owner != event_owner:
                    continue
            elif event_process_id:
                if not target_requester:
                    continue
                if target_requester != event_process_id:
                    continue
            else:
                # Never broadcast an identity-less event to a personal
                # notification target.
                continue
            recipient = (
                self._notification_recipients.get(sender_id)
                or target.get("notification_recipient")
                or sender_id
            )
            if pref_channel == "telegram":
                recipient = _normalize_telegram_chat_key(recipient)
            if (
                pref_channel == "telegram"
                and str(recipient).startswith("telegram:user:")
                and ":chat:" in str(recipient)
            ):
                recipient = str(recipient).rsplit(":chat:", 1)[1]
            if event_chat_id:
                target_chat_id = ""
                if ":chat:" in sender_id:
                    target_chat_id = sender_id.rsplit(":chat:", 1)[1]
                if target_chat_id and event_chat_id != target_chat_id:
                    continue
                if recipient != event_chat_id and not target_chat_id:
                    continue
            throttle_key = f"{event_key}:{pref_channel}:{recipient}"
            with self._notification_lock:
                self._prune_notification_timestamps(now)
                last = self._notification_timestamps.get(throttle_key, 0)
                if now - last < 300:
                    continue

            dedup_key = hashlib.sha256(
                f"{event_key}:{pref_channel}:{recipient}".encode("utf-8")
            ).hexdigest()
            if not self._session_store.queue_notification(
                dedup_key,
                pref_channel,
                recipient,
                message,
                requester_id=target_requester,
                owner_id=target_owner,
                process_id=event_process_id,
            ):
                continue
            self._drain_notification_queue()
            status = self._session_store.get_notification_status(dedup_key)
            if status and status.get("status") == "sent":
                delivered_any = True
                with self._notification_lock:
                    self._bounded_cache_put(
                        self._notification_timestamps,
                        throttle_key,
                        now,
                    )
        if delivered_any:
            logger.info("Delivered one or more notification recipients")

    def _format_notification(  # noqa: ANN201
        self,
        event,  # noqa: ANN001
    ) -> Optional[str]:
        data = event.data or {}
        name = data.get("agent_name", data.get("name", "unknown"))

        if event.event_type == EventType.AGENT_TICK_END:
            summary = data.get("summary", data.get("result", ""))
            return f"Agent '{name}' finished: {summary}" if summary else None
        if event.event_type == EventType.AGENT_TICK_ERROR:
            error = data.get("error", "unknown error")
            return f"Agent '{name}' error: {error}"
        if event.event_type == EventType.AGENT_BUDGET_EXCEEDED:
            return f"Agent '{name}' hit budget limit."
        if event.event_type == EventType.SCHEDULER_TASK_END:
            if data.get("success", True):
                return f"Scheduled task '{name}' completed."
            error = data.get("error", "unknown error")
            return f"Scheduled task '{name}' failed: {error}"
        return None

    def _send_notification(
        self,
        channel_type: str,
        sender_id: str,
        message: str,
        *,
        dedup_key: str = "",
        requester_id: str = "",
        chat_id: str = "",
        owner_id: str = "",
        process_id: str = "",
    ) -> bool:
        try:
            if channel_type == "telegram":
                sender_id = _normalize_telegram_chat_key(sender_id)
                chat_id = _normalize_telegram_chat_key(chat_id)
            channel_type = str(channel_type or "").strip()
            sender_id = str(sender_id or "").strip()
            requester_id = str(requester_id or "").strip()
            owner_id = str(owner_id or "").strip()
            process_id = str(process_id or "").strip()
            if (
                process_id
                and process_id.startswith("process:")
                and process_id != f"process:{os.getpid()}"
            ):
                raise RuntimeError("Notification belongs to a stale process lifetime")
            try:
                from openjarvis.tools.request_context import (
                    is_shared_personal_principal,
                )

                if requester_id and is_shared_personal_principal(requester_id):
                    raise RuntimeError(
                        "Shared or synthetic principals cannot receive notifications"
                    )
                if owner_id and is_shared_personal_principal(owner_id):
                    raise RuntimeError(
                        "Shared or synthetic owners cannot receive notifications"
                    )
            except RuntimeError:
                raise
            except Exception:
                if requester_id.startswith("rest:key:"):
                    raise RuntimeError(
                        "Shared or synthetic principals cannot receive notifications"
                    )
            if not requester_id and not owner_id and not process_id:
                raise RuntimeError(
                    "Notification is missing requester/owner/process ownership"
                )
            if channel_type == "telegram" and not requester_id:
                raise RuntimeError(
                    "Personal Telegram notification requires requester ownership"
                )
            if dedup_key and not self._notification_ownership_ok(
                dedup_key,
                channel_type,
                sender_id,
                requester_id=requester_id,
                chat_id=chat_id,
                owner_id=owner_id,
                process_id=process_id,
            ):
                raise RuntimeError(
                    "Notification recipient/requester/process ownership changed"
                )
            delivered = self.send_to(
                channel_type,
                sender_id,
                message,
                requester_id=requester_id,
                chat_id=chat_id,
                owner_id=owner_id,
                process_id=process_id,
                correlation_id=(
                    _recovery_correlation_id(dedup_key)
                    or _long_request_correlation_id(dedup_key)
                ),
                notification_dedup_key=dedup_key,
            )
            if not delivered:
                if getattr(self._send_verdict, "state", "") == "delivery_unknown":
                    # The channel may already have delivered it: a retry could
                    # post it twice, so the queue gives up on this row.
                    logger.warning(
                        "Notification delivery outcome unknown; not retrying "
                        "channel=%s recipient=*%s",
                        channel_type,
                        sender_id[-4:],
                    )
                    if dedup_key:
                        self._session_store.mark_notification_unknown(
                            dedup_key,
                            error="Delivery outcome unknown; not retried",
                        )
                    return False
                logger.warning(
                    "Failed to deliver notification to channel=%s recipient=*%s",
                    channel_type,
                    sender_id[-4:],
                )
                if dedup_key:
                    self._session_store.mark_notification_status(
                        dedup_key,
                        "failed",
                        error="Channel delivery returned false",
                        retry_delay_seconds=30,
                    )
                return False
            if dedup_key:
                self._session_store.mark_notification_status(
                    dedup_key,
                    "sent",
                )
                if dedup_key.startswith(_RECOVERY_DEDUP_PREFIX):
                    self._note_recovery_notice(dedup_key, "notice_sent")
            return True
        except Exception:
            logger.exception("Failed to send notification to %s", channel_type)
            if dedup_key:
                self._session_store.mark_notification_status(
                    dedup_key,
                    "failed",
                    error="Notification send raised an exception",
                    retry_delay_seconds=30,
                )
            return False

    def _notification_recipient_is_persisted(
        self,
        channel_type: str,
        recipient: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
        process_id: str = "",
        chat_id: str = "",
    ) -> bool:
        """Revalidate a queued recipient against the persisted owner/session.

        This check is intentionally separate from delivery: retries must not
        reuse a recipient that changed ownership or disappeared after the
        original event was accepted.
        """
        channel_type = str(channel_type or "").strip()
        recipient = str(recipient or "").strip()
        if channel_type == "telegram":
            recipient = _normalize_telegram_chat_key(recipient)
            chat_id = _normalize_telegram_chat_key(chat_id)
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip()
        process_id = str(process_id or "").strip()
        chat_id = str(chat_id or "").strip()
        if not channel_type or not recipient:
            return False
        if (
            process_id
            and process_id.startswith("process:")
            and process_id != f"process:{os.getpid()}"
        ):
            return False

        if requester_id:
            if requester_id.startswith("rest:key:"):
                if channel_type != "telegram":
                    return False
            try:
                targets = self._session_store.get_notification_targets()
            except Exception:
                targets = []
            for target in targets:
                if str(target.get("channel_type") or "").strip() != channel_type:
                    continue
                if (
                    str(target.get("preferred_notification_channel") or "").strip()
                    != channel_type
                ):
                    continue
                target_requester = str(target.get("requester_id") or "").strip()
                if target_requester != requester_id:
                    continue
                if owner_id:
                    target_owner = str(target.get("owner_id") or "").strip()
                    if not target_owner or target_owner != owner_id:
                        continue
                target_recipient = str(
                    target.get("notification_recipient")
                    or target.get("sender_id")
                    or ""
                ).strip()
                if chat_id:
                    sender_key = str(target.get("sender_id") or "").strip()
                    target_chat = (
                        sender_key.rsplit(":chat:", 1)[1]
                        if ":chat:" in sender_key
                        else ""
                    )
                    if target_chat and target_chat != chat_id:
                        continue
                    if not target_chat and target_recipient != chat_id:
                        continue
                if target_recipient == recipient:
                    return True
            return False

        if owner_id:
            try:
                targets = self._session_store.get_notification_targets()
            except Exception:
                targets = []
            for target in targets:
                if str(target.get("channel_type") or "").strip() != channel_type:
                    continue
                if (
                    str(target.get("preferred_notification_channel") or "").strip()
                    != channel_type
                ):
                    continue
                target_owner = str(target.get("owner_id") or "").strip()
                if target_owner != owner_id:
                    continue
                target_recipient = str(
                    target.get("notification_recipient")
                    or target.get("sender_id")
                    or ""
                ).strip()
                if chat_id:
                    sender_key = str(target.get("sender_id") or "").strip()
                    target_chat = (
                        sender_key.rsplit(":chat:", 1)[1]
                        if ":chat:" in sender_key
                        else ""
                    )
                    if target_chat and target_chat != chat_id:
                        continue
                    if not target_chat and target_recipient != chat_id:
                        continue
                if target_recipient == recipient:
                    return True
            return False

        if not process_id:
            return False
        if (
            process_id
            and process_id.startswith("process:")
            and process_id != f"process:{os.getpid()}"
        ):
            return False
        try:
            targets = self._session_store.get_notification_targets()
        except Exception:
            targets = []
        for target in targets:
            if str(target.get("channel_type") or "").strip() != channel_type:
                continue
            target_recipient = str(
                target.get("notification_recipient") or target.get("sender_id") or ""
            ).strip()
            if target_recipient == recipient:
                target_requester = str(target.get("requester_id") or "").strip()
                if target_requester == process_id:
                    return True
        return False

    def _schedule_notification_retry(self, delay_seconds: int = 30) -> None:
        """Schedule a bounded in-process notification retry."""
        with self._notification_lock:
            timer = self._notification_retry_timer
            if timer is not None and timer.is_alive():
                return

        timer = threading.Timer(
            max(1, min(300, int(delay_seconds))),
            self._retry_notification_timer,
        )
        timer.daemon = True
        with self._notification_lock:
            self._notification_retry_timer = timer
        timer.start()

    def _retry_notification_timer(self) -> None:
        with self._notification_lock:
            self._notification_retry_timer = None
        self._drain_notification_queue()

    def _drain_notification_queue(self) -> None:
        """Drain persisted pending notifications, one drain at a time.

        Concurrent callers (startup, the retry timer, new events) coalesce: a
        caller that finds a drain running only requests one more pass, so the
        same row is never sent by two threads at once.
        """
        while True:
            self._drain_again = True  # set BEFORE trying: a miss is then re-run
            if not self._drain_lock.acquire(blocking=False):
                return
            try:
                self._drain_again = False
                self._drain_notification_queue_once()
            finally:
                self._drain_lock.release()
            if not self._drain_again:
                return

    def _drain_notification_queue_once(self) -> None:
        if self._closing:
            return
        try:
            self._session_store.prune_notification_deliveries(older_than_days=30)
            pending = self._session_store.get_pending_notifications(limit=100)
        except sqlite3.ProgrammingError as exc:
            if self._closing or "closed database" in str(exc).lower():
                return
            logger.exception("Unable to read notification delivery queue")
            return
        except Exception:
            logger.exception("Unable to read notification delivery queue")
            return
        retry_needed = False
        for item in pending:
            dedup_key = str(item.get("dedup_key") or "")
            channel_type = str(item.get("channel_type") or "")
            recipient = str(item.get("recipient") or "")
            requester_id = str(item.get("requester_id") or "")
            owner_id = str(item.get("owner_id") or "")
            process_id = str(item.get("process_id") or "")
            message = str(item.get("message") or "")
            if channel_type == "telegram":
                recipient = _normalize_telegram_chat_key(recipient)
            if not dedup_key or not channel_type or not recipient or not message:
                continue
            if not requester_id and not owner_id and not process_id:
                self._session_store.mark_notification_status(
                    dedup_key,
                    "failed",
                    error="Notification row missing requester/owner/process ownership",
                    retry_delay_seconds=30,
                )
                continue
            if channel_type == "telegram" and not requester_id:
                self._session_store.mark_notification_status(
                    dedup_key,
                    "failed",
                    error="Telegram notification missing requester ownership",
                    retry_delay_seconds=30,
                )
                continue
            if (
                process_id
                and process_id.startswith("process:")
                and process_id != f"process:{os.getpid()}"
            ):
                self._ledger_call(
                    "mark_stale_notification_failed",
                    dedup_key,
                    error="Notification row belongs to a stale process",
                    retry_delay_seconds=30,
                )
                continue
            if not self._notification_ownership_ok(
                dedup_key,
                channel_type,
                recipient,
                requester_id=requester_id,
                owner_id=owner_id,
                process_id=process_id,
                chat_id=recipient if channel_type == "telegram" else "",
            ):
                self._session_store.mark_notification_status(
                    dedup_key,
                    "failed",
                    error=(
                        "Notification recipient ownership changed or "
                        "no longer persisted"
                    ),
                    retry_delay_seconds=30,
                )
                continue
            current_process_id = f"process:{os.getpid()}"
            claim = getattr(
                self._session_store,
                "claim_notification",
                None,
            )
            if callable(claim):
                try:
                    claimed = claim(
                        dedup_key,
                        current_process_id,
                        requester_id=requester_id,
                        owner_id=owner_id,
                        recipient=recipient,
                    )
                except Exception:
                    logger.exception("Unable to claim notification for delivery")
                    claimed = False
                if not claimed:
                    continue
            if self._send_notification(
                channel_type,
                recipient,
                message,
                dedup_key=dedup_key,
                requester_id=requester_id,
                chat_id=recipient if channel_type == "telegram" else "",
                owner_id=owner_id,
                process_id=process_id,
            ):
                continue
            status = self._session_store.get_notification_status(dedup_key)
            if (
                status
                and status.get("status") == "failed"
                and int(status.get("attempts") or 0) < 3
            ):
                retry_needed = True
        if retry_needed:
            self._schedule_notification_retry(30)

    # --------------------------------------------------------------
    # Crash / restart recovery for Telegram replies
    #
    # Never replays an inbound message (it may already have had side
    # effects).  The user is told to resend, or -- when the reply was
    # already generated and stored -- receives that stored reply exactly once.
    # --------------------------------------------------------------

    def _notification_ownership_ok(
        self,
        dedup_key: str,
        channel_type: str,
        recipient: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
        process_id: str = "",
        chat_id: str = "",
    ) -> bool:
        """Revalidate a queued notification's recipient before it is sent.

        An ordinary notification must still match a persisted notification
        target.  A restart notice has none (the user never configured one); it
        is anchored to the delivery-ledger row of the update it answers.
        """
        if str(dedup_key or "").startswith(_RECOVERY_DEDUP_PREFIX):
            return self._recovery_notice_is_authorized(
                dedup_key,
                channel_type,
                recipient,
                requester_id=requester_id,
                owner_id=owner_id,
                chat_id=chat_id,
            )
        if str(dedup_key or "").startswith(
            (
                _LONG_REQUEST_PROGRESS_DEDUP_PREFIX,
                _LONG_REQUEST_RESULT_DEDUP_PREFIX,
            )
        ):
            return self._long_request_notice_is_authorized(
                dedup_key,
                channel_type,
                recipient,
                requester_id=requester_id,
                owner_id=owner_id,
                chat_id=chat_id,
            )
        return self._notification_recipient_is_persisted(
            channel_type,
            recipient,
            requester_id=requester_id,
            owner_id=owner_id,
            process_id=process_id,
            chat_id=chat_id,
        )

    def _long_request_notice_is_authorized(
        self,
        dedup_key: str,
        channel_type: str,
        recipient: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
        chat_id: str = "",
    ) -> bool:
        """A Telegram long-request notice may target only its original job."""
        if channel_type != "telegram":
            return False
        dedup_key = str(dedup_key or "")
        if dedup_key.startswith(_LONG_REQUEST_PROGRESS_DEDUP_PREFIX):
            prefix = _LONG_REQUEST_PROGRESS_DEDUP_PREFIX
            allowed_states = {"processing"}
        elif dedup_key.startswith(_LONG_REQUEST_RESULT_DEDUP_PREFIX):
            prefix = _LONG_REQUEST_RESULT_DEDUP_PREFIX
            allowed_states = {
                "reply_generated",
                "delivery_failed",
            }
        else:
            return False
        correlation_id = dedup_key[len(prefix) :].strip()
        row = self._ledger_call(
            "get_delivery_routing",
            "telegram",
            correlation_id=correlation_id,
        )
        if not isinstance(row, dict):
            return False
        if str(row.get("state") or "") not in allowed_states:
            return False
        if (
            str(row.get("state") or "") == "delivery_failed"
            and str(row.get("recovery_action") or "")
            in {"long_result_send_attempted", "notice_queued", "notice_sent"}
        ):
            return False
        notification_status = self._ledger_call(
            "get_notification_status",
            dedup_key,
        )
        if (
            isinstance(notification_status, dict)
            and int(notification_status.get("send_attempted") or 0) == 1
        ):
            return False
        target = _normalize_telegram_chat_key(recipient)
        if not target or str(row.get("chat_id") or "") != target:
            return False
        if chat_id and _normalize_telegram_chat_key(chat_id) != target:
            return False
        row_requester = str(row.get("requester_id") or "").strip()
        row_owner = str(row.get("owner_id") or "").strip() or row_requester
        if row_requester and str(requester_id or "").strip() != row_requester:
            return False
        if row_owner and str(owner_id or "").strip() != row_owner:
            return False
        return True

    def _recovery_notice_is_authorized(
        self,
        dedup_key: str,
        channel_type: str,
        recipient: str,
        *,
        requester_id: str = "",
        owner_id: str = "",
        chat_id: str = "",
    ) -> bool:
        """A restart notice may go only to the chat/requester that sent the update."""
        if channel_type != "telegram":
            return False
        key = str(dedup_key)[len(_RECOVERY_DEDUP_PREFIX) :].strip()
        row = self._ledger_call("get_delivery_routing", "telegram", update_id=key)
        if not isinstance(row, dict):
            return False
        if row.get("state") not in ("interrupted", "delivery_failed"):
            return False
        if row.get("recovery_action") not in ("notice_pending", "notice_queued"):
            return False
        target = _normalize_telegram_chat_key(recipient)
        if not target or str(row.get("chat_id") or "") != target:
            return False
        if chat_id and _normalize_telegram_chat_key(chat_id) != target:
            return False
        requester = str(requester_id or "").strip()
        owner = str(owner_id or "").strip() or requester
        if not requester or str(row.get("requester_id") or "") != requester:
            return False
        if str(row.get("owner_id") or "") != owner:
            return False
        return self.is_telegram_recipient_allowed(
            target,
            requester_id=requester,
            chat_id=target,
            owner_id=owner,
        )

    def _note_recovery_notice(self, dedup_key: str, action: str) -> None:
        """Record on the ledger row what happened to its restart notice."""
        key = str(dedup_key)[len(_RECOVERY_DEDUP_PREFIX) :].strip()
        row = self._ledger_call("get_delivery_routing", "telegram", update_id=key)
        if isinstance(row, dict):
            self._ledger_call(
                "mark_delivery_recovery",
                "telegram",
                row.get("correlation_id"),
                action,
            )

    def _queue_recovery_notice(self, row: Dict[str, Any]) -> bool:
        """Queue ONE restart notice for an interrupted update (deduplicated).

        Returns ``True`` only when this call created the queue entry.  The
        notice goes through the existing notification queue, so its attempts
        are bounded (``_MAX_NOTIFICATION_ATTEMPTS``) and it survives restarts.
        """
        cid = str(row.get("correlation_id") or "")
        update_key = str(row.get("update_id") or "").strip() or cid
        chat_id = _normalize_telegram_chat_key(str(row.get("chat_id") or ""))
        requester_id = str(row.get("requester_id") or "").strip()
        owner_id = str(row.get("owner_id") or "").strip() or requester_id
        if not update_key or not chat_id or not requester_id:
            self._ledger_call(
                "mark_delivery_recovery", "telegram", cid, "notice_refused"
            )
            return False
        dedup_key = f"{_RECOVERY_DEDUP_PREFIX}{update_key}"
        queued = self._ledger_call(
            "queue_notification",
            dedup_key,
            "telegram",
            chat_id,
            _RECOVERY_NOTICE,
            requester_id=requester_id,
            owner_id=owner_id,
        )
        if not queued:
            existing = self._ledger_call("get_notification_status", dedup_key)
            action = "notice_queued" if existing else "notice_refused"
            self._ledger_call("mark_delivery_recovery", "telegram", cid, action)
            return False
        self._ledger_call("mark_delivery_recovery", "telegram", cid, "notice_queued")
        return True

    def _recover_reply_generated(self, row: Dict[str, Any], *, may_send: bool) -> str:
        """Resolve a row that crashed between 'reply generated' and 'send'.

        Returns ``resent`` (stored reply delivered once), ``resend_unknown``
        (the single resend was ambiguous: never repeated), ``resend_failed``
        (the resend was definitely not accepted: a restart notice is due),
        ``needs_notice`` (nothing was sent; a restart notice is due) or
        ``skipped`` (another writer owns the row).
        """
        cid = str(row.get("correlation_id") or "")
        chat_id = _normalize_telegram_chat_key(str(row.get("chat_id") or ""))
        requester_id = str(row.get("requester_id") or "").strip()
        owner_id = str(row.get("owner_id") or "").strip() or requester_id
        text = self._ledger_call(
            "get_assistant_reply",
            str(row.get("session_key") or ""),
            "telegram",
            cid,
            requester_id=requester_id,
            owner_id=owner_id,
        )
        if may_send and chat_id and isinstance(text, str) and text.strip():
            # Claim the single resend first (compare-and-swap).  If recovery is
            # itself interrupted from here on, the next start sees
            # ``send_attempted`` and records ``delivery_unknown``: no second send.
            claimed = self._ledger_call(
                "advance_delivery",
                "telegram",
                cid,
                "send_attempted",
                expected_from="reply_generated",
                recovery_action="reply_resend",
            )
            if not claimed:
                return "skipped"
            sent = self.send_to(
                "telegram",
                chat_id,
                _normalize_channel_response(text),
                conversation_id=str(row.get("reply_to_message_id") or ""),
                requester_id=requester_id,
                chat_id=chat_id,
                correlation_id=cid,
                owner_id=owner_id,
            )
            if sent:
                return "resent"
            current = self._ledger_call(
                "get_delivery_routing", "telegram", correlation_id=cid
            )
            if isinstance(current, dict) and current.get("state") == "delivery_failed":
                # Definitely not delivered: fall back to asking the user to resend.
                self._ledger_call(
                    "mark_delivery_recovery", "telegram", cid, "notice_pending"
                )
                return "resend_failed"
            return "resend_unknown"
        reason = (
            "reply_not_retrievable"
            if not (isinstance(text, str) and text.strip())
            else "recovery_budget_exhausted"
        )
        interrupted = self._ledger_call(
            "advance_delivery",
            "telegram",
            cid,
            "interrupted",
            expected_from="reply_generated",
            reason=reason,
            recovery_action="notice_pending",
        )
        return "needs_notice" if interrupted else "skipped"

    def recover_interrupted(
        self,
        *,
        stale_after_seconds: float = _RECOVERY_STALE_AFTER_SECONDS,
        include_current_boot: bool = False,
    ) -> Dict[str, int]:
        """Reconcile Telegram updates a crashed/restarted process left unfinished.

        Works on delivery-ledger rows that are non-terminal, at least
        ``stale_after_seconds`` old and written by a different process lifetime
        (``include_current_boot`` lifts that last condition; use it only when no
        handler can be in flight).  It never replays an inbound message:

        * ``received``/``processing`` -> ``interrupted`` and ONE short Hebrew +
          English "I restarted before answering, please resend" notice queued
          through the existing notification queue (dedup key from the update
          id, attempts bounded by the queue).
        * ``reply_generated`` (no send attempted) -> the stored assistant reply
          is looked up in the session history by correlation id and sent once;
          if it is not retrievable (or the time/row budget is spent) the row is
          marked ``interrupted`` and a notice is queued instead.  A definite
          failure of that single resend also falls back to the notice.
        * ``send_attempted`` (no final state) -> ``delivery_unknown``; NEVER
          resent; one WARNING per row with its correlation id.

        Idempotent: a second run finds nothing to do.  Returns counters.
        """
        summary: Dict[str, int] = {
            "interrupted": 0,
            "notices_queued": 0,
            "resent": 0,
            "delivery_unknown": 0,
            "deferred": 0,
        }
        if "telegram" not in self._channels:
            return summary
        claim = getattr(self._session_store, "claim_orphaned_deliveries", None)
        if not callable(claim):
            return summary
        claimed = claim(
            "telegram",
            stale_after_seconds=stale_after_seconds,
            include_current_boot=include_current_boot,
            limit=_RECOVERY_MAX_ROWS,
        )
        if not isinstance(claimed, dict):
            return summary
        summary["deferred"] = int(claimed.get("deferred") or 0)

        def _warn_unknown(item: Dict[str, Any], why: str) -> None:
            logger.warning(
                "telegram_event stage=recovery_delivery_unknown cid=%s "
                "update_id=%s chat=%s accepted_chunks=%s total_chunks=%s "
                "action=no_auto_resend why=%s",
                item.get("correlation_id"),
                item.get("update_id"),
                item.get("chat_ref"),
                item.get("accepted_chunks"),
                item.get("total_chunks"),
                why,
            )

        for item in claimed.get("unknown", []):
            summary["delivery_unknown"] += 1
            _warn_unknown(item, "crash_during_send")

        notice_rows: List[Dict[str, Any]] = [
            *claimed.get("interrupted", []),
            *claimed.get("notice_pending", []),
        ]
        summary["interrupted"] = len(claimed.get("interrupted", []))
        started = time.monotonic()
        resends = 0
        for item in claimed.get("reply_generated", []):
            may_send = (
                resends < _RECOVERY_MAX_RESENDS
                and time.monotonic() - started < _RECOVERY_SEND_BUDGET_SECONDS
            )
            result = self._recover_reply_generated(item, may_send=may_send)
            if result == "resent":
                resends += 1
                summary["resent"] += 1
            elif result in ("needs_notice", "resend_failed"):
                if result == "resend_failed":
                    resends += 1  # a request really went out
                summary["interrupted"] += 1
                notice_rows.append(item)
            elif result == "resend_unknown":
                resends += 1
                summary["delivery_unknown"] += 1
                _warn_unknown(item, "recovery_resend_ambiguous")
        for item in notice_rows:
            if self._queue_recovery_notice(item):
                summary["notices_queued"] += 1
        if any(
            summary[key]
            for key in ("interrupted", "resent", "delivery_unknown", "notices_queued")
        ):
            logger.info(
                "telegram_event stage=recovery interrupted=%d notices_queued=%d "
                "resent=%d delivery_unknown=%d deferred=%d",
                summary["interrupted"],
                summary["notices_queued"],
                summary["resent"],
                summary["delivery_unknown"],
                summary["deferred"],
            )
        return summary

    def _recover_at_startup(self) -> None:
        """Run recovery once at connect time; it must never break or block startup."""
        try:
            summary = self.recover_interrupted()
            if summary.get("deferred"):
                # Rows too fresh to judge (a restart right after the crash):
                # look once more when they will have aged past the threshold.
                self._schedule_recovery_followup()
        except Exception:
            logger.exception("Telegram delivery recovery failed")

    def _schedule_recovery_followup(self) -> None:
        """One-shot second recovery pass after the staleness threshold."""
        with self._notification_lock:
            timer = self._recovery_timer
            if timer is not None and timer.is_alive():
                return
            timer = threading.Timer(
                _RECOVERY_STALE_AFTER_SECONDS + 1.0,
                self._recovery_followup,
            )
            timer.daemon = True
            self._recovery_timer = timer
        timer.start()

    def _recovery_followup(self) -> None:
        with self._notification_lock:
            self._recovery_timer = None
        try:
            self.recover_interrupted()
            self._drain_notification_queue()
        except Exception:
            logger.exception("Telegram delivery recovery follow-up failed")

    def delivery_diagnostics(self) -> Dict[str, Any]:
        """Secret-free snapshot for a status route: ledger counts + polling health."""
        snapshot: Dict[str, Any] = {"ledger": {}, "channels": {}}
        counts = self._ledger_call("delivery_counts", "telegram")
        if isinstance(counts, dict):
            snapshot["ledger"] = {
                "counts": counts,
                "unresolved": sum(
                    int(counts.get(state, 0))
                    for state in (
                        "received",
                        "processing",
                        "reply_generated",
                        "send_attempted",
                    )
                ),
            }
        for name, ch in self._channels.items():
            diagnostics = getattr(type(ch), "diagnostics", None)
            if not callable(diagnostics):
                continue
            try:
                snapshot["channels"][name] = ch.diagnostics()  # type: ignore[attr-defined]
            except Exception:
                logger.debug("Channel diagnostics unavailable", exc_info=True)
        return snapshot
