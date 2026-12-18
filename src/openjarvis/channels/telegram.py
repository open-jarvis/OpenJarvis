"""TelegramChannel — native Telegram Bot API adapter."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional

from openjarvis.channels._stubs import (
    BaseChannel,
    ChannelHandler,
    ChannelMessage,
    ChannelStatus,
)
from openjarvis.core.events import EventBus, EventType
from openjarvis.core.registry import ChannelRegistry

logger = logging.getLogger(__name__)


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
        self._status = ChannelStatus.DISCONNECTED
        self._listener_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._active_handler_tasks: set[asyncio.Task] = set()
        self._active_handler_threads: set[threading.Thread] = set()
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._session_locks_lock = threading.Lock()
        self._processed_update_ids: set[str] = set()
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
        """Send a message to a Telegram chat via the Bot API."""
        self._last_send_status = {
            "success": False,
            "partial": False,
            "delivered_chunks": 0,
            "total_chunks": 0,
        }
        delivered_chunks = 0
        total_chunks = 0
        if not self._token:
            logger.warning("Cannot send: no Telegram bot token")
            return False
        if not str(content or "").strip():
            return False

        try:
            import httpx

            _TELEGRAM_MAX_LEN = 4096
            url = f"https://api.telegram.org/bot{self._token}/sendMessage"

            def post_with_429_retry(payload: Dict[str, Any]) -> Any:
                response = httpx.post(url, json=payload, timeout=10.0)
                retries = 0
                while response.status_code == 429 and retries < 2:
                    retry_after = response.headers.get("Retry-After")
                    try:
                        delay = min(float(retry_after), 5.0) if retry_after else 1.0
                    except (TypeError, ValueError):
                        delay = 1.0
                    time.sleep(delay)
                    retries += 1
                    response = httpx.post(url, json=payload, timeout=10.0)
                return response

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
                return False
            if not is_telegram_recipient_allowed(
                chat_id,
                allowed_chat_ids=self._allowed_chat_ids,
                allowed_user_ids=self._allowed_user_ids,
                allowed_senders=self._allowed_senders,
            ):
                logger.warning("Refusing Telegram send to recipient outside allowlist")
                return False
            reply_to = conversation_id if (channel and conversation_id) else ""
            chunks = []
            remaining = str(content or "")
            while remaining:
                chunks.append(remaining[:_TELEGRAM_MAX_LEN])
                remaining = remaining[_TELEGRAM_MAX_LEN:]
            if not chunks:
                # Empty content wraps to an empty chunk list -- there is
                # nothing to send, so this must not fall through to the
                # success path below and report a message that was never
                # transmitted (#783).
                return False
            total_chunks = len(chunks)
            for chunk in chunks:
                payload: Dict[str, Any] = {
                    "chat_id": chat_id,
                    "text": chunk,
                }
                if self._parse_mode:
                    payload["parse_mode"] = self._parse_mode
                if reply_to:
                    payload["reply_to_message_id"] = reply_to

                resp = post_with_429_retry(payload)
                if resp.status_code >= 300:
                    # Telegram rejects unparseable Markdown (lone asterisks,
                    # unclosed code fences, unescaped snake_case
                    # identifiers, etc.) with a 400 naming the cause in the
                    # response body. Retry once as plain text instead of
                    # dropping the message outright (#783).
                    parse_error = resp.status_code == 400 and any(
                        marker in resp.text.lower()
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
                    if self._parse_mode and parse_error:
                        logger.warning(
                            "Telegram rejected Markdown formatting, "
                            "retrying as plain text: %s",
                            resp.text,
                        )
                        plain_payload = {
                            k: v for k, v in payload.items() if k != "parse_mode"
                        }
                        resp = post_with_429_retry(plain_payload)
                    if resp.status_code >= 300:
                        logger.warning(
                            "Telegram API returned status %d: %s",
                            resp.status_code,
                            resp.text,
                        )
                        self._last_send_status = {
                            "success": False,
                            "partial": delivered_chunks > 0,
                            "delivered_chunks": delivered_chunks,
                            "total_chunks": len(chunks),
                        }
                        return False
                    delivered_chunks += 1
                else:
                    delivered_chunks += 1
            self._publish_sent(chat_id, content, conversation_id)
            self._last_send_status = {
                "success": True,
                "partial": False,
                "delivered_chunks": delivered_chunks,
                "total_chunks": len(chunks),
            }
            return True
        except Exception:
            logger.debug("Telegram send failed", exc_info=True)
            self._last_send_status = {
                "success": False,
                "partial": delivered_chunks > 0,
                "delivered_chunks": delivered_chunks,
                "total_chunks": total_chunks,
            }
            return False

    def status(self) -> ChannelStatus:
        """Return the current connection status."""
        return self._status

    def list_channels(self) -> List[str]:
        """Return available channel identifiers."""
        return ["telegram"]

    def on_message(self, handler: ChannelHandler) -> None:
        """Register a callback for incoming messages."""
        self._handlers.append(handler)

    def get_last_send_status(self) -> dict[str, Any]:
        """Return delivery accounting for the latest send attempt."""
        return dict(self._last_send_status)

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
            if len(self._processed_update_ids) >= 10000:
                self._processed_update_ids.pop()
            self._processed_update_ids.add(update_id)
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
        if cm.conversation_id and self._token:
            threading.Thread(
                target=self._signal_processing,
                args=(str(cm.conversation_id), str(cm.message_id or ""), done),
                daemon=True,
            ).start()
        try:
            for handler in self._handlers:
                try:
                    handler(cm)
                except Exception:
                    logger.exception("Telegram handler error")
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
                            BotCommand("start", "הפעל את Jarvis"),
                            BotCommand("help", "רשימת פקודות"),
                            BotCommand("status", "סיכום מצב הבית החכם"),
                            BotCommand("lights", "מצב נורות ותאורה"),
                            BotCommand("climate", "מצב מזגנים וטמפרטורות"),
                            BotCommand("security", "מצב אזעקה וחיישנים"),
                            BotCommand("pending", "פעולות ממתינות לאישור"),
                            BotCommand("approve", "אשר פעולה לפי מזהה"),
                            BotCommand("deny", "דחה פעולה לפי מזהה"),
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
                updater.start_polling(drop_pending_updates=False),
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
                msg = update.message
                if msg is None:
                    return
                chat_type = str(getattr(getattr(msg, "chat", None), "type", "") or "")
                update_id = str(getattr(update, "update_id", "") or "").strip()
                message_id = str(getattr(msg, "message_id", "") or "").strip()
                sender_id = str(getattr(msg.from_user, "id", "") or "").strip()
                chat_id = str(getattr(msg.chat, "id", "") or "").strip()
                if not self._claim_update_id(update_id):
                    return
                cm = ChannelMessage(
                    channel="telegram",
                    sender=sender_id,
                    content=msg.text or "",
                    message_id=message_id,
                    conversation_id=chat_id,
                    metadata={
                        "chat_type": chat_type,
                        "update_id": update_id,
                    },
                )
                # Enforce chat and immutable-sender allowlists separately.
                if not self._is_update_allowed(
                    cm.conversation_id,
                    cm.sender,
                    chat_type,
                ):
                    logger.debug(
                        "Ignoring Telegram message outside chat/sender allowlist",
                    )
                    return
                session_key = f"{cm.channel}:{cm.sender}:{cm.conversation_id}"
                session_lock = self._get_session_lock(session_key)
                await self._handle_channel_message(
                    cm,
                    session_lock,
                    handler_semaphore,
                )

            app.add_handler(MessageHandler(filters.TEXT, _handle_msg))
            loop.run_until_complete(self._run_polling_lifecycle(app, async_stop_event))
        except Exception:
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
    "TelegramChannel",
    "normalize_telegram_allowlist",
    "is_telegram_sender_allowed",
    "is_telegram_recipient_allowed",
]
