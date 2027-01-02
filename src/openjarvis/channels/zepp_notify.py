"""ZeppNotifyChannel — deliver OpenJarvis notifications to a Zepp/Amazfit watch.

Zepp Health exposes no API that lets a server push a notification straight to
the watch. The supported, cloud-free path reuses what the Zepp app already
does: it mirrors the phone's local notifications to the watch. So OpenJarvis
posts the notification to a small local relay (a phone-side bridge or a Zepp
OS mini-app's HTTP receiver) that raises it as a phone notification, which the
Zepp app then mirrors to the watch.

This adapter is therefore a specialized, send-only webhook: it POSTs a
watch-friendly JSON payload (``title`` / ``body``) to the relay URL. Notes:

* Off by default and fails soft — with no URL configured ``connect()`` marks
  the channel ``ERROR`` and ``send()`` returns ``False`` without raising, so a
  missing relay never breaks an agent run.
* The relay URL, bearer token and title prefix come from config
  (``[channel.zepp_notify]``); nothing is hardcoded.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from openjarvis.channels._stubs import (
    BaseChannel,
    ChannelHandler,
    ChannelStatus,
)
from openjarvis.core.events import EventBus, EventType
from openjarvis.core.registry import ChannelRegistry

logger = logging.getLogger(__name__)


@ChannelRegistry.register("zepp_notify")
class ZeppNotifyChannel(BaseChannel):
    """Send-only channel that relays notifications to a Zepp / Amazfit watch.

    Parameters
    ----------
    url:
        Local relay endpoint that raises a phone notification (which the Zepp
        app mirrors to the watch). Empty disables the channel.
    token:
        Optional bearer token sent in the ``Authorization`` header.
    title_prefix:
        Optional prefix prepended to the payload title (e.g. ``"Jarvis"``).
    bus:
        Optional event bus for publishing channel events.
    """

    channel_id = "zepp_notify"

    def __init__(
        self,
        url: str = "",
        *,
        token: str = "",
        title_prefix: str = "",
        bus: Optional[EventBus] = None,
    ) -> None:
        self._url = url
        self._token = token
        self._title_prefix = title_prefix
        self._bus = bus
        self._handlers: List[ChannelHandler] = []
        self._status = ChannelStatus.DISCONNECTED

    # -- connection lifecycle ---------------------------------------------------

    def connect(self) -> None:
        """Mark as connected (send-only — no persistent connection)."""
        if not self._url:
            logger.warning("No Zepp relay URL configured")
            self._status = ChannelStatus.ERROR
            return
        self._status = ChannelStatus.CONNECTED

    def disconnect(self) -> None:
        """Mark as disconnected."""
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
        """POST a watch-friendly notification payload to the relay.

        ``channel`` is the destination label (e.g. a device or topic name);
        ``content`` becomes the notification body.
        """
        if not self._url:
            logger.warning("Cannot send: no Zepp relay URL configured")
            return False

        title = ""
        if metadata:
            title = str(metadata.get("title") or "")
        if self._title_prefix:
            title = f"{self._title_prefix} {title}".strip()
        if not title:
            title = "OpenJarvis"

        try:
            import httpx

            payload: Dict[str, Any] = {
                "source": "openjarvis",
                "target": channel,
                "title": title,
                "body": content,
            }
            if conversation_id:
                payload["conversation_id"] = conversation_id
            if metadata:
                payload["metadata"] = metadata

            headers: Dict[str, str] = {}
            if self._token:
                headers["Authorization"] = f"Bearer {self._token}"

            resp = httpx.post(
                self._url,
                json=payload,
                headers=headers,
                timeout=10.0,
            )
            if resp.status_code < 300:
                self._publish_sent(channel, content, conversation_id)
                return True
            logger.warning("Zepp relay returned status %d", resp.status_code)
            return False
        except Exception:
            logger.debug("Zepp relay send failed", exc_info=True)
            return False

    def status(self) -> ChannelStatus:
        """Return the current connection status."""
        return self._status

    def list_channels(self) -> List[str]:
        """Return available channel identifiers."""
        return ["zepp_notify"]

    def on_message(self, handler: ChannelHandler) -> None:
        """Register a callback for incoming messages (no-op for zepp_notify)."""
        self._handlers.append(handler)

    # -- internal helpers -------------------------------------------------------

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


__all__ = ["ZeppNotifyChannel"]
