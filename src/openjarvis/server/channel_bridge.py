"""ChannelBridge — unified orchestrator for multi-channel messaging."""

from __future__ import annotations

import logging
import time
import threading
from typing import Any, Dict, List, Optional

from openjarvis.channels._stubs import BaseChannel, ChannelStatus
from openjarvis.core.events import EventBus, EventType
from openjarvis.core.types import Message, Role
from openjarvis.server.session_store import SessionStore

logger = logging.getLogger(__name__)

_DEFAULT_MAX_LENGTH = 4000
_SMS_MAX_LENGTH = 1600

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
        self._approval_store = approval_store
        self._approval_executor = approval_executor
        self._handlers: List[Any] = []
        self._notification_timestamps: Dict[str, float] = {}
        self._notification_lock = threading.Lock()
        self._notifications_subscribed = False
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
        sender_id = (
            msg.conversation_id
            if msg.channel == "telegram"
            else msg.sender or msg.conversation_id
        )
        authorization_id = (
            msg.conversation_id
            if msg.channel == "telegram"
            else sender_id
        )
        if not self._sender_allowed(authorization_id, msg.channel):
            return None

        response = self.handle_incoming(
            sender_id,
            msg.content,
            msg.channel,
            max_length=_DEFAULT_MAX_LENGTH,
            authorization_id=(
                msg.conversation_id
                if msg.channel == "telegram"
                else None
            ),
        )
        if not response:
            return None

        self.send_to(
            msg.channel,
            msg.conversation_id or sender_id,
            response,
            conversation_id=msg.message_id,
        )
        for handler in self._handlers:
            try:
                handler(msg)
            except Exception:
                logger.exception("ChannelBridge external handler failed")
        return None

    def _sender_allowed(self, sender_id: str, channel_type: str) -> bool:
        """Apply a channel-specific sender allowlist, when configured."""
        from openjarvis.smart_home.auth import is_sender_allowed

        if channel_type == "telegram":
            allowed = {
                str(value).strip()
                for value in str(
                    self._allowed_senders.get(channel_type, "")
                ).split(",")
                if str(value).strip()
            }
            if self._require_authorized_senders.get(channel_type, False) and not allowed:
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
    ) -> str:
        if not self._sender_allowed(
            authorization_id or sender_id,
            channel_type,
        ):
            return ""

        self._session_store.get_or_create(sender_id, channel_type)

        # Command routing
        stripped = content.strip()
        approval_reply = self._handle_approval_reply(stripped)
        if approval_reply is not None:
            return approval_reply

        if stripped.startswith("/"):
            result = self._handle_command(sender_id, stripped, channel_type)
            if result is not None:
                return result

        # Regular chat — route to JarvisSystem.ask()
        return self._handle_chat(sender_id, stripped, channel_type, max_length)

    def _handle_approval_reply(self, content: str) -> Optional[str]:
        """Process WhatsApp approval tokens before normal agent routing."""
        try:
            from openjarvis.tools.approval_store import (
                STATUS_APPROVED,
                STATUS_EXECUTED,
            )
            from openjarvis.tools.proactive_tools import (
                get_store,
                parse_approval_response,
            )

            store = self._approval_store or get_store()
            processed = parse_approval_response(content, store)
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

            if not approved:
                lines.append(f"🚫 הפעולה {action_id} נדחתה.")
                continue

            if self._approval_executor is not None:
                try:
                    if not store.claim_for_execution(action_id):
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
                "תן סיכום קצר בעברית של מצב הבית החכם: תאורה, מזגנים, אזעקה וחיישנים חשובים. בדוק מצב אמיתי דרך הכלים ואל תציג פעולה כבוצעה.",
                channel_type,
                _DEFAULT_MAX_LENGTH,
            )

        if cmd == "/lights":
            return self._handle_chat(
                sender_id,
                "בדוק ודווח בעברית קצרה מהם מצבי הנורות והמפסקים הדומיננטיים בבית. אל תשנה שום מצב.",
                channel_type,
                _DEFAULT_MAX_LENGTH,
            )

        if cmd == "/climate":
            return self._handle_chat(
                sender_id,
                "בדוק ודווח בעברית קצרה את מצבי המזגנים והטמפרטורות הזמינות בבית. אל תשנה שום ערך.",
                channel_type,
                _DEFAULT_MAX_LENGTH,
            )

        if cmd == "/security":
            return self._handle_chat(
                sender_id,
                "בדוק ודווח בעברית קצרה את מצב אזעקת הבית, מנעולים אם קיימים, דלתות וחיישני תנועה/מים/עשן. אל תבצע שינוי.",
                channel_type,
                _DEFAULT_MAX_LENGTH,
            )

        if cmd == "/pending":
            return self._handle_pending_actions()

        if cmd in {"/approve", "/deny"} and len(parts) >= 2:
            action_id = parts[1].strip().lower()
            if action_id:
                decision = "כן" if cmd == "/approve" else "לא"
                return self._handle_approval_reply(f"{action_id} {decision}") or (
                    f"לא נמצאה פעולה ממתינה עם מזהה {action_id}. "
                    "השתמש ב-/pending לרשימת הפעולות."
                )

        if cmd == "/notify" and len(parts) >= 2:
            pref = parts[1]
            if pref.lower() in {"none", "off", "clear", "unsubscribe"}:
                self._session_store.clear_notification_preference(
                    sender_id,
                    channel_type,
                )
                return "Notification preferences cleared for this chat."
            self._session_store.set_notification_preference(
                sender_id, channel_type, pref
            )
            return f"Notifications will be sent to {pref}."

        if cmd == "/unsubscribe":
            self._session_store.clear_notification_preference(
                sender_id,
                channel_type,
            )
            return "Notification preferences cleared for this chat."

        if cmd == "/sessions":
            return self._handle_sessions(sender_id)

        if cmd == "/agents":
            return self._handle_agents_list()

        if cmd == "/agent" and len(parts) >= 2:
            agent_id = parts[1]
            rest = parts[2] if len(parts) > 2 else "status"
            return self._handle_agent_command(agent_id, rest)

        # Unknown command — fall through to chat
        return None

    def _handle_more(self, sender_id: str, channel_type: str) -> str:
        session = self._session_store.get_or_create(sender_id, channel_type)
        pending = session.get("pending_response")
        if pending:
            self._session_store.clear_pending_response(sender_id, channel_type)
            return pending
        return "No pending response."

    def _handle_pending_actions(self) -> str:
        try:
            from openjarvis.tools.proactive_tools import get_store

            store = self._approval_store or get_store()
            pending = store.list_pending()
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
        if any(marker in text for marker in ("?", "לא ", "בלי ", "האם ", "אפשר ", "אל ")):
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
            "הדלקה: אמור \"הדלקתי את <שם המכשיר בעברית>\" בלבד בלי entity_id או שמות כלי. "
            "כיבוי: אמור \"כיביתי את <שם המכשיר בעברית>\" בלבד. "
            "כישלון: אמור \"לא הצלחתי לבצע את הפעולה כרגע\". "
            "אל תשתמש ב-Markdown, JSON או שמות טכניים."
        )

    def _handle_chat(
        self,
        sender_id: str,
        content: str,
        channel_type: str,
        max_length: int,
    ) -> str:
        self._session_store.append_message(sender_id, channel_type, "user", content)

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
                result = (
                    self._system.ask(
                        alias_query,
                        prior_messages=prior_messages,
                    )
                    if self._system is not None
                    else None
                )
                response_text = (
                    result.get("content", str(result))
                    if isinstance(result, dict)
                    else str(result or "")
                )
            except Exception:
                logger.exception("Smart-home alias routing failed")
                error_msg = "Sorry, I couldn't process that smart-home command right now."
                self._session_store.append_message(
                    sender_id, channel_type, "assistant", error_msg
                )
                return error_msg

            if not response_text:
                response_text = "לא התקבלה תשובה מכלי הבית החכם."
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
            )
            return response_text

        # Try DeepResearchAgent first
        if self._deep_research_agent is not None:
            try:
                result = self._deep_research_agent.run(content)
                response_text = result.content or "No results found."
            except Exception as exc:
                logger.error("DeepResearch agent failed: %s", exc)
                response_text = f"Research error: {exc}"
        elif self._system is not None:
            try:
                result = self._system.ask(
                    content,
                    prior_messages=prior_messages,
                )
                response_text = result.get("content", str(result))
            except Exception:
                logger.exception("Error in JarvisSystem.ask()")
                error_msg = (
                    "Sorry, I couldn't process that right now. Try again in a moment."
                )
                self._session_store.append_message(
                    sender_id, channel_type, "assistant", error_msg
                )
                return error_msg
        else:
            error_msg = (
                "Sorry, I couldn't process that right now. Try again in a moment."
            )
            self._session_store.append_message(
                sender_id, channel_type, "assistant", error_msg
            )
            return error_msg

        # Format and possibly truncate
        formatted = self._format_response(
            sender_id, channel_type, response_text, max_length
        )
        self._session_store.append_message(
            sender_id, channel_type, "assistant", response_text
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
            self._notification_timestamps[event_key] = now

        message = self._format_notification(event)
        if not message:
            return

        targets = self._session_store.get_notification_targets()
        for target in targets:
            pref_channel = target["preferred_notification_channel"]
            sender_id = target["sender_id"]
            self._send_notification(pref_channel, sender_id, message)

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
    ) -> None:
        try:
            delivered = self.send_to(channel_type, sender_id, message)
            if not delivered:
                logger.warning(
                    "Failed to deliver notification to channel=%s recipient=%s",
                    channel_type,
                    sender_id,
                )
        except Exception:
            logger.exception("Failed to send notification to %s", channel_type)
