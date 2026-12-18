"""ChannelBridge — unified orchestrator for multi-channel messaging."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from openjarvis.channels._stubs import BaseChannel, ChannelStatus
from openjarvis.channels.telegram import (
    is_telegram_recipient_allowed,
    is_telegram_sender_allowed,
)
from openjarvis.core.events import EventBus, EventType
from openjarvis.core.types import Message, Role
from openjarvis.server.session_store import SessionStore

logger = logging.getLogger(__name__)

_DEFAULT_MAX_LENGTH = 4000
_SMS_MAX_LENGTH = 1600
_EMPTY_RESPONSE_FALLBACK = "לא הצלחתי להפיק תשובה כרגע. אפשר לנסות שוב?"
_OLLAMA_REQUEST_TIMEOUT_SECONDS = 60.0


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
        self._chat_history_cache: Dict[
            tuple[str, str, str],
            list[Dict[str, str]],
        ] = {}
        self._subscribe_notifications()

        for channel in self._channels.values():
            try:
                channel.on_message(self._on_channel_message)
            except Exception:
                logger.debug(
                    "Channel adapter does not support incoming message wiring",
                    exc_info=True,
                )

    # --------------------------------------------------------------
    # Backward-compatible BaseChannel interface
    # --------------------------------------------------------------

    def connect(self) -> None:
        self._subscribe_notifications()
        for ch in self._channels.values():
            ch.connect()
        self._drain_notification_queue()

    def disconnect(self) -> None:
        timer = self._notification_retry_timer
        self._notification_retry_timer = None
        if timer is not None:
            timer.cancel()
        try:
            for ch in self._channels.values():
                try:
                    ch.disconnect()
                except Exception:
                    logger.exception("Channel adapter disconnect failed")
        finally:
            self._unsubscribe_notifications()

    def close(self) -> None:
        self.disconnect()
        self.close_session_store()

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
    ) -> bool:
        """Send text to a native recipient on a named channel adapter."""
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
        sent = ch.send(
            recipient,
            content,
            conversation_id=conversation_id,
            metadata={
                "requester_id": requester_id,
                "chat_id": chat_id,
                "correlation_id": correlation_id,
                "owner_id": owner_id,
            }
            if channel_type == "telegram"
            else {
                "requester_id": requester_id,
                "chat_id": chat_id,
                "correlation_id": correlation_id,
                "owner_id": owner_id,
            },
        )
        return sent

    def on_message(self, handler: Any) -> None:
        """Register an external ChannelMessage callback."""
        self._handlers.append(handler)

    # --------------------------------------------------------------
    # Incoming message handling
    # --------------------------------------------------------------

    def _on_channel_message(self, msg: Any) -> Optional[str]:
        """Route an adapter ChannelMessage through the same chat bridge."""
        metadata = getattr(msg, "metadata", {}) or {}
        update_id = str(
            metadata.get("update_id", "")
            if isinstance(metadata, dict)
            else ""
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
            if update_id:
                claim_update = getattr(
                    self._session_store,
                    "claim_update",
                    None,
                )
                if callable(claim_update):
                    try:
                        if not claim_update("telegram", update_id):
                            return None
                    except Exception:
                        logger.exception("Failed to atomically claim Telegram update")
                        return None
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
            msg.message_id
            or (update_id if msg.channel == "telegram" else "")
            or uuid.uuid4().hex
        ).strip()
        if not sender_allowed:
            return None
        if not owner_id:
            owner_id = requester_principal or authorization_id or sender_id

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
        if not str(response or "").strip():
            return None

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
        self.send_to(
            msg.channel,
            msg.conversation_id or sender_id,
            _normalize_channel_response(response),
            conversation_id=msg.message_id,
            requester_id=requester_principal,
            chat_id=chat_id or msg.conversation_id or sender_id,
            correlation_id=correlation_id,
            owner_id=owner_id,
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
        approval_reply = self._handle_approval_reply(
            stripped,
            requester_id=requester_id or authorization_id or sender_id,
        )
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

    def _handle_approval_reply(
        self,
        content: str,
        requester_id: str = "",
    ) -> Optional[str]:
        """Process WhatsApp approval tokens before normal agent routing."""
        try:
            from openjarvis.tools.proactive_tools import (
                get_store,
                parse_approval_response,
            )

            store = self._approval_store or get_store()
            processed = parse_approval_response(
                content,
                store,
                requester_id=requester_id,
            )
        except Exception:
            logger.exception("Failed to process approval reply")
            return None

        if not processed:
            return None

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

            if self._approval_executor is not None:
                try:
                    if not store.claim_for_execution(
                        action_id,
                        requester_id=requester_id,
                    ):
                        lines.append(f"⚠️ הפעולה {action_id} כבר בביצוע או אינה מאושרת.")
                        continue
                    success, message = self._approval_executor(action)
                except Exception as exc:
                    success, message = False, str(exc)
            else:
                success, message = False, "אין משגר פעולות מאושר"

            if success:
                store.complete_execution(action_id, requester_id=requester_id)
                lines.append(f"✅ הפעולה {action_id} בוצעה: {action.description}")
            else:
                lines.append(f"⚠️ הפעולה {action_id} אושרה אך הביצוע נכשל: {message}")
                store.fail_execution(action_id, requester_id=requester_id)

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
            return self._handle_pending_actions(requester_id=requester_id)

        if cmd in {"/approve", "/deny"} and len(parts) >= 2:
            action_id = parts[1].strip().lower()
            if action_id:
                decision = "כן" if cmd == "/approve" else "לא"
                return self._handle_approval_reply(
                    f"{action_id} {decision}",
                    requester_id=requester_id,
                ) or (
                    f"לא נמצאה פעולה ממתינה עם מזהה {action_id}. "
                    "השתמש ב-/pending לרשימת הפעולות."
                )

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

    def _handle_pending_actions(self, requester_id: str = "") -> str:
        try:
            from openjarvis.tools.proactive_tools import get_store

            store = self._approval_store or get_store()
            pending = store.list_pending(requester_id=requester_id)
        except Exception:
            logger.exception("Failed to list pending actions")
            return "לא הצלחתי לקרוא את רשימת הפעולות הממתינות."
        if not pending:
            return "אין פעולות רגישות ממתינות לאישור."

        lines = ["פעולות ממתינות:"]
        for action in pending:
            lines.append(f"- {action.id}: {action.description}")
        lines.append("אשר/דחה עם: /approve <id> או /deny <id>")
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

    def _resolve_smart_home_alias_query(self, content: str) -> str:
        text = " ".join(str(content or "").lower().strip().split())
        if not text:
            return ""
        negation_markers = ("?", "לא ", "בלי ", "האם ", "אפשר ", "אל ")
        if any(marker in text for marker in negation_markers):
            return ""

        turn_on = any(
            word in text for word in ("הדלק", "תדליק", "הפעל", "תפעיל", "דלק")
        )
        turn_off = any(word in text for word in ("כבה", "תכבה", "כבי", "תכבי"))
        if not (turn_on or turn_off):
            return ""

        entity_id = ""
        domain = "switch"
        service = "turn_on" if turn_on else "turn_off"
        data = ""

        door_alias = any(
            phrase in text for phrase in ("מעל הדלת", "ליד הדלת", "אור בדלת")
        )
        kitchen_led = "פס" in text and "מטבח" in text
        island_led = "אי" in text and ("מעל" in text or "תאורה" in text)
        living_led = "פס" in text and "סלון" in text
        zon = "מזנון" in text and "פס" in text
        garage = "מוסך" in text

        if door_alias:
            entity_id = "switch.mtbkh_channel_1_switch"
        elif kitchen_led:
            entity_id = "switch.mtbkh_channel_3_switch"
        elif island_led:
            entity_id = "switch.mtbkh_channel_2_switch"
        elif living_led:
            entity_id = "switch.slvn_channel_1_switch"
        elif zon:
            entity_id = "switch.smart_plug_socket"
        elif garage:
            entity_id = "light.khnyvn_garage_light"
            domain = "light"

        if not entity_id:
            return ""

        if data:
            data_line = f" data={data}"
        else:
            data_line = ""
        return (
            "בצע פעולה בית חכמה שניתנה בעברית ללא שאלות clarification. "
            f"השתמש בכלי ha_call_service עם domain={domain}, "
            f"service={service}, entity_id={entity_id}{data_line}, "
            "return_response=true ו-wait=true. "
            "אל תשאל או תציע חלופות. לאחר תוצאת הכלי אמת את המצב אם אפשר "
            "וחזור תשובה עברית טבעית וקצרה בלבד. "
            'הדלקה: אמור "הדלקתי את <שם המכשיר בעברית>" '
            "בלבד בלי entity_id או שמות כלי. "
            'כיבוי: אמור "כיביתי את <שם המכשיר בעברית>" בלבד. '
            'כישלון: אמור "לא הצלחתי לבצע את הפעולה כרגע". '
            "אל תשתמש ב-Markdown, JSON או שמות טכניים."
        )

    def _alias_action_verified(
        self,
        alias_query: str,
        tool_results: Any,
    ) -> bool:
        if not isinstance(tool_results, list) or not tool_results:
            return False

        expected_state = ""
        if "service=turn_on" in alias_query:
            expected_state = "on"
        elif "service=turn_off" in alias_query:
            expected_state = "off"
        if not expected_state:
            return False

        entity_match = re.search(
            r"\b(?:light|switch)\.[a-zA-Z0-9_-]+\b",
            alias_query,
        )
        expected_entity_id = entity_match.group(0) if entity_match is not None else ""
        if not expected_entity_id:
            return False

        for tool_result in tool_results:
            if not isinstance(tool_result, dict):
                continue
            if tool_result.get("success") is not True:
                continue
            tool_name = str(tool_result.get("tool_name", "")).strip().lower()
            if not (
                "write" in tool_name
                or "call_service" in tool_name
                or "hassturn" in tool_name
            ):
                continue
            arguments = tool_result.get("arguments", {})
            argument_entity_id = ""
            if isinstance(arguments, dict):
                nested = arguments.get("arguments")
                if isinstance(nested, dict):
                    argument_entity_id = (
                        str(nested.get("entity_id", "")).strip().lower()
                    )
                else:
                    argument_entity_id = (
                        str(arguments.get("entity_id", "")).strip().lower()
                    )
                top_entity_id = str(arguments.get("entity_id", "")).strip().lower()
                nested_entity_id = (
                    str(nested.get("entity_id", "") if isinstance(nested, dict) else "")
                    .strip()
                    .lower()
                )
                if (
                    top_entity_id
                    and nested_entity_id
                    and (top_entity_id != nested_entity_id)
                ):
                    continue
                top_state = str(arguments.get("state", "")).strip().lower()
                nested_state = (
                    str(nested.get("state", "") if isinstance(nested, dict) else "")
                    .strip()
                    .lower()
                )
                if top_state and nested_state and top_state != nested_state:
                    continue
                top_service = str(arguments.get("service", "")).strip().lower()
                nested_service = (
                    str(nested.get("service", "") if isinstance(nested, dict) else "")
                    .strip()
                    .lower()
                )
                if top_service and nested_service and (top_service != nested_service):
                    continue
            if argument_entity_id and argument_entity_id != expected_entity_id:
                continue
            verified_entity_id = _ha_payload_entity_id(tool_result.get("content"))
            if not verified_entity_id:
                continue
            if verified_entity_id != expected_entity_id:
                continue
            verified_state = _ha_payload_state(tool_result.get("content"))
            if verified_state == expected_state:
                return True
        return False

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
        requester_id = str(requester_id or "").strip()
        owner_id = str(owner_id or "").strip() or requester_id
        chat_id = str(
            chat_id
            or (sender_id.rsplit(":chat:", 1)[1] if ":chat:" in sender_id else "")
        ).strip()
        correlation_id = str(correlation_id or uuid.uuid4().hex).strip()
        stored_content = stored_user_content or content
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

        alias_query = self._resolve_smart_home_alias_query(content)
        if alias_query:
            try:
                before_tool_call = (
                    getattr(self._system, "before_tool_call", None)
                    if self._system is not None
                    else None
                )
                set_requester = getattr(before_tool_call, "set_requester", None)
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
                    ):
                        result = (
                            self._system.ask(
                                alias_query,
                                prior_messages=prior_messages,
                                timeout=_OLLAMA_REQUEST_TIMEOUT_SECONDS,
                                requester_id=requester_id,
                                chat_id=chat_id,
                                correlation_id=correlation_id,
                            )
                            if self._system is not None
                            else None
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
            except Exception:
                logger.exception("Smart-home alias routing failed")
                error_msg = _EMPTY_RESPONSE_FALLBACK
                self._session_store.append_message(
                    sender_id,
                    channel_type,
                    "assistant",
                    error_msg,
                    correlation_id=correlation_id,
                    action_outcome="failed",
                    requester_id=requester_id,
                    owner_id=owner_id,
                )
                return error_msg

            tool_results = (
                result.get("tool_results", []) if isinstance(result, dict) else []
            )
            if not self._alias_action_verified(alias_query, tool_results):
                response_text = "לא הצלחתי לבצע את הפעולה כרגע. לא אומתה תוצאת המכשיר."
            else:
                response_text = _normalize_channel_response(response_text)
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
            self._session_store.append_message(
                sender_id,
                channel_type,
                "assistant",
                response_text,
                correlation_id=correlation_id,
                action_outcome=(
                    "verified" if "לא אומתה" not in response_text else "unverified"
                ),
                requester_id=requester_id,
                owner_id=owner_id,
            )
            return response_text

        try:
            get_orchestrator = getattr(self._system, "_get_orchestrator", None)
            if callable(get_orchestrator):
                ha_read = get_orchestrator()._try_home_assistant_read(
                    content,
                    prior_messages=prior_messages,
                )
                if isinstance(ha_read, dict) and ha_read:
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
                    self._session_store.append_message(
                        sender_id,
                        channel_type,
                        "assistant",
                        response_text,
                        correlation_id=correlation_id,
                        action_outcome="verified",
                        requester_id=requester_id,
                        owner_id=owner_id,
                    )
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
                ):
                    result = self._deep_research_agent.run(content)
                response_text = _normalize_channel_response(
                    result.content if hasattr(result, "content") else ""
                )
            except Exception as exc:
                logger.error("DeepResearch agent failed: %s", exc)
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
                tool_results = (
                    result.get("tool_results", []) if isinstance(result, dict) else []
                )
                if not self._general_ha_tool_results_verified(tool_results):
                    response_text = "לא הצלחתי לאמת את תוצאת הפעולה או המכשיר כרגע."
            except Exception:
                logger.exception("Error in JarvisSystem.ask()")
                error_msg = _EMPTY_RESPONSE_FALLBACK
                self._session_store.append_message(
                    sender_id,
                    channel_type,
                    "assistant",
                    error_msg,
                    correlation_id=correlation_id,
                    action_outcome="failed",
                    requester_id=requester_id,
                    owner_id=owner_id,
                )
                return error_msg
        else:
            error_msg = _EMPTY_RESPONSE_FALLBACK
            self._session_store.append_message(
                sender_id,
                channel_type,
                "assistant",
                error_msg,
                correlation_id=correlation_id,
                action_outcome="failed",
                requester_id=requester_id,
                owner_id=owner_id,
            )
            return error_msg

        # Format and possibly truncate
        formatted = self._format_response(
            sender_id,
            channel_type,
            response_text,
            max_length,
            requester_id=requester_id,
            owner_id=owner_id,
        )
        self._session_store.append_message(
            sender_id,
            channel_type,
            "assistant",
            response_text,
            correlation_id=correlation_id,
            action_outcome="responded",
            requester_id=requester_id,
            owner_id=owner_id,
        )
        cached_history.append(
            {"role": "assistant", "content": str(response_text or "")}
        )
        self._chat_history_cache[cache_key] = cached_history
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
            if self._send_notification(
                pref_channel,
                recipient,
                message,
                dedup_key=dedup_key,
                requester_id=target_requester,
                chat_id=recipient if pref_channel == "telegram" else "",
                owner_id=target_owner,
                process_id=event_process_id,
            ):
                delivered_any = True
                with self._notification_lock:
                    self._notification_timestamps[throttle_key] = now
            else:
                self._schedule_notification_retry(30)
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
            if dedup_key and not self._notification_recipient_is_persisted(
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
            )
            if not delivered:
                logger.warning(
                    "Failed to deliver notification to channel=%s recipient=%s",
                    channel_type,
                    sender_id,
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
        """Drain persisted pending notifications, bounded by attempt count."""
        try:
            self._session_store.prune_notification_deliveries(older_than_days=30)
            pending = self._session_store.get_pending_notifications(limit=100)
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
                try:
                    discard = getattr(
                        self._session_store,
                        "discard_notification",
                        None,
                    )
                    if callable(discard):
                        discard(dedup_key)
                    else:
                        self._session_store.mark_notification_status(
                            dedup_key,
                            "failed",
                            error="Notification row belongs to a stale process",
                            retry_delay_seconds=30,
                        )
                except Exception:
                    logger.exception("Unable to discard stale notification")
                continue
            if not self._notification_recipient_is_persisted(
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
            if status and int(status.get("attempts") or 0) < 3:
                retry_needed = True
        if retry_needed:
            self._schedule_notification_retry(30)
