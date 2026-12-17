"""SlackChannel — native Slack Web API adapter."""

from __future__ import annotations

import logging
import os
import threading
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


@ChannelRegistry.register("slack")
class SlackChannel(BaseChannel):
    """Native Slack channel adapter using the Slack Web API.

    Parameters
    ----------
    bot_token:
        Slack Bot User OAuth Token.  Falls back to ``SLACK_BOT_TOKEN`` env var.
    app_token:
        Slack App-Level Token for Socket Mode.  Falls back to
        ``SLACK_APP_TOKEN`` env var.
    bus:
        Optional event bus for publishing channel events.
    """

    channel_id = "slack"

    def __init__(
        self,
        bot_token: str = "",
        *,
        app_token: str = "",
        bus: Optional[EventBus] = None,
        allowed_user_ids: str = "",
        allowed_channel_ids: str = "",
        allowed_dm_ids: str = "",
        allowed_group_ids: str = "",
    ) -> None:
        self._token = bot_token or os.environ.get("SLACK_BOT_TOKEN", "")
        self._app_token = app_token or os.environ.get("SLACK_APP_TOKEN", "")
        self._bus = bus
        self._allowed_users = {
            str(value).strip()
            for value in str(
                allowed_user_ids or os.environ.get("SLACK_ALLOWED_USER_IDS", "")
            ).split(",")
            if str(value).strip()
        }
        self._allowed_channels = {
            str(value).strip()
            for value in str(
                allowed_channel_ids or os.environ.get("SLACK_ALLOWED_CHANNEL_IDS", "")
            ).split(",")
            if str(value).strip()
        }
        self._allowed_dms = {
            str(value).strip()
            for value in str(
                allowed_dm_ids or os.environ.get("SLACK_ALLOWED_DM_IDS", "")
            ).split(",")
            if str(value).strip()
        }
        self._allowed_groups = {
            str(value).strip()
            for value in str(
                allowed_group_ids or os.environ.get("SLACK_ALLOWED_GROUP_IDS", "")
            ).split(",")
            if str(value).strip()
        }
        self._handlers: List[ChannelHandler] = []
        self._status = ChannelStatus.DISCONNECTED
        self._listener_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

    # -- connection lifecycle ---------------------------------------------------

    def connect(self) -> None:
        """Start listening for incoming messages via Slack Socket Mode."""
        if not self._token:
            logger.warning("No Slack bot token configured")
            self._status = ChannelStatus.ERROR
            return

        self._stop_event.clear()
        self._status = ChannelStatus.CONNECTING

        try:
            from slack_sdk.socket_mode import SocketModeClient  # noqa: F401

            if not self._app_token:
                logger.info("No app token for Socket Mode; send-only mode")
                self._status = ChannelStatus.CONNECTED
                return
            if not any(
                (
                    self._allowed_users,
                    self._allowed_channels,
                    self._allowed_dms,
                    self._allowed_groups,
                )
            ):
                logger.error(
                    "Slack Socket Mode requires an explicit user/channel allowlist"
                )
                self._status = ChannelStatus.ERROR
                return

            self._listener_thread = threading.Thread(
                target=self._socket_mode_loop,
                daemon=True,
            )
            self._listener_thread.start()
            self._status = ChannelStatus.CONNECTED
            logger.info("Slack channel connected (Socket Mode)")
        except ImportError:
            logger.info("slack-sdk not installed; send-only mode")
            self._status = ChannelStatus.CONNECTED

    def disconnect(self) -> None:
        """Stop the listener thread."""
        self._stop_event.set()
        if self._listener_thread is not None:
            self._listener_thread.join(timeout=5.0)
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
        """Send a message to a Slack channel via the Web API."""
        if not self._token:
            logger.warning("Cannot send: no Slack bot token")
            return False

        try:
            import httpx

            url = "https://slack.com/api/chat.postMessage"
            headers = {
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
            }
            payload: Dict[str, Any] = {
                "channel": channel,
                "text": content,
            }
            if conversation_id:
                payload["thread_ts"] = conversation_id

            resp = httpx.post(
                url,
                json=payload,
                headers=headers,
                timeout=10.0,
            )
            if resp.status_code < 300:
                data = resp.json()
                if data.get("ok"):
                    self._publish_sent(channel, content, conversation_id)
                    return True
                logger.warning("Slack API error: %s", data.get("error"))
                return False
            logger.warning(
                "Slack API returned status %d",
                resp.status_code,
            )
            return False
        except Exception:
            logger.debug("Slack send failed", exc_info=True)
            return False

    def status(self) -> ChannelStatus:
        """Return the current connection status."""
        return self._status

    def list_channels(self) -> List[str]:
        """Return available channel identifiers."""
        return ["slack"]

    def on_message(self, handler: ChannelHandler) -> None:
        """Register a callback for incoming messages."""
        self._handlers.append(handler)

    # -- internal helpers -------------------------------------------------------

    def _socket_mode_loop(self) -> None:
        """Run Slack Socket Mode client in a background thread."""
        try:
            from slack_sdk.socket_mode import SocketModeClient
            from slack_sdk.socket_mode.request import SocketModeRequest
            from slack_sdk.socket_mode.response import SocketModeResponse
            from slack_sdk.web import WebClient

            client = SocketModeClient(
                app_token=self._app_token,
                web_client=WebClient(token=self._token),
            )

            def _handle_event(client_obj, req: SocketModeRequest):
                if req.type == "events_api":
                    event = req.payload.get("event", {})
                    if event.get("type") == "message" and "subtype" not in event:
                        channel_id = str(event.get("channel") or "").strip()
                        sender_id = str(event.get("user") or "").strip()
                        chat_type = str(event.get("channel_type") or "").strip()
                        if not chat_type:
                            chat_type = "dm" if channel_id.startswith("D") else "group"
                        if not sender_id:
                            client_obj.send_socket_mode_response(
                                SocketModeResponse(envelope_id=req.envelope_id)
                            )
                            return
                        if self._allowed_users and sender_id not in self._allowed_users:
                            client_obj.send_socket_mode_response(
                                SocketModeResponse(envelope_id=req.envelope_id)
                            )
                            return
                        if (
                            self._allowed_channels
                            and channel_id not in self._allowed_channels
                        ):
                            client_obj.send_socket_mode_response(
                                SocketModeResponse(envelope_id=req.envelope_id)
                            )
                            return
                        if chat_type in {"dm", "direct", "im"}:
                            if (
                                self._allowed_dms
                                and channel_id not in self._allowed_dms
                            ):
                                client_obj.send_socket_mode_response(
                                    SocketModeResponse(envelope_id=req.envelope_id)
                                )
                                return
                        elif chat_type in {"group", "channel", "mpim"}:
                            if (
                                self._allowed_groups
                                and channel_id not in self._allowed_groups
                            ):
                                client_obj.send_socket_mode_response(
                                    SocketModeResponse(envelope_id=req.envelope_id)
                                )
                                return
                        else:
                            client_obj.send_socket_mode_response(
                                SocketModeResponse(envelope_id=req.envelope_id)
                            )
                        cm = ChannelMessage(
                            channel="slack",
                            sender=event.get("user", ""),
                            content=event.get("text", ""),
                            message_id=event.get("ts", ""),
                            conversation_id=channel_id,
                            metadata={
                                "chat_type": chat_type,
                                "sender": str(event.get("user") or "").strip(),
                            },
                        )
                        for handler in self._handlers:
                            try:
                                handler(cm)
                            except Exception:
                                logger.exception("Slack handler error")
                        if self._bus is not None:
                            self._bus.publish(
                                EventType.CHANNEL_MESSAGE_RECEIVED,
                                {
                                    "channel": cm.channel,
                                    "sender": cm.sender,
                                    "content": cm.content,
                                    "message_id": cm.message_id,
                                },
                            )
                    client_obj.send_socket_mode_response(
                        SocketModeResponse(envelope_id=req.envelope_id),
                    )

            client.socket_mode_request_listeners.append(_handle_event)
            client.connect()

            while not self._stop_event.is_set():
                self._stop_event.wait(1.0)

            client.disconnect()
        except Exception:
            logger.debug("Slack Socket Mode loop error", exc_info=True)
            self._status = ChannelStatus.ERROR

    def _publish_sent(self, channel: str, content: str, conversation_id: str) -> None:
        """Publish a CHANNEL_MESSAGE_SENT event on the bus."""
        if self._bus is not None:
            self._bus.publish(
                EventType.CHANNEL_MESSAGE_SENT,
                {
                    "channel": channel,
                    "content": content,
                    "conversation_id": conversation_id,
                },
            )


__all__ = ["SlackChannel"]
