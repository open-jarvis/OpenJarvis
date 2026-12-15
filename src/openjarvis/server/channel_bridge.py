"""ChannelBridge — unified orchestrator for multi-channel messaging."""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any, Dict, List, Optional

from openjarvis.channels._stubs import BaseChannel, ChannelStatus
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


def _normalize_channel_response(response: Any) -> str:
    if isinstance(response, dict):
        response = response.get("content", "")
    text = str(response or "").strip()
    return text if text else _EMPTY_RESPONSE_FALLBACK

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
        self._require_authorized_senders = dict(
            require_authorized_senders or {}
        )
        self._allowed_chat_ids = dict(allowed_chat_ids or {})
        self._allowed_user_ids = dict(allowed_user_ids or {})
        self._approval_store = approval_store
        self._approval_executor = approval_executor
        self._handlers: List[Any] = []
        self._notification_timestamps: Dict[str, float] = {}
        self._notification_lock = threading.Lock()
        self._notifications_subscribed = False
        self._notification_recipients: Dict[str, str] = {}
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

    def disconnect(self) -> None:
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
        logger.warning("No adapter found for channel %s", channel)
        return False

    def send_to(
        self,
        channel_type: str,
        recipient: str,
        content: str,
        *,
        conversation_id: str = "",
    ) -> bool:
        """Send text to a native recipient on a named channel adapter."""
        ch = self._channels.get(channel_type)
        if ch is None:
            logger.warning("No adapter for channel type %s", channel_type)
            return False
        return ch.send(
            recipient,
            content,
            conversation_id=conversation_id,
        )

    def on_message(self, handler: Any) -> None:
        """Register an external ChannelMessage callback."""
        self._handlers.append(handler)

    # --------------------------------------------------------------
    # Incoming message handling
    # --------------------------------------------------------------

    def _on_channel_message(self, msg: Any) -> Optional[str]:
        """Route an adapter ChannelMessage through the same chat bridge."""
        if msg.channel == "telegram":
            sender_id = str(msg.sender or "").strip()
            if not sender_id:
                logger.warning(
                    "Rejecting Telegram update without sender identity"
                )
                return None
            authorization_id = sender_id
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
                        logger.exception(
                            "Failed to atomically claim Telegram update"
                        )
                        return None
            session_sender_id = _telegram_session_key(sender_id, chat_id)
        else:
            sender_id = str(msg.sender or msg.conversation_id or "").strip()
            authorization_id = sender_id
            chat_id = ""
            chat_type = ""
            session_sender_id = sender_id
        if not self._sender_allowed(
            authorization_id,
            msg.channel,
            chat_id=chat_id,
            chat_type=chat_type,
        ):
            return None

        response = self.handle_incoming(
            session_sender_id,
            msg.content,
            msg.channel,
            metadata={"chat_type": chat_type} if chat_type else None,
            max_length=_DEFAULT_MAX_LENGTH,
            authorization_id=authorization_id,
            chat_id=chat_id,
            requester_id=authorization_id,
            correlation_id=str(msg.message_id or ""),
        )
        if not str(response or "").strip():
            return None

        self.send_to(
            msg.channel,
            msg.conversation_id or sender_id,
            _normalize_channel_response(response),
            conversation_id=msg.message_id,
        )
        for handler in self._handlers:
            try:
                handler(msg)
            except Exception:
                logger.exception("ChannelBridge external handler failed")
        return None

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
            if not str(sender_id or "").strip():
                return False
            chat_type = str(chat_type or "").strip().lower()
            allowed_user_ids = {
                str(value).strip()
                for value in str(
                    self._allowed_user_ids.get(channel_type, "")
                ).split(",")
                if str(value).strip()
            }
            allowed_chat_ids = {
                str(value).strip()
                for value in str(
                    self._allowed_chat_ids.get(channel_type, "")
                ).split(",")
                if str(value).strip()
            }
            if (
                chat_type in {"group", "supergroup", "channel"}
                and not allowed_user_ids
            ):
                return False
            if allowed_user_ids or allowed_chat_ids:
                sender_allowed = (
                    str(sender_id).strip() in allowed_user_ids
                    if allowed_user_ids
                    else False
                )
                chat_allowed = (
                    str(chat_id).strip() in allowed_chat_ids
                    if allowed_chat_ids
                    else False
                )
                if allowed_user_ids and allowed_chat_ids:
                    return sender_allowed and chat_allowed
                if allowed_user_ids:
                    return sender_allowed
                if allowed_chat_ids:
                    return chat_allowed

            allowed = {
                str(value).strip()
                for value in str(
                    self._allowed_senders.get(channel_type, "")
                ).split(",")
                if str(value).strip()
            }
            if (
                chat_type in {"group", "supergroup", "channel"}
                and not allowed_user_ids
            ):
                return False
            if (
                self._require_authorized_senders.get(channel_type, False)
                and not allowed
            ):
                return False
            if not allowed:
                return True
            return str(sender_id).strip() in allowed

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
    ) -> str:
        chat_type = str(
            (metadata or {}).get("chat_type", "")
        ).strip()
        if not self._sender_allowed(
            authorization_id or sender_id,
            channel_type,
            chat_id=chat_id,
            chat_type=chat_type,
        ):
            return ""

        session_sender_id = sender_id
        if channel_type == "telegram" and chat_id:
            session_sender_id = _telegram_session_key(
                requester_id or sender_id,
                chat_id,
            )
        self._session_store.get_or_create(session_sender_id, channel_type)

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
            correlation_id=correlation_id,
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
                lines.append(
                    f"🚫 הפעולה {action_id} אינה מורשית למשתמש הנוכחי."
                )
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
                        lines.append(
                            f"⚠️ הפעולה {action_id} כבר בביצוע או אינה מאושרת."
                        )
                        continue
                    success, message = self._approval_executor(action)
                except Exception as exc:
                    success, message = False, str(exc)
            else:
                success, message = False, "אין משגר פעולות מאושר"

            if success:
                store.complete_execution(action_id)
                lines.append(
                    f"✅ הפעולה {action_id} בוצעה: {action.description}"
                )
            else:
                lines.append(
                    f"⚠️ הפעולה {action_id} אושרה אך הביצוע נכשל: {message}"
                )
                store.fail_execution(action_id)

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
    ) -> Optional[str]:
        parts = content.split(None, 2)
        cmd = parts[0].lower().split("@", 1)[0]

        if cmd in {"/start", "/help"}:
            return _HELP_TEXT

        if cmd == "/more":
            return self._handle_more(sender_id, channel_type)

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
            )

        if cmd in {"/history", "/export", "/settings"}:
            if cmd == "/history":
                session = self._session_store.get_or_create(sender_id, channel_type)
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
                )
                self._notification_recipients.pop(
                    notification_sender,
                    None,
                )
                return "Notification preferences cleared for this chat."
            recipient = chat_id or requester_id or sender_id
            self._session_store.set_notification_preference(
                notification_sender,
                channel_type,
                pref,
                recipient=recipient,
            )
            self._notification_recipients[notification_sender] = recipient
            return f"Notifications will be sent to {pref}."

        if cmd == "/unsubscribe":
            self._session_store.clear_notification_preference(
                sender_id,
                channel_type,
            )
            self._notification_recipients.pop(sender_id, None)
            return "Notification preferences cleared for this chat."

        if cmd == "/sessions":
            return self._handle_sessions(sender_id)

        if cmd == "/agents":
            return self._handle_agents_list()

        if cmd == "/agent" and len(parts) >= 2:
            agent_id = parts[1]
            rest = parts[2] if len(parts) > 2 else "status"
            return self._handle_agent_command(agent_id, rest)

        # Unknown commands must not be sent to the model or HA routing.
        return "פקודה לא מוכרת. שלח /help לרשימת הפקודות הזמינות."

    def _handle_more(self, sender_id: str, channel_type: str) -> str:
        session = self._session_store.get_or_create(sender_id, channel_type)
        pending = session.get("pending_response")
        if pending:
            self._session_store.clear_pending_response(sender_id, channel_type)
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
            lines.append(
                f"- {action.id}: {action.description}"
            )
        lines.append("אשר/דחה עם: /approve <id> או /deny <id>")
        return "\n".join(lines)

    def _handle_agents_list(self) -> str:
        if not self._agent_manager:
            return "No agent manager configured."
        agents = self._agent_manager.list_agents()
        if not agents:
            return "No agents currently running."
        lines = []
        for a in agents:
            name = a.get("name", a.get("agent_id", "unknown"))
            status = a.get("status", "unknown")
            lines.append(f"  {name} — {status}")
        return "Running agents:\n" + "\n".join(lines)

    def _handle_agent_command(self, agent_id: str, action: str) -> str:
        if not self._agent_manager:
            return "No agent manager configured."
        action_lower = action.strip().lower()
        if action_lower == "status":
            state = self._agent_manager.get_agent(agent_id)
            if state is None:
                return f"Agent '{agent_id}' not found."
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
        result = self._agent_manager.send_message(agent_id, action)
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
            word in text
            for word in ("הדלק", "תדליק", "הפעל", "תפעיל", "דלק")
        )
        turn_off = any(
            word in text
            for word in ("כבה", "תכבה", "כבי", "תכבי")
        )
        if not (turn_on or turn_off):
            return ""

        entity_id = ""
        domain = "switch"
        service = "turn_on" if turn_on else "turn_off"
        data = ""

        door_alias = any(
            phrase in text
            for phrase in ("מעל הדלת", "ליד הדלת", "אור בדלת")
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
            "הדלקה: אמור \"הדלקתי את <שם המכשיר בעברית>\" "
            "בלבד בלי entity_id או שמות כלי. "
            "כיבוי: אמור \"כיביתי את <שם המכשיר בעברית>\" בלבד. "
            "כישלון: אמור \"לא הצלחתי לבצע את הפעולה כרגע\". "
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
        expected_entity_id = (
            entity_match.group(0) if entity_match is not None else ""
        )
        if not expected_entity_id:
            return False

        def find_verified_entity_id(value: Any) -> str:
            if isinstance(value, dict):
                for key in ("entity_id", "verified_entity_id"):
                    entity_id = value.get(key)
                    if entity_id is not None:
                        return str(entity_id).strip().lower()
                for nested in value.values():
                    nested_entity_id = find_verified_entity_id(nested)
                    if nested_entity_id:
                        return nested_entity_id
            elif isinstance(value, list):
                for nested in value:
                    nested_entity_id = find_verified_entity_id(nested)
                    if nested_entity_id:
                        return nested_entity_id
            elif isinstance(value, str):
                try:
                    parsed = json.loads(value)
                except (json.JSONDecodeError, TypeError):
                    return ""
                if isinstance(parsed, (dict, list)):
                    return find_verified_entity_id(parsed)
            return ""

        def find_verified_state(value: Any) -> str:
            if isinstance(value, dict):
                for key in ("verified_state", "state"):
                    state = value.get(key)
                    if state is not None:
                        return str(state).strip().lower()
                for nested in value.values():
                    nested_state = find_verified_state(nested)
                    if nested_state:
                        return nested_state
            elif isinstance(value, list):
                for nested in value:
                    nested_state = find_verified_state(nested)
                    if nested_state:
                        return nested_state
            elif isinstance(value, str):
                try:
                    parsed = json.loads(value)
                except (json.JSONDecodeError, TypeError):
                    return ""
                if isinstance(parsed, (dict, list)):
                    return find_verified_state(parsed)
            return ""

        for tool_result in tool_results:
            if not isinstance(tool_result, dict):
                continue
            if tool_result.get("success") is not True:
                continue
            tool_name = str(
                tool_result.get("tool_name", "")
            ).strip().lower()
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
                    argument_entity_id = str(
                        nested.get("entity_id", "")
                    ).strip().lower()
                else:
                    argument_entity_id = str(
                        arguments.get("entity_id", "")
                    ).strip().lower()
            if argument_entity_id and argument_entity_id != expected_entity_id:
                continue
            verified_entity_id = find_verified_entity_id(
                tool_result.get("content")
            )
            if (
                verified_entity_id
                and verified_entity_id != expected_entity_id
            ):
                continue
            verified_state = find_verified_state(tool_result.get("content"))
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
            if "write" not in tool_name and "call_service" not in tool_name:
                continue

            expected_state = ""
            argument_entity_id = ""
            arguments = tool_result.get("arguments", {})
            if isinstance(arguments, dict):
                nested = arguments.get("arguments")
                if isinstance(nested, dict):
                    service = str(nested.get("service", "")).strip().lower()
                    argument_entity_id = str(
                        nested.get("entity_id", "")
                    ).strip().lower()
                    if service == "turn_on":
                        expected_state = "on"
                    elif service == "turn_off":
                        expected_state = "off"
                else:
                    service = str(arguments.get("service", "")).strip().lower()
                    argument_entity_id = str(
                        arguments.get("entity_id", "")
                    ).strip().lower()
                    if service == "turn_on":
                        expected_state = "on"
                    elif service == "turn_off":
                        expected_state = "off"

            content = tool_result.get("content")
            parsed: Any = content
            if isinstance(content, str):
                try:
                    parsed = json.loads(content)
                except (json.JSONDecodeError, TypeError):
                    parsed = {}

            def find_entity(value: Any) -> str:
                if isinstance(value, dict):
                    for key in ("entity_id", "verified_entity_id"):
                        entity_id = value.get(key)
                        if entity_id is not None:
                            return str(entity_id).strip().lower()
                    for nested in value.values():
                        nested_entity = find_entity(nested)
                        if nested_entity:
                            return nested_entity
                elif isinstance(value, list):
                    for nested in value:
                        nested_entity = find_entity(nested)
                        if nested_entity:
                            return nested_entity
                return ""

            if not argument_entity_id:
                return False
            verified_entity_id = find_entity(parsed)
            if verified_entity_id and verified_entity_id != argument_entity_id:
                return False

            def find_state(value: Any) -> str:
                if isinstance(value, dict):
                    for key in ("verified_state", "state"):
                        state = value.get(key)
                        if state is not None:
                            return str(state).strip().lower()
                    for nested in value.values():
                        nested_state = find_state(nested)
                        if nested_state:
                            return nested_state
                elif isinstance(value, list):
                    for nested in value:
                        nested_state = find_state(nested)
                        if nested_state:
                            return nested_state
                return ""

            if isinstance(parsed, (dict, list)):
                verified_state = find_state(parsed)
                verified_states = {
                    "on",
                    "off",
                    "open",
                    "closed",
                    "locked",
                    "unlocked",
                }
                if verified_state not in verified_states:
                    return False
                if expected_state and verified_state != expected_state:
                    return False
            else:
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
    ) -> str:
        stored_content = stored_user_content or content
        self._session_store.append_message(
            sender_id,
            channel_type,
            "user",
            stored_content,
            correlation_id=correlation_id,
        )

        session = self._session_store.get_or_create(sender_id, channel_type)
        history = session.get("conversation_history", [])
        prior_messages: List[Message] = []
        for item in history[:-1]:  # exclude the message we just appended
            try:
                role = Role(item.get("role", "user"))
            except (TypeError, ValueError):
                role = Role.USER
            prior_messages.append(
                Message(role=role, content=str(item.get("content", "")))
            )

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
                approval_tools = list(
                    getattr(self._system, "tools", []) or []
                )
                approval_tools.extend(
                    getattr(self._system, "mcp_tools", []) or []
                )
                for approval_tool in approval_tools:
                    set_tool_requester = getattr(
                        approval_tool,
                        "set_requester",
                        None,
                    )
                    if callable(set_tool_requester):
                        set_tool_requester(requester_id)
                try:
                    result = (
                        self._system.ask(
                            alias_query,
                            prior_messages=prior_messages,
                            timeout=_OLLAMA_REQUEST_TIMEOUT_SECONDS,
                            requester_id=requester_id,
                            chat_id=(
                                sender_id.rsplit(":chat:", 1)[1]
                                if ":chat:" in sender_id
                                else ""
                            ),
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
                )
                return error_msg

            tool_results = (
                result.get("tool_results", [])
                if isinstance(result, dict)
                else []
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
                    "verified"
                    if "לא אומתה" not in response_text
                    else "unverified"
                ),
            )
            return response_text

        # Try DeepResearchAgent first
        if self._deep_research_agent is not None:
            try:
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
                approval_tools = list(
                    getattr(self._system, "tools", []) or []
                )
                approval_tools.extend(
                    getattr(self._system, "mcp_tools", []) or []
                )
                for approval_tool in approval_tools:
                    set_tool_requester = getattr(
                        approval_tool,
                        "set_requester",
                        None,
                    )
                    if callable(set_tool_requester):
                        set_tool_requester(requester_id)
                try:
                    result = self._system.ask(
                        content,
                        prior_messages=prior_messages,
                        timeout=_OLLAMA_REQUEST_TIMEOUT_SECONDS,
                        requester_id=requester_id,
                        chat_id=(
                            sender_id.rsplit(":chat:", 1)[1]
                            if ":chat:" in sender_id
                            else ""
                        ),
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
                    result.get("tool_results", [])
                    if isinstance(result, dict)
                    else []
                )
                if not self._general_ha_tool_results_verified(tool_results):
                    response_text = (
                        "לא הצלחתי לאמת את תוצאת הפעולה או המכשיר כרגע."
                    )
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
            )
            return error_msg

        # Format and possibly truncate
        formatted = self._format_response(
            sender_id, channel_type, response_text, max_length
        )
        self._session_store.append_message(
            sender_id,
            channel_type,
            "assistant",
            response_text,
            correlation_id=correlation_id,
            action_outcome="responded",
        )
        return formatted

    def _format_response(
        self,
        sender_id: str,
        channel_type: str,
        response: str,
        max_length: int,
    ) -> str:
        if len(response) <= max_length:
            return response
        # Truncate and store full response for /more retrieval
        truncation_notice = "\n\n... (reply /more for full response)"
        cut_at = max_length - len(truncation_notice)
        truncated = response[:cut_at] + truncation_notice
        self._session_store.set_pending_response(sender_id, channel_type, response)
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
        event_key = str(event.event_type)
        now = time.time()

        # Rate limit: max 1 per event type per 5 minutes
        with self._notification_lock:
            last = self._notification_timestamps.get(event_key, 0)
            if now - last < 300:
                return

        message = self._format_notification(event)
        if not message:
            return

        targets = self._session_store.get_notification_targets()
        delivered_any = False
        for target in targets:
            pref_channel = target["preferred_notification_channel"]
            sender_id = target["sender_id"]
            recipient = (
                self._notification_recipients.get(sender_id)
                or target.get("notification_recipient")
                or sender_id
            )
            if (
                pref_channel == "telegram"
                and str(recipient).startswith("telegram:user:")
                and ":chat:" in str(recipient)
            ):
                recipient = str(recipient).rsplit(":chat:", 1)[1]
            if self._send_notification(
                pref_channel,
                recipient,
                message,
            ):
                delivered_any = True
        if delivered_any:
            with self._notification_lock:
                self._notification_timestamps[event_key] = now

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
    ) -> bool:
        try:
            delivered = self.send_to(channel_type, sender_id, message)
            if not delivered:
                logger.warning(
                    "Failed to deliver notification to channel=%s recipient=%s",
                    channel_type,
                    sender_id,
                )
                return False
            return True
        except Exception:
            logger.exception("Failed to send notification to %s", channel_type)
            return False
