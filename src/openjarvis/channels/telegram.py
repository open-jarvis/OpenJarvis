"""TelegramChannel — native Telegram Bot API adapter."""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import re
import socket
import threading
import time
import traceback
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from openjarvis.channels._stubs import (
    BaseChannel,
    ChannelHandler,
    ChannelMessage,
    ChannelStatus,
)
from openjarvis.core.events import EventBus, EventType
from openjarvis.core.registry import ChannelRegistry

logger = logging.getLogger(__name__)

# -- delivery tuning -----------------------------------------------------------
# Telegram rejects messages above 4096 characters.  Length is budgeted in
# UTF-16 code units, which is never smaller than the character count, so a
# chunk is safe whichever way the Bot API counts astral characters (emoji).
_TELEGRAM_MAX_LEN = 4096
# Connect-phase transport failures get this many retries after the first
# attempt, with the backoff below.  A 5xx response is ambiguous: Telegram may
# already have processed the request, so it is NEVER retried.  A timeout/reset
# after the request may have been written is also ambiguous and never
# blindly re-posted (see SendOutcome).
_MAX_TRANSIENT_RETRIES = 2
_TRANSIENT_BACKOFF_SECONDS = (0.5, 1.0)
# 429 responses are retried at most this many times, and only when Telegram's
# retry_after is short enough to wait for inline; a longer flood wait is
# reported to the caller as a failure instead of blocking a handler thread.
_MAX_RATE_LIMIT_RETRIES = 2
_MAX_INLINE_RETRY_AFTER_SECONDS = 10.0
# Bound on remembered update ids (FIFO eviction, oldest first).
_MAX_TRACKED_UPDATE_IDS = 10000
# getUpdates failures (409 Conflict, network errors) are retried by
# python-telegram-bot's network loop with exponential backoff
# 1s, 1.5s, 2.25s, ... capped at 30s (``min(30, 1.5 * previous)``), so a
# persistent 409 costs at most two requests a minute -- never a tight loop.  The
# adapter adds no restart logic of its own; it only observes the errors.  After
# this many Conflicts in a row one ERROR line is logged for the streak.
_POLL_BACKOFF_CAP_SECONDS = 30.0
_CONFLICT_ESCALATION_STREAK = 5

_NON_TEXT_REPLY = (
    "אני תומך כרגע בהודעות טקסט בלבד. אפשר לכתוב לי את הבקשה בטקסט.\n"
    "I can only handle text messages right now - please type your request."
)
# Message attributes that denote real user content (as opposed to service
# messages such as "user joined" or "pinned message").
_NON_TEXT_CONTENT_KINDS = (
    "voice",
    "audio",
    "video_note",
    "video",
    "photo",
    "document",
    "sticker",
    "animation",
    "location",
    "venue",
    "contact",
    "poll",
    "dice",
)


# -- secret redaction ----------------------------------------------------------
# Telegram embeds the bot token in every API URL
# (``https://api.telegram.org/bot<TOKEN>/method``) and some library
# exceptions (python-telegram-bot's InvalidToken) quote it.  Nothing that
# reaches a log record may carry it.
_BOT_URL_TOKEN_RE = re.compile(r"(/(?:file/)?bot)[^/\s\"'?#]+")
_BOT_TOKEN_RE = re.compile(r"\b\d{5,}:[A-Za-z0-9_-]{20,}")
_KNOWN_SECRETS: set[str] = set()
_KNOWN_SECRETS_LOCK = threading.Lock()
_REDACTED = "[REDACTED]"


def _register_secret(secret: str) -> None:
    secret = str(secret or "").strip()
    if len(secret) >= 6:
        with _KNOWN_SECRETS_LOCK:
            _KNOWN_SECRETS.add(secret)


def redact_telegram_secrets(text: Any, *extra_secrets: str) -> str:
    """Remove bot tokens (and token-bearing API URLs) from ``text``."""
    value = str(text)
    with _KNOWN_SECRETS_LOCK:
        secrets = set(_KNOWN_SECRETS)
    secrets.update(s for s in extra_secrets if s and len(s) >= 6)
    for secret in sorted(secrets, key=len, reverse=True):
        value = value.replace(secret, _REDACTED)
    value = _BOT_URL_TOKEN_RE.sub(rf"\1{_REDACTED}", value)
    return _BOT_TOKEN_RE.sub(_REDACTED, value)


class _TokenRedactingFilter(logging.Filter):
    """Scrub bot tokens from records, including rendered tracebacks."""

    def __init__(self, name: str, *, only_telegram_urls: bool = False) -> None:
        super().__init__(name)
        self._only_telegram_urls = only_telegram_urls

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
            if self._only_telegram_urls:
                # Shared loggers (httpx) are only touched for Telegram URLs so
                # other filters keep seeing their structured record args.
                if "api.telegram.org" not in message:
                    return True
            redacted = redact_telegram_secrets(message)
            if redacted != message:
                record.msg = redacted
                record.args = None
            if record.exc_info:
                rendered = "".join(traceback.format_exception(*record.exc_info))
                record.exc_text = redact_telegram_secrets(rendered)
                record.exc_info = None
            elif record.exc_text:
                record.exc_text = redact_telegram_secrets(record.exc_text)
        except Exception:  # never let log scrubbing break the caller
            record.msg = "telegram log record dropped by redaction failure"
            record.args = None
            record.exc_info = None
            record.exc_text = None
        return True


def _install_log_redaction() -> None:
    """Attach the token filter once (idempotent across module reloads)."""
    filter_name = "openjarvis.telegram.token_redaction"
    for logger_name, only_urls in ((__name__, False), ("httpx", True)):
        target = logging.getLogger(logger_name)
        if any(getattr(f, "name", None) == filter_name for f in target.filters):
            continue
        target.addFilter(
            _TokenRedactingFilter(filter_name, only_telegram_urls=only_urls)
        )


_install_log_redaction()


# -- structured diagnostics ----------------------------------------------------
_CURRENT_TRACE: contextvars.ContextVar[Optional["_Trace"]] = contextvars.ContextVar(
    "telegram_current_trace", default=None
)


@dataclass
class _Trace:
    """Correlation context for one inbound update (or one outbound send)."""

    correlation_id: str
    update_id: str = ""
    chat_id: str = ""
    started: float = field(default_factory=time.monotonic)
    replied: bool = False


def _chat_ref(chat_id: str) -> str:
    """Last four characters only: enough to correlate, not to identify."""
    return "*" + str(chat_id or "")[-4:]


def _kv(value: Any) -> str:
    """Render one log value: single token, redacted, length-limited."""
    text = redact_telegram_secrets(value)
    return re.sub(r"\s+", "_", text)[:96]


def _log_stage(
    stage: str,
    trace: _Trace,
    *,
    level: int = logging.INFO,
    error: Any = None,
    **fields: Any,
) -> None:
    """Emit one single-line ``key=value`` pipeline-stage record.

    Never logs message bodies (``chars=`` carries the length only) or secrets.
    """
    parts = [f"stage={stage}", f"cid={_kv(trace.correlation_id)}"]
    if trace.update_id:
        parts.append(f"update_id={_kv(trace.update_id)}")
    if trace.chat_id:
        parts.append(f"chat={_chat_ref(trace.chat_id)}")
    parts.append(f"latency_ms={int((time.monotonic() - trace.started) * 1000)}")
    if error is not None:
        name = type(error).__name__ if isinstance(error, BaseException) else error
        parts.append(f"error_class={_kv(name)}")
    parts.extend(f"{key}={_kv(value)}" for key, value in fields.items())
    logger.log(level, "telegram_event %s", " ".join(parts))


def _utf16_len(text: str) -> int:
    return sum(2 if ord(ch) > 0xFFFF else 1 for ch in text)


def split_telegram_text(text: str, limit: int = _TELEGRAM_MAX_LEN) -> List[str]:
    """Split ``text`` losslessly into chunks Telegram will accept.

    ``"".join(chunks) == text`` always holds.  Each chunk stays within
    ``limit`` UTF-16 code units and, when possible, ends at a paragraph, line
    or word boundary instead of mid-word.
    """
    chunks: List[str] = []
    remaining = str(text or "")
    while remaining:
        if _utf16_len(remaining) <= limit:
            chunks.append(remaining)
            break
        units = 0
        cut = len(remaining)
        for index, ch in enumerate(remaining):
            units += 2 if ord(ch) > 0xFFFF else 1
            if units > limit:
                cut = index
                break
        window = remaining[:cut]
        floor = cut // 2
        for separator in ("\n\n", "\n", " "):
            found = window.rfind(separator, floor)
            if found != -1:
                cut = found + len(separator)
                break
        chunks.append(remaining[:cut])
        remaining = remaining[cut:]
    return chunks


def _response_json(response: Any) -> Dict[str, Any]:
    """Best-effort JSON body of a Bot API response (``{}`` when absent)."""
    try:
        body = response.text
        if isinstance(body, (str, bytes)):
            data = json.loads(body)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _response_description(response: Any) -> str:
    """Short, redacted, length-limited error description from Telegram."""
    description = _response_json(response).get("description")
    return _kv(description) if isinstance(description, str) and description else ""


def _retry_after_seconds(response: Any) -> float:
    """Seconds Telegram asks us to wait on a 429 (header, then JSON body)."""
    candidates: List[Any] = []
    try:
        candidates.append(response.headers.get("Retry-After"))
    except Exception:
        pass
    parameters = _response_json(response).get("parameters")
    if isinstance(parameters, dict):
        candidates.append(parameters.get("retry_after"))
    for candidate in candidates:
        if candidate in (None, ""):
            continue
        try:
            return max(0.0, float(candidate))
        except (TypeError, ValueError):
            continue
    return 1.0


def _httpx_error_types(*names: str) -> Tuple[type, ...]:
    """Resolve httpx exception classes by name (empty when httpx is absent)."""
    try:
        import httpx
    except Exception:  # pragma: no cover - httpx is a hard dependency
        return ()
    return tuple(getattr(httpx, name) for name in names if hasattr(httpx, name))


# Failures that provably happen BEFORE any request bytes are written: the
# connection was never established (or the request could not even be built).
_NEVER_SENT_HTTPX = (
    "ConnectError",
    "ConnectTimeout",
    "PoolTimeout",
    "ProxyError",
    "UnsupportedProtocol",
    "InvalidURL",
)
# The subset worth retrying: a bad scheme/URL will not heal by itself.
_RETRYABLE_BEFORE_SEND_HTTPX = (
    "ConnectError",
    "ConnectTimeout",
    "PoolTimeout",
    "ProxyError",
)


def _request_never_sent(exc: BaseException) -> bool:
    """True only when ``exc`` proves that no request reached Telegram.

    Read/write timeouts, resets, protocol errors after connect and any unknown
    exception type are NOT in this set: the request may already have been
    processed, so the outcome is ambiguous (``delivery_unknown``).
    """
    if isinstance(exc, _httpx_error_types(*_NEVER_SENT_HTTPX)):
        return True
    return isinstance(exc, (ConnectionRefusedError, socket.gaierror))


def _retryable_before_send(exc: BaseException) -> bool:
    """Connect-phase failures: nothing was sent, so a retry cannot double-post."""
    if isinstance(exc, _httpx_error_types(*_RETRYABLE_BEFORE_SEND_HTTPX)):
        return True
    return isinstance(exc, (ConnectionRefusedError, socket.gaierror))


def _accepted_message_id(response: Any) -> Optional[int]:
    """Telegram's ``result.message_id`` for an accepted chunk (when present)."""
    result = _response_json(response).get("result")
    if isinstance(result, dict):
        message_id = result.get("message_id")
        if isinstance(message_id, int) and not isinstance(message_id, bool):
            return message_id
    return None


def _chunk_rejected(response: Any) -> bool:
    """True unless Telegram accepted the chunk (HTTP 2xx and not ``ok: false``)."""
    if response.status_code >= 300:
        return True
    return _response_json(response).get("ok") is False


def _chunk_acknowledged(response: Any) -> bool:
    """True only for Telegram's own acknowledgement: HTTP 2xx with ``ok: true``.

    A 2xx without that body (an empty or HTML page from a proxy, say) did not
    come from the Bot API, so it proves nothing about delivery.
    """
    if response.status_code >= 300:
        return False
    return _response_json(response).get("ok") is True


# -- delivery outcome ------------------------------------------------------------


@dataclass(frozen=True)
class SendOutcome:
    """Typed result of one logical send (every chunk) -- the ledger's input.

    ``state`` is exactly one of:

    * ``delivered``        -- Telegram's Bot API answered HTTP 2xx with
      ``ok: true`` for EVERY chunk; ``message_ids`` holds the ids it returned.
      Nothing else ever yields this state (``accepted`` is True only here).
    * ``delivery_failed``  -- definitely NOT accepted: no token, empty text,
      recipient outside the allowlist, a 4xx other than flood control, a 429
      that outlasted the bounded retries (``retry_after`` is set), or a
      connection-phase error before any request bytes were written.
    * ``delivery_unknown`` -- ambiguous: a read/write timeout, reset or any
      other error after the request may have reached Telegram; a 5xx at any
      point of a chunk (even if a later attempt was rejected otherwise); a 2xx
      without ``ok: true``; or a multi-chunk reply of which only some chunks
      were accepted (``partial``).  Callers must NOT resend automatically.

    Semantics are deliberately not exactly-once: definitely-not-accepted
    failures are retried inside the adapter's bounded budget (at-least-once);
    unknown outcomes are reported and never resent.  ``attempts`` counts HTTP
    requests issued (retries and plain-text fallbacks included).
    """

    state: str
    accepted: bool = False
    message_ids: Tuple[int, ...] = ()
    accepted_chunks: int = 0
    total_chunks: int = 0
    attempts: int = 0
    error_class: str = ""
    http_status: int = 0
    retry_after: Optional[float] = None
    partial: bool = False
    correlation_id: str = ""


@dataclass
class _SendStats:
    """Mutable counters shared with :meth:`TelegramChannel._post_with_retry`.

    ``requests`` counts HTTP requests issued for the whole logical send;
    ``ambiguous_seen`` is True once an attempt for the current chunk got a 5xx
    answer (the request may have been processed even though it "failed").
    """

    requests: int = 0
    ambiguous_seen: bool = False


_TELEGRAM_PREDEFINED_COMMANDS = (
    ("start", "הפעל את Jarvis"),
    ("help", "רשימת פקודות"),
    ("status", "סיכום מצב הבית החכם"),
    ("lights", "מצב נורות ותאורה"),
    ("climate", "מצב מזגנים וטמפרטורות"),
    ("security", "מצב אזעקה וחיישנים"),
    ("pending", "פעולות ממתינות לאישור"),
    ("approve", "אשר פעולה לפי מזהה"),
    ("deny", "דחה פעולה לפי מזהה"),
)


def normalize_telegram_allowlist(value: Any) -> set[str]:
    """Normalize a Telegram chat/user/sender allowlist to non-empty strings."""
    if value is None:
        return set()
    if isinstance(value, (list, tuple, set, frozenset)):
        values = value
    else:
        values = str(value).split(",")
    return {str(item).strip() for item in values if str(item).strip()}


def is_telegram_sender_allowed(
    chat_id: str,
    sender_id: str,
    chat_type: str = "",
    *,
    allowed_chat_ids: Any = "",
    allowed_user_ids: Any = "",
    allowed_senders: Any = "",
    require_authorized_senders: bool = False,
    require_chat_id: bool = False,
) -> bool:
    """Central Telegram inbound authorization rule.

    Private chats fail closed unless an explicit chat or sender allowlist is
    configured.  Group, supergroup, and channel chats additionally require an
    explicit sender allowlist.  Modern chat/user allowlists and the legacy
    ``allowed_senders`` bridge setting are kept in one place.
    """
    chat_id = str(chat_id or "").strip()
    sender_id = str(sender_id or "").strip()
    chat_type = str(chat_type or "").strip().lower()
    if not sender_id:
        return False
    if require_chat_id and not chat_id:
        return False

    allowed_chats = normalize_telegram_allowlist(allowed_chat_ids)
    allowed_users = normalize_telegram_allowlist(allowed_user_ids)
    legacy_senders = normalize_telegram_allowlist(allowed_senders)

    is_group = chat_type in {"group", "supergroup", "channel"}

    if is_group:
        if not chat_id:
            return False
        if allowed_users:
            sender_allowed = sender_id in allowed_users
            if allowed_chats:
                return sender_allowed and chat_id in allowed_chats
            return sender_allowed
        if allowed_chats:
            # A chat allowlist alone is not a sender allowlist.
            if legacy_senders and legacy_senders != allowed_chats:
                return chat_id in allowed_chats and sender_id in legacy_senders
            return False
        if legacy_senders:
            return sender_id in legacy_senders
        return False

    # Private (and updates with an omitted chat type) require an explicit
    # chat or sender allowlist.  No allowlist means fail closed.
    if allowed_users and allowed_chats:
        if not chat_id:
            return False
        return sender_id in allowed_users and chat_id in allowed_chats
    if allowed_users:
        return sender_id in allowed_users
    if allowed_chats:
        if not chat_id:
            return False
        if chat_id not in allowed_chats:
            return False
        if legacy_senders:
            return sender_id in legacy_senders
        return True
    if legacy_senders:
        return sender_id in legacy_senders
    if require_authorized_senders:
        return False
    return False


def is_telegram_recipient_allowed(
    recipient: str,
    *,
    allowed_chat_ids: Any = "",
    allowed_user_ids: Any = "",
    allowed_senders: Any = "",
) -> bool:
    """Central Telegram outbound recipient rule."""
    recipient = str(recipient or "").strip()
    if not recipient:
        return False
    allowed_chats = normalize_telegram_allowlist(allowed_chat_ids)
    allowed_users = normalize_telegram_allowlist(allowed_user_ids)
    legacy_senders = normalize_telegram_allowlist(allowed_senders)
    return (
        recipient in allowed_chats
        or recipient in allowed_users
        or recipient in legacy_senders
    )


@ChannelRegistry.register("telegram")
class TelegramChannel(BaseChannel):
    """Native Telegram channel adapter using the Bot API.

    Parameters
    ----------
    bot_token:
        Telegram Bot API token.  Falls back to ``TELEGRAM_BOT_TOKEN`` env var.
    allowed_chat_ids:
        Comma-separated list of chat IDs allowed to interact.
    parse_mode:
        Message parse mode (``Markdown``, ``HTML``, etc.).
    bus:
        Optional event bus for publishing channel events.
    """

    channel_id = "telegram"

    def __init__(
        self,
        bot_token: str = "",
        *,
        allowed_chat_ids: str = "",
        allowed_user_ids: str = "",
        allowed_senders: str = "",
        parse_mode: str = "Markdown",
        bus: Optional[EventBus] = None,
    ) -> None:
        self._token = bot_token or os.environ.get("TELEGRAM_BOT_TOKEN", "")
        _register_secret(self._token)
        self._allowed_chat_ids = allowed_chat_ids or os.environ.get(
            "TELEGRAM_ALLOWED_CHAT_IDS", ""
        )
        self._allowed_user_ids = allowed_user_ids or os.environ.get(
            "TELEGRAM_ALLOWED_USER_IDS", ""
        )
        self._allowed_senders = allowed_senders or os.environ.get(
            "TELEGRAM_ALLOWED_SENDERS", ""
        )
        self._parse_mode = parse_mode
        self._bus = bus
        self._handlers: List[ChannelHandler] = []
        self._update_received_handlers: List[ChannelHandler] = []
        self._status = ChannelStatus.DISCONNECTED
        self._listener_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._active_handler_tasks: set[asyncio.Task] = set()
        self._active_handler_threads: set[threading.Thread] = set()
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._session_locks_lock = threading.Lock()
        # Insertion-ordered so the oldest ids are evicted first (FIFO).
        self._processed_update_ids: OrderedDict[str, None] = OrderedDict()
        self._update_ids_lock = threading.Lock()
        # Serialize connect/disconnect all the way through listener
        # registration and shutdown.  Without this lock, disconnect() can
        # complete just before a concurrent connect() clears the shared stop
        # event, losing the stop request and leaving a fresh poller behind.
        self._lifecycle_lock = threading.RLock()
        # Published by _poll_loop while it's running so disconnect() can
        # wake the async lifecycle owner (#784).
        self._app: Optional[Any] = None
        self._loop: Optional[Any] = None
        self._async_stop_event: Optional[asyncio.Event] = None
        self._runtime_lock = threading.Lock()
        self._last_send_status: dict[str, Any] = {
            "success": False,
            "partial": False,
            "delivered_chunks": 0,
            "total_chunks": 0,
        }
        # Polling diagnostics.  Observability only: python-telegram-bot owns the
        # retry/backoff of getUpdates; these counters make a duplicate poller
        # (HTTP 409 Conflict) visible instead of a silent log line.
        self._diag_lock = threading.Lock()
        self._poll_errors = 0
        self._conflict_count = 0
        self._consecutive_conflicts = 0
        self._last_poll_error_class = ""
        self._last_poll_error_at: Optional[float] = None
        self._last_conflict_at: Optional[float] = None

    # -- connection lifecycle ---------------------------------------------------

    def connect(self) -> None:
        """Start listening for incoming messages via long polling."""
        with self._lifecycle_lock:
            if self._listener_thread is not None and self._listener_thread.is_alive():
                # A poller is already running against this bot token; starting
                # another one causes Telegram's getUpdates API to return 409
                # Conflict for one or both pollers (#784).
                logger.warning(
                    "Telegram channel already connected; ignoring duplicate connect()"
                )
                return

            if not self._token:
                logger.warning("No Telegram bot token configured")
                self._status = ChannelStatus.ERROR
                return

            self._stop_event.clear()
            self._status = ChannelStatus.CONNECTING

            try:
                from telegram.ext import ApplicationBuilder  # noqa: F401

                listener = threading.Thread(
                    target=self._poll_loop,
                    daemon=True,
                )
                self._listener_thread = listener
                # Publish CONNECTED before starting.  A listener that fails
                # immediately can then reliably overwrite it with ERROR;
                # connect() must not race afterward and hide that failure.
                self._status = ChannelStatus.CONNECTED
                listener.start()
                logger.info("Telegram channel connected (long polling)")
            except ImportError:
                # python-telegram-bot not installed — send-only mode
                logger.info(
                    "python-telegram-bot not installed; send-only mode",
                )
                self._status = ChannelStatus.CONNECTED
            except Exception:
                self._listener_thread = None
                self._status = ChannelStatus.ERROR
                logger.exception("Failed to start Telegram listener")

    def disconnect(self) -> None:
        """Stop the listener thread.

        The listener owns every async startup/shutdown phase. ``disconnect``
        only publishes a stop request onto that owned loop, which is observed
        between initialize, polling startup, and application startup as well
        as during steady-state polling. Status is only reported DISCONNECTED
        once the thread has actually terminated.
        """
        with self._lifecycle_lock:
            self._stop_event.set()
            for worker in list(self._active_handler_threads):
                if worker is not threading.current_thread():
                    worker.join(timeout=5.0)

            with self._runtime_lock:
                loop = self._loop
                async_stop_event = self._async_stop_event
            if loop is not None and async_stop_event is not None:
                try:
                    loop.call_soon_threadsafe(async_stop_event.set)
                except RuntimeError:
                    logger.debug("Telegram poll loop's event loop already closed")

            if self._listener_thread is not None:
                self._listener_thread.join(timeout=5.0)
                if self._listener_thread.is_alive():
                    logger.warning(
                        "Telegram listener thread did not stop within timeout;"
                        " leaving status unchanged to avoid a duplicate poller"
                    )
                    return
                self._listener_thread = None

            self._status = ChannelStatus.DISCONNECTED

    # -- send / receive --------------------------------------------------------

    def send(
        self,
        channel: str,
        content: str,
        *,
        conversation_id: str = "",
        metadata: Dict[str, Any] | None = None,
    ) -> bool:
        """Send a message to a Telegram chat via the Bot API.

        Returns ``True`` only when every chunk was accepted by Telegram -- the
        ``delivered`` outcome of :meth:`send_detailed`, which carries the full
        accounting (state, message ids, error class).  Failures are *reported*
        (``False`` plus a ``delivery_failed`` log line and
        :meth:`get_last_send_status`) so the caller can surface them; nothing
        is swallowed silently.
        """
        return self.send_detailed(
            channel,
            content,
            conversation_id=conversation_id,
            metadata=metadata,
        ).accepted

    def send_detailed(
        self,
        channel: str,
        content: str,
        *,
        conversation_id: str = "",
        metadata: Dict[str, Any] | None = None,
        on_attempt: Optional[Callable[[int], None]] = None,
    ) -> SendOutcome:
        """Send like :meth:`send` and return the typed :class:`SendOutcome`.

        Retry policy (bounded, never exactly-once):

        * 429: wait Telegram's ``retry_after`` (<= 10 s inline) and retry, at
          most twice; then ``delivery_failed`` with ``retry_after`` set.
        * 5xx: NEVER retried -> ``delivery_unknown`` (a gateway error can follow
          a request Telegram already processed).
        * Connect-phase errors (nothing was sent): retried twice with backoff;
          still failing -> ``delivery_failed``.
        * Read/write timeouts, resets and any other error after the request may
          have been written: NOT retried -> ``delivery_unknown`` (a blind resend
          could double-post).
        * Other 4xx: ``delivery_failed`` immediately.  A 400 that is a Markdown
          parse error is re-posted once as plain text.
        * Multi-chunk text where only some chunks were accepted:
          ``delivery_unknown`` with ``partial`` set.

        ``on_attempt`` is invoked once, with the chunk count, immediately
        before the first HTTP request (never when the send is refused before
        any request is made); an exception it raises is logged and ignored.
        """
        self._last_send_status = {
            "success": False,
            "partial": False,
            "delivered_chunks": 0,
            "total_chunks": 0,
        }
        delivered_chunks = 0
        total_chunks = 0
        message_ids: List[int] = []
        stats = _SendStats()
        # A 5xx answer was seen while sending the current chunk: the request may
        # have been processed, so the chunk can no longer be called "not sent".
        chunk_ambiguous = False
        trace = self._trace_for_send(channel or conversation_id, metadata)

        def done(
            state: str,
            *,
            error: str = "",
            http_status: int = 0,
            retry_after: Optional[float] = None,
            partial: bool = False,
        ) -> SendOutcome:
            return SendOutcome(
                state=state,
                accepted=state == "delivered",
                message_ids=tuple(message_ids),
                accepted_chunks=delivered_chunks,
                total_chunks=total_chunks,
                attempts=stats.requests,
                error_class=error,
                http_status=int(http_status or 0),
                retry_after=retry_after,
                partial=partial,
                correlation_id=trace.correlation_id,
            )

        if not self._token:
            logger.warning("Cannot send: no Telegram bot token")
            _log_stage(
                "delivery_failed",
                trace,
                level=logging.WARNING,
                error="NoToken",
                state="delivery_failed",
            )
            return done("delivery_failed", error="NoToken")
        if not str(content or "").strip():
            _log_stage(
                "delivery_failed",
                trace,
                level=logging.WARNING,
                error="EmptyContent",
                state="delivery_failed",
            )
            return done("delivery_failed", error="EmptyContent")

        try:
            import httpx

            url = f"https://api.telegram.org/bot{self._token}/sendMessage"

            # Canonical channel send contract (see BaseChannel.send): the first
            # positional ``channel`` arg is the DESTINATION (the Telegram chat
            # id).  ``conversation_id`` is the inbound message id used as a
            # reply/thread reference (``reply_to_message_id``).  We fall back to
            # ``conversation_id`` as the chat id only when ``channel`` is empty,
            # for backwards compatibility with legacy callers that passed the
            # chat id via ``conversation_id``.
            chat_id = channel or conversation_id
            chat_id = str(chat_id or "").strip()
            if not chat_id:
                _log_stage(
                    "delivery_failed",
                    trace,
                    level=logging.WARNING,
                    error="NoChatId",
                    state="delivery_failed",
                )
                return done("delivery_failed", error="NoChatId")
            if not is_telegram_recipient_allowed(
                chat_id,
                allowed_chat_ids=self._allowed_chat_ids,
                allowed_user_ids=self._allowed_user_ids,
                allowed_senders=self._allowed_senders,
            ):
                logger.warning("Refusing Telegram send to recipient outside allowlist")
                _log_stage(
                    "delivery_failed",
                    trace,
                    level=logging.WARNING,
                    error="RecipientNotAllowed",
                    state="delivery_failed",
                )
                return done("delivery_failed", error="RecipientNotAllowed")
            reply_to = conversation_id if (channel and conversation_id) else ""
            chunks = split_telegram_text(str(content or ""))
            if not chunks:
                # Empty content wraps to an empty chunk list -- there is
                # nothing to send, so this must not fall through to the
                # success path below and report a message that was never
                # transmitted (#783).
                return done("delivery_failed", error="EmptyContent")
            total_chunks = len(chunks)
            if trace.update_id:
                _log_stage(
                    "reply_generated",
                    trace,
                    chars=len(str(content)),
                    chunks=total_chunks,
                )
            for chunk in chunks:
                chunk_ambiguous = False
                payload: Dict[str, Any] = {
                    "chat_id": chat_id,
                    "text": chunk,
                }
                if self._parse_mode:
                    payload["parse_mode"] = self._parse_mode
                if reply_to:
                    payload["reply_to_message_id"] = reply_to

                if on_attempt is not None and stats.requests == 0:
                    self._notify_attempt(on_attempt, total_chunks)
                resp = self._post_with_retry(httpx, url, payload, stats)
                chunk_ambiguous = stats.ambiguous_seen
                if _chunk_rejected(resp):
                    # Telegram rejects unparseable Markdown (lone asterisks,
                    # unclosed code fences, unescaped snake_case
                    # identifiers, etc.) with a 400 naming the cause in the
                    # response body. Retry once as plain text instead of
                    # dropping the message outright (#783).
                    body = resp.text if isinstance(resp.text, str) else ""
                    body = body.lower()
                    parse_error = resp.status_code == 400 and any(
                        marker in body
                        for marker in (
                            "can't parse entities",
                            "cannot parse",
                            "parse entities",
                            "unsupported start tag",
                            "unsupported end tag",
                            "can't find end tag",
                            "find end-tag",
                            "can't find end of the entity",
                            "find end of the entity",
                            "corresponding",
                            "malformed",
                            "markdown",
                        )
                    )
                    # The inbound message can be deleted before we answer;
                    # Telegram then 400s the whole reply.  Answer anyway,
                    # just without the reply reference.
                    reply_missing = (
                        resp.status_code == 400
                        and ("replied" in body or "reply message" in body)
                        and "not found" in body
                    )
                    if self._parse_mode and parse_error:
                        _log_stage(
                            "parse_fallback",
                            trace,
                            http_status=resp.status_code,
                            detail=_response_description(resp),
                        )
                        payload = {
                            k: v for k, v in payload.items() if k != "parse_mode"
                        }
                        resp = self._post_with_retry(httpx, url, payload, stats)
                        chunk_ambiguous = chunk_ambiguous or stats.ambiguous_seen
                    elif reply_to and reply_missing:
                        _log_stage(
                            "reply_ref_fallback",
                            trace,
                            http_status=resp.status_code,
                        )
                        payload = {
                            k: v
                            for k, v in payload.items()
                            if k != "reply_to_message_id"
                        }
                        resp = self._post_with_retry(httpx, url, payload, stats)
                        chunk_ambiguous = chunk_ambiguous or stats.ambiguous_seen
                    if _chunk_rejected(resp):
                        status = resp.status_code
                        # 5xx is ambiguous (a gateway error can follow a request
                        # Telegram already processed), and so is any rejection
                        # that came after such a 5xx on the same chunk; every
                        # other rejection -- 4xx, flood control, a 2xx whose body
                        # says ok=false -- means Telegram did not take the
                        # message.  A failure after some chunks were accepted is
                        # a partial delivery, which is never resent automatically
                        # either.
                        partial = delivered_chunks > 0
                        state = (
                            "delivery_unknown"
                            if partial or chunk_ambiguous or 500 <= status < 600
                            else "delivery_failed"
                        )
                        retry_after = (
                            _retry_after_seconds(resp) if status == 429 else None
                        )
                        _log_stage(
                            "delivery_failed",
                            trace,
                            level=logging.WARNING,
                            error="TelegramAPIError",
                            state=state,
                            http_status=status,
                            detail=_response_description(resp),
                            delivered_chunks=delivered_chunks,
                            total_chunks=total_chunks,
                        )
                        self._last_send_status = {
                            "success": False,
                            "partial": partial,
                            "delivered_chunks": delivered_chunks,
                            "total_chunks": len(chunks),
                            "http_status": status,
                            "error_class": "TelegramAPIError",
                        }
                        if retry_after is not None:
                            self._last_send_status["retry_after"] = retry_after
                        return done(
                            state,
                            error="TelegramAPIError",
                            http_status=status,
                            retry_after=retry_after,
                            partial=partial,
                        )
                if not _chunk_acknowledged(resp):
                    # HTTP 2xx but not Telegram's ``ok: true`` body: the request
                    # may or may not have been processed, and nothing proves it.
                    partial = delivered_chunks > 0
                    _log_stage(
                        "delivery_failed",
                        trace,
                        level=logging.WARNING,
                        error="UnacknowledgedResponse",
                        state="delivery_unknown",
                        http_status=resp.status_code,
                        delivered_chunks=delivered_chunks,
                        total_chunks=total_chunks,
                    )
                    self._last_send_status = {
                        "success": False,
                        "partial": partial,
                        "delivered_chunks": delivered_chunks,
                        "total_chunks": len(chunks),
                        "http_status": resp.status_code,
                        "error_class": "UnacknowledgedResponse",
                    }
                    return done(
                        "delivery_unknown",
                        error="UnacknowledgedResponse",
                        http_status=resp.status_code,
                        partial=partial,
                    )
                delivered_chunks += 1
                message_id = _accepted_message_id(resp)
                if message_id is not None:
                    message_ids.append(message_id)
        except Exception as exc:
            # Nothing was sent when no request was issued at all, or when the
            # error is a connect-phase one and no earlier attempt of this chunk
            # got a (5xx) answer.  Anything else may have reached Telegram.
            never_sent = stats.requests == 0 or (
                _request_never_sent(exc)
                and not stats.ambiguous_seen
                and not chunk_ambiguous
            )
            partial = delivered_chunks > 0
            state = (
                "delivery_unknown" if partial or not never_sent else "delivery_failed"
            )
            _log_stage(
                "delivery_failed",
                trace,
                level=logging.WARNING,
                error=exc,
                state=state,
                detail=redact_telegram_secrets(exc, self._token)[:120],
                delivered_chunks=delivered_chunks,
                total_chunks=total_chunks,
            )
            self._last_send_status = {
                "success": False,
                "partial": partial,
                "delivered_chunks": delivered_chunks,
                "total_chunks": total_chunks,
                "error_class": type(exc).__name__,
            }
            return done(state, error=type(exc).__name__, partial=partial)

        # Every chunk was acknowledged by the Bot API: this is the only path
        # that reports ``delivered``.  Bookkeeping below must never turn an
        # accepted message into a failure, so it is isolated from the
        # delivery verdict.
        try:
            self._publish_sent(chat_id, content, conversation_id)
        except Exception:
            logger.debug("Telegram sent-event publication failed", exc_info=True)
        self._last_send_status = {
            "success": True,
            "partial": False,
            "delivered_chunks": delivered_chunks,
            "total_chunks": len(chunks),
        }
        trace.replied = True
        _log_stage("delivered", trace, chunks=delivered_chunks)
        return done("delivered")

    @staticmethod
    def _notify_attempt(callback: Callable[[int], None], total_chunks: int) -> None:
        """Tell the caller a request is about to go out; never let it break a send."""
        try:
            callback(total_chunks)
        except Exception as exc:
            logger.warning(
                "telegram_event stage=attempt_hook_failed error_class=%s",
                type(exc).__name__,
            )

    def _post_with_retry(
        self,
        httpx_module: Any,
        url: str,
        payload: Dict[str, Any],
        stats: Optional[_SendStats] = None,
    ):
        """POST one ``sendMessage`` payload with bounded, backed-off retries.

        * 429: wait Telegram's ``retry_after`` (header or JSON body) and retry,
          at most ``_MAX_RATE_LIMIT_RETRIES`` times.  A wait longer than
          ``_MAX_INLINE_RETRY_AFTER_SECONDS`` is not slept inline: the 429
          response is returned so the caller sees a failure it can queue.
        * 5xx: NEVER retried. Telegram may already have processed the request,
          so the outcome is ``delivery_unknown``.
        * Connect-phase transport errors (the request never left): up to
          ``_MAX_TRANSIENT_RETRIES`` retries.
        * Anything else -- including a read/write timeout or reset, where the
          request may already have been processed -- is returned (or raised)
          immediately and is NEVER re-posted.

        ``stats`` (optional) counts the requests issued and remembers whether a
        5xx answer was seen.  The final response is returned; if the final
        attempt raised, that exception propagates.
        """
        rate_limit_retries = 0
        transient_retries = 0
        if stats is not None:
            stats.ambiguous_seen = False
        while True:
            if stats is not None:
                stats.requests += 1
            try:
                response = httpx_module.post(url, json=payload, timeout=10.0)
            except Exception as exc:
                if (
                    not _retryable_before_send(exc)
                    or transient_retries >= _MAX_TRANSIENT_RETRIES
                ):
                    raise
                time.sleep(_TRANSIENT_BACKOFF_SECONDS[transient_retries])
                transient_retries += 1
                continue
            status = response.status_code
            if status == 429:
                if rate_limit_retries >= _MAX_RATE_LIMIT_RETRIES:
                    return response
                delay = _retry_after_seconds(response)
                if delay > _MAX_INLINE_RETRY_AFTER_SECONDS:
                    return response
                time.sleep(delay)
                rate_limit_retries += 1
                continue
            if 500 <= status < 600:
                if stats is not None:
                    stats.ambiguous_seen = True
            return response

    def _trace_for_send(
        self,
        chat_id: Any,
        metadata: Dict[str, Any] | None,
    ) -> _Trace:
        """Correlate an outbound send with the inbound update it answers."""
        chat = str(chat_id or "").strip()
        current = _CURRENT_TRACE.get()
        if current is not None and current.chat_id == chat:
            return current
        correlation_id = ""
        if isinstance(metadata, dict):
            correlation_id = str(metadata.get("correlation_id") or "").strip()
        return _Trace(
            correlation_id=correlation_id or f"tg-out-{uuid.uuid4().hex[:8]}",
            chat_id=chat,
        )

    def status(self) -> ChannelStatus:
        """Return the current connection status."""
        return self._status

    def list_channels(self) -> List[str]:
        """Return available channel identifiers."""
        return ["telegram"]

    def on_message(self, handler: ChannelHandler) -> None:
        """Register a callback for incoming messages."""
        self._handlers.append(handler)

    def on_update_received(self, handler: ChannelHandler) -> None:
        """Register a callback that runs before session-lock acquisition.

        The callback is for durable receipt only (for example a delivery
        ledger).  It must not process or reply to the update itself.
        """
        self._update_received_handlers.append(handler)

    def get_last_send_status(self) -> dict[str, Any]:
        """Return delivery accounting for the latest send attempt.

        Informational only: this is one slot shared by every thread, so with
        concurrent sends it reports whichever finished last.  Anything that
        must be attributed to one message (the delivery ledger) uses the
        :class:`SendOutcome` returned by :meth:`send_detailed` instead.
        """
        return dict(self._last_send_status)

    def diagnostics(self) -> dict[str, Any]:
        """Secret-free polling health snapshot (safe to expose on a status route).

        ``conflict_count`` is cumulative since process start and rises whenever
        Telegram answers getUpdates with 409 Conflict, i.e. another poller or a
        webhook is consuming the same bot token.  ``consecutive_conflicts``
        resets as soon as an update is processed again.
        """
        with self._diag_lock:
            return {
                "status": self._status.value,
                "poll_errors": self._poll_errors,
                "conflict_count": self._conflict_count,
                "consecutive_conflicts": self._consecutive_conflicts,
                "last_poll_error_class": self._last_poll_error_class,
                "last_poll_error_at": self._last_poll_error_at,
                "last_conflict_at": self._last_conflict_at,
                "poll_backoff_cap_seconds": _POLL_BACKOFF_CAP_SECONDS,
            }

    def _on_polling_error(self, error: BaseException) -> None:
        """python-telegram-bot ``error_callback`` for failed getUpdates calls.

        Records the failure for :meth:`diagnostics` and logs one single-line
        record per error (class name, counters; the exception text only after
        token redaction).  A ``Conflict`` (HTTP 409) means a second consumer of
        the same bot token.  PTB then backs off 1s, 1.5s, 2.25s ... capped at
        ``_POLL_BACKOFF_CAP_SECONDS`` and keeps polling -- this callback adds no
        restart of its own, so there is no tight loop -- and it must never
        raise, or PTB would abort the polling loop.
        """
        try:
            name = type(error).__name__
            is_conflict = name == "Conflict"
            try:
                from telegram.error import Conflict

                is_conflict = isinstance(error, Conflict)
            except Exception:  # PTB absent: fall back to the class name
                pass
            now = time.time()
            with self._diag_lock:
                self._poll_errors += 1
                self._last_poll_error_class = name
                self._last_poll_error_at = now
                if is_conflict:
                    self._conflict_count += 1
                    self._consecutive_conflicts += 1
                    self._last_conflict_at = now
                errors = self._poll_errors
                total = self._conflict_count
                streak = self._consecutive_conflicts
            trace = _Trace(correlation_id="tg-poll")
            if is_conflict:
                _log_stage(
                    "poll_conflict",
                    trace,
                    level=logging.WARNING,
                    error=name,
                    conflicts=total,
                    streak=streak,
                    backoff_cap_s=int(_POLL_BACKOFF_CAP_SECONDS),
                    hint="another_getUpdates_consumer_is_using_this_bot_token",
                )
                if streak == _CONFLICT_ESCALATION_STREAK:
                    _log_stage(
                        "poll_conflict_persistent",
                        trace,
                        level=logging.ERROR,
                        error=name,
                        conflicts=total,
                        streak=streak,
                    )
            else:
                _log_stage(
                    "poll_error",
                    trace,
                    level=logging.WARNING,
                    error=name,
                    detail=redact_telegram_secrets(error, self._token)[:120],
                    errors=errors,
                )
        except Exception:  # an error callback must never break the poll loop
            logger.debug("Telegram polling error callback failed", exc_info=True)

    def is_telegram_recipient_allowed(
        self,
        recipient: str,
        *,
        requester_id: str = "",
        chat_id: str = "",
        owner_id: str = "",
        **_kwargs: Any,
    ) -> bool:
        """Owner-aware recipient check for direct proactive notifications."""
        try:
            from openjarvis.tools.request_context import is_shared_personal_principal

            if requester_id and is_shared_personal_principal(requester_id):
                return False
            if owner_id and is_shared_personal_principal(owner_id):
                return False
        except Exception:
            normalized_requester = str(requester_id or "").lower()
            normalized_owner = str(owner_id or "").lower()
            for identity in (normalized_requester, normalized_owner):
                if identity.startswith("rest:key:") or identity.startswith(
                    (
                        "process:",
                        "daemon:",
                        "worker:",
                        "synthetic:",
                        "shared:",
                        "household:",
                        "rest:shared:",
                        "namespace:shared:",
                    )
                ):
                    return False
        recipient = str(recipient or "").strip()
        chat_id = str(chat_id or recipient).strip()
        if not recipient or recipient != chat_id:
            return False
        return is_telegram_recipient_allowed(
            recipient,
            allowed_chat_ids=self._allowed_chat_ids,
            allowed_user_ids=self._allowed_user_ids,
            allowed_senders=self._allowed_senders,
        )

    def send_to(
        self,
        channel: str,
        recipient: str,
        content: str,
        *,
        conversation_id: str = "",
        requester_id: str = "",
        chat_id: str = "",
        correlation_id: str = "",
        owner_id: str = "",
        metadata: Dict[str, Any] | None = None,
    ) -> bool:
        """Send after owner-aware recipient authorization."""
        del channel
        if not self.is_telegram_recipient_allowed(
            recipient,
            requester_id=requester_id,
            chat_id=chat_id or recipient,
            owner_id=owner_id,
        ):
            return False
        send_metadata = dict(metadata or {})
        send_metadata.update(
            {
                "requester_id": requester_id,
                "chat_id": chat_id or recipient,
                "correlation_id": correlation_id,
                "owner_id": owner_id or requester_id,
            }
        )
        return self.send(
            recipient,
            content,
            conversation_id=conversation_id,
            metadata=send_metadata,
        )

    def _is_update_allowed(
        self,
        chat_id: str,
        sender_id: str,
        chat_type: str = "",
    ) -> bool:
        return is_telegram_sender_allowed(
            chat_id,
            sender_id,
            chat_type,
            allowed_chat_ids=self._allowed_chat_ids,
            allowed_user_ids=self._allowed_user_ids,
            allowed_senders=self._allowed_senders,
            require_chat_id=True,
        )

    def _claim_update_id(self, update_id: str) -> bool:
        """Claim a Telegram update once within this channel process."""
        update_id = str(update_id or "").strip()
        if not update_id:
            return True
        with self._update_ids_lock:
            if update_id in self._processed_update_ids:
                return False
            while len(self._processed_update_ids) >= _MAX_TRACKED_UPDATE_IDS:
                self._processed_update_ids.popitem(last=False)
            self._processed_update_ids[update_id] = None
            return True

    def _get_session_lock(self, session_key: str) -> asyncio.Lock:
        with self._session_locks_lock:
            lock = self._session_locks.get(session_key)
            if lock is None:
                lock = asyncio.Lock()
                self._session_locks[session_key] = lock
            return lock

    def _dispatch_channel_message(self, cm: Any) -> None:
        """Dispatch one inbound Telegram message in a bounded worker thread."""
        if self._stop_event.is_set():
            return
        worker = threading.current_thread()
        self._active_handler_threads.add(worker)
        done = threading.Event()
        # The progress helper posts straight to the Bot API, so it must obey the
        # same outbound allowlist as send_detailed(): a sender-only allowlist can
        # admit a group update that no reply may ever be sent to.
        if (
            cm.conversation_id
            and self._token
            and is_telegram_recipient_allowed(
                str(cm.conversation_id),
                allowed_chat_ids=self._allowed_chat_ids,
                allowed_user_ids=self._allowed_user_ids,
                allowed_senders=self._allowed_senders,
            )
        ):
            threading.Thread(
                target=self._signal_processing,
                args=(str(cm.conversation_id), str(cm.message_id or ""), done),
                daemon=True,
            ).start()
        try:
            for handler in self._handlers:
                try:
                    handler(cm)
                except Exception as exc:
                    logger.exception("Telegram handler error")
                    current = _CURRENT_TRACE.get()
                    if current is not None:
                        _log_stage(
                            "handler_error",
                            current,
                            level=logging.ERROR,
                            error=exc,
                        )
            if self._bus is not None and not self._stop_event.is_set():
                self._bus.publish(
                    EventType.CHANNEL_MESSAGE_RECEIVED,
                    {
                        "channel": cm.channel,
                        "sender": cm.sender,
                        "content": cm.content,
                        "message_id": cm.message_id,
                    },
                )
        finally:
            done.set()
            self._active_handler_threads.discard(worker)

    def _signal_processing(
        self,
        chat_id: str,
        message_id: str,
        done: threading.Event,
    ) -> None:
        """Show Telegram's typing indicator, plus one notice for slow replies."""
        import httpx

        base = f"https://api.telegram.org/bot{self._token}"

        def post(method: str, payload: Dict[str, Any]) -> None:
            try:
                httpx.post(f"{base}/{method}", json=payload, timeout=5.0)
            except Exception:
                logger.debug("Telegram progress signal failed", exc_info=True)

        # Fast replies finish before the first signal, so nothing extra is sent.
        if done.wait(1.0):
            return
        started = time.monotonic()
        notified = False
        while not done.is_set() and not self._stop_event.is_set():
            post("sendChatAction", {"chat_id": chat_id, "action": "typing"})
            if not notified and time.monotonic() - started >= 8.0:
                payload: Dict[str, Any] = {
                    "chat_id": chat_id,
                    "text": "⏳ מעבד את הבקשה, עוד רגע...",
                }
                if message_id:
                    payload["reply_to_message_id"] = message_id
                post("sendMessage", payload)
                notified = True
            if done.wait(4.0):
                return
            # Typing expires after ~5s, so it is refreshed every 4s; stop after
            # 2 minutes to stay bounded.
            if time.monotonic() - started > 120.0:
                return

    async def _handle_channel_message(
        self,
        cm: Any,
        handler_lock: asyncio.Lock,
        handler_semaphore: asyncio.Semaphore | None = None,
    ) -> None:
        current_task = asyncio.current_task()
        if current_task is not None:
            self._active_handler_tasks.add(current_task)
        try:
            if handler_semaphore is not None:
                async with handler_semaphore:
                    async with handler_lock:
                        await asyncio.to_thread(
                            self._dispatch_channel_message,
                            cm,
                        )
            else:
                async with handler_lock:
                    await asyncio.to_thread(
                        self._dispatch_channel_message,
                        cm,
                    )
        finally:
            if current_task is not None:
                self._active_handler_tasks.discard(current_task)

    # -- inbound update pipeline -----------------------------------------------

    @staticmethod
    def _non_text_kind(msg: Any) -> str:
        """Name the user content a text-less message carries ("" = service)."""
        for kind in _NON_TEXT_CONTENT_KINDS:
            if getattr(msg, kind, None):
                return kind
        return ""

    async def _process_update(
        self,
        update: Any,
        handler_semaphore: asyncio.Semaphore | None = None,
    ) -> None:
        """Authorize, de-duplicate and dispatch one inbound Telegram update.

        Order is deliberate and fail-closed: allowlist first (an unauthorized
        update produces no reply, no session write and no remembered update
        id), then duplicate suppression, then dispatch.  Every stage emits one
        structured log line carrying the same correlation id.
        """
        msg = getattr(update, "message", None)
        # Any update reaching us proves getUpdates works again, so a Conflict
        # streak (a second poller that has since gone away) is over.
        with self._diag_lock:
            self._consecutive_conflicts = 0
        if msg is None:
            return
        chat = getattr(msg, "chat", None)
        chat_type = str(getattr(chat, "type", "") or "")
        update_id = str(getattr(update, "update_id", "") or "").strip()
        message_id = str(getattr(msg, "message_id", "") or "").strip()
        sender = getattr(msg, "from_user", None)
        sender_id = str(getattr(sender, "id", "") or "").strip()
        chat_id = str(getattr(chat, "id", "") or "").strip()
        text = msg.text or ""
        kind = "text" if text else self._non_text_kind(msg) or "service"
        trace = _Trace(
            correlation_id=f"tg-{update_id or uuid.uuid4().hex[:12]}",
            update_id=update_id,
            chat_id=chat_id,
        )
        _log_stage("received", trace, chat_type=chat_type, kind=kind, chars=len(text))

        # Enforce chat and immutable-sender allowlists separately.
        if not self._is_update_allowed(chat_id, sender_id, chat_type):
            _log_stage(
                "rejected", trace, level=logging.WARNING, reason="not_allowlisted"
            )
            return
        _log_stage("authorized", trace)
        if not self._claim_update_id(update_id):
            _log_stage("duplicate", trace, reason="update_already_processed")
            return

        token = _CURRENT_TRACE.set(trace)
        try:
            cm = ChannelMessage(
                channel="telegram",
                sender=sender_id,
                content=text,
                message_id=message_id,
                conversation_id=chat_id,
                metadata={
                    "chat_type": chat_type,
                    "update_id": update_id,
                    "correlation_id": trace.correlation_id,
                },
            )
            # Durable receipt before either text or textless dispatch.  This
            # also fences redelivery while a textless handler is in flight.
            for early_handler in self._update_received_handlers:
                try:
                    claimed = early_handler(cm)
                    if claimed is False:
                        _log_stage(
                            "duplicate",
                            trace,
                            reason="durable_update_already_received",
                        )
                        return
                except Exception as exc:
                    _log_stage(
                        "receipt_record_failed",
                        trace,
                        level=logging.WARNING,
                        error=type(exc).__name__,
                    )
            if not text:
                await self._reply_non_text(trace, kind, chat_id, message_id)
                return
            session_key = f"{cm.channel}:{cm.sender}:{cm.conversation_id}"
            session_lock = self._get_session_lock(session_key)
            _log_stage("dispatched", trace, chars=len(text))
            await self._handle_channel_message(cm, session_lock, handler_semaphore)
            _log_stage("handled", trace, replied="yes" if trace.replied else "no")
        finally:
            _CURRENT_TRACE.reset(token)

    async def _reply_non_text(
        self,
        trace: _Trace,
        kind: str,
        chat_id: str,
        message_id: str,
    ) -> None:
        """Politely decline voice/photo/etc.: text-only, no agent, no session."""
        if kind == "service":
            # "User joined", "pinned message" and similar carry no request.
            _log_stage("ignored", trace, reason="service_message")
            return
        _log_stage("non_text", trace, kind=kind)
        delivered = await asyncio.to_thread(
            self.send,
            chat_id,
            _NON_TEXT_REPLY,
            conversation_id=message_id,
        )
        _log_stage("handled", trace, replied="yes" if delivered else "no")

    # -- internal helpers -------------------------------------------------------

    def _stop_requested(self, async_stop_event: asyncio.Event) -> bool:
        return self._stop_event.is_set() or async_stop_event.is_set()

    async def _run_stage_until_stopped(
        self,
        awaitable: Any,
        async_stop_event: asyncio.Event,
    ) -> bool:
        """Run one startup stage, cancelling it when disconnect wins the race."""
        if self._stop_requested(async_stop_event):
            close = getattr(awaitable, "close", None)
            if callable(close):
                close()
            return False

        stage_task = asyncio.create_task(awaitable)
        stop_task = asyncio.create_task(async_stop_event.wait())
        try:
            done, _ = await asyncio.wait(
                {stage_task, stop_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stop_task in done or self._stop_event.is_set():
                stage_task.cancel()
                await asyncio.gather(stage_task, return_exceptions=True)
                return False

            await stage_task
            return True
        finally:
            stop_task.cancel()
            await asyncio.gather(stop_task, return_exceptions=True)

    async def _shutdown_partially_initialized_app(
        self,
        app: Any,
        updater: Any,
    ) -> None:
        """Release PTB resources even when ``Application.initialize`` was cut short.

        PTB intentionally makes ``Application.shutdown`` a no-op until its
        initialize method reaches the final bookkeeping assignment.  A stop can
        arrive after the bot's HTTP clients are initialized but before that
        assignment, so explicitly shut down the partially initialized
        components in that narrow state.
        """
        app_initialized = getattr(app, "_initialized", None)
        try:
            await app.shutdown()
        finally:
            if app_initialized is False:
                seen: set[int] = set()
                for component in (
                    updater,
                    getattr(app, "update_processor", None),
                    getattr(app, "bot", None),
                ):
                    if component is None or id(component) in seen:
                        continue
                    seen.add(id(component))
                    shutdown = getattr(component, "shutdown", None)
                    if not callable(shutdown):
                        continue
                    try:
                        await shutdown()
                    except Exception:
                        logger.debug(
                            "Failed to clean up partially initialized "
                            "Telegram component",
                            exc_info=True,
                        )

    async def _run_polling_lifecycle(
        self,
        app: Any,
        async_stop_event: asyncio.Event,
    ) -> None:
        """Own PTB's lifecycle so no stop can disappear inside run_polling.

        ``Application.run_polling`` checks its private stop marker before
        ``Updater.start_polling`` but not after it. A disconnect in that await
        therefore used to be lost and the subsequent ``run_forever`` stranded
        the thread. Explicit boundaries make the shared stop request durable.
        """
        updater = getattr(app, "updater", None)
        if updater is None:
            raise RuntimeError("Telegram application has no updater")

        try:
            if not await self._run_stage_until_stopped(
                app.initialize(), async_stop_event
            ):
                return
            bot = getattr(app, "bot", None)
            set_my_commands = getattr(bot, "set_my_commands", None)
            if callable(set_my_commands):
                try:
                    from telegram import BotCommand

                    await set_my_commands(
                        [
                            BotCommand(name, description)
                            for name, description in _TELEGRAM_PREDEFINED_COMMANDS
                        ]
                    )
                except Exception:
                    logger.warning(
                        "Failed to register Telegram bot commands",
                        exc_info=True,
                    )
            if getattr(app, "post_init", None) is not None:
                if not await self._run_stage_until_stopped(
                    app.post_init(app), async_stop_event
                ):
                    return

            if not await self._run_stage_until_stopped(
                updater.start_polling(
                    drop_pending_updates=False,
                    error_callback=self._on_polling_error,
                ),
                async_stop_event,
            ):
                return

            if not await self._run_stage_until_stopped(app.start(), async_stop_event):
                return

            await async_stop_event.wait()
        finally:
            active_handlers = [
                task for task in list(self._active_handler_tasks) if not task.done()
            ]
            if active_handlers:
                done, pending = await asyncio.wait(
                    active_handlers,
                    timeout=5.0,
                )
                for task in pending:
                    task.cancel()
                if done or pending:
                    await asyncio.gather(
                        *list(done) + list(pending),
                        return_exceptions=True,
                    )
            try:
                await asyncio.wait_for(
                    asyncio.get_running_loop().shutdown_default_executor(),
                    timeout=5.0,
                )
            except Exception:
                logger.debug(
                    "Telegram default executor shutdown failed",
                    exc_info=True,
                )
            if getattr(updater, "running", False):
                await updater.stop()
            if getattr(app, "running", False):
                await app.stop()
                if getattr(app, "post_stop", None) is not None:
                    await app.post_stop(app)
            await self._shutdown_partially_initialized_app(app, updater)
            if getattr(app, "post_shutdown", None) is not None:
                await app.post_shutdown(app)

    def _poll_loop(self) -> None:
        """Long-poll for updates using python-telegram-bot."""
        loop: Any | None = None
        app: Any | None = None
        try:
            from telegram.ext import ApplicationBuilder, MessageHandler, filters

            # This thread owns the loop and every PTB startup/shutdown phase.
            # Publishing the stop event lets disconnect wake it safely from
            # another thread without asking PTB to stop a half-started app.
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            async_stop_event = asyncio.Event()
            handler_semaphore = asyncio.Semaphore(8)
            with self._runtime_lock:
                self._async_stop_event = async_stop_event
                self._loop = loop

            app = ApplicationBuilder().token(self._token).build()
            with self._runtime_lock:
                self._app = app

            async def _handle_msg(update, context):
                await self._process_update(update, handler_semaphore)

            # Text AND non-text messages reach the handler: non-text (voice,
            # photo, ...) gets a polite text-only reply instead of silence.
            # ``filters.ALL`` is looked up defensively so minimal fakes that
            # only define ``TEXT`` keep working.
            message_filter = getattr(filters, "ALL", filters.TEXT)
            app.add_handler(MessageHandler(message_filter, _handle_msg))
            loop.run_until_complete(self._run_polling_lifecycle(app, async_stop_event))
        except Exception as exc:
            # A poller that dies (bad token, import/runtime failure) must be
            # visible, but the exception text can quote the bot token (PTB's
            # InvalidToken does), so only a redacted, bounded summary is logged.
            if not self._stop_event.is_set():
                logger.error(
                    "telegram_event stage=poll_loop_failed error_class=%s detail=%s",
                    type(exc).__name__,
                    _kv(redact_telegram_secrets(exc, self._token)),
                )
            logger.debug("Telegram poll loop error", exc_info=True)
            if not self._stop_event.is_set():
                self._status = ChannelStatus.ERROR
        finally:
            with self._runtime_lock:
                self._app = None
                self._async_stop_event = None
                self._loop = None
            if loop is not None and not loop.is_closed():
                asyncio.set_event_loop(None)
                loop.close()
            if self._stop_event.is_set():
                self._status = ChannelStatus.DISCONNECTED

    def _publish_sent(self, channel: str, content: str, conversation_id: str) -> None:
        """Publish a CHANNEL_MESSAGE_SENT event on the bus."""
        destination = str(channel or "").strip() or str(conversation_id or "").strip()
        if self._bus is not None:
            self._bus.publish(
                EventType.CHANNEL_MESSAGE_SENT,
                {
                    "channel": destination,
                    "content": content,
                    "conversation_id": conversation_id,
                },
            )


__all__ = [
    "SendOutcome",
    "TelegramChannel",
    "normalize_telegram_allowlist",
    "is_telegram_sender_allowed",
    "is_telegram_recipient_allowed",
]
