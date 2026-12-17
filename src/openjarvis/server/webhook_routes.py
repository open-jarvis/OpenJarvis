"""Webhook endpoints for receiving messages from external platforms."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import time
import uuid
from typing import Any

from fastapi import APIRouter, Request, Response
from starlette.responses import PlainTextResponse

logger = logging.getLogger(__name__)


def _normalize_whatsapp_sender(sender: str) -> str:
    value = str(sender or "").strip()
    value = re.sub(r"(?i)^whatsapp:", "", value).strip()
    if value.startswith("+"):
        value = value[1:]
    if "@s.whatsapp.net" in value.lower():
        value = value.split("@", 1)[0]
    digits = re.sub(r"[^0-9]", "", value)
    if digits and re.search(r"[0-9]", value) and not re.search(r"[A-Za-z]", value):
        return digits
    return value.lower()


def _whatsapp_sender_allowed(sender: str, allowed_senders: str) -> bool:
    allowed = {
        normalized
        for item in str(allowed_senders or "").split(",")
        if (normalized := _normalize_whatsapp_sender(item))
    }
    if not allowed:
        return False
    normalized_sender = _normalize_whatsapp_sender(sender)
    return bool(normalized_sender and normalized_sender in allowed)


def _log_task_exception(task: asyncio.Task) -> None:
    """Log exceptions from background message handling tasks."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error(
            "Background message handling failed: %s",
            exc,
            exc_info=exc,
        )


def _validate_twilio_signature(
    auth_token: str,
    url: str,
    params: dict,
    signature: str,
) -> bool:
    """Validate Twilio webhook signature using the SDK.

    Fails closed: returns ``False`` if the SDK is not installed or
    if no auth_token is configured.
    """
    if not auth_token:
        logger.error("Twilio auth token not configured — rejecting webhook")
        return False
    try:
        from twilio.request_validator import RequestValidator

        validator = RequestValidator(auth_token)
        return validator.validate(url, params, signature)
    except ImportError:
        logger.error(
            "twilio SDK not installed — rejecting webhook. "
            "Install it: pip install twilio"
        )
        return False


def _format_for_sms(text: str) -> str:
    """Strip markdown/LaTeX formatting for clean iMessage/SMS display."""
    import re

    # Remove markdown headers (## Header -> Header)
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    # Remove bold/italic markers
    text = re.sub(r"\*{1,3}([^*]+)\*{1,3}", r"\1", text)
    text = re.sub(r"_{1,3}([^_]+)_{1,3}", r"\1", text)
    # Remove inline code backticks
    text = re.sub(r"`([^`]+)`", r"\1", text)
    # Remove code blocks
    text = re.sub(r"```[\s\S]*?```", "", text)
    # Remove LaTeX
    text = re.sub(r"\$\$[\s\S]*?\$\$", "", text)
    text = re.sub(r"\$[^$]+\$", "", text)
    # Remove markdown links [text](url) -> text
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    # Remove image syntax ![alt](url)
    text = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", text)
    # Convert markdown bullet lists to plain bullets
    text = re.sub(r"^[\s]*[-*]\s+", "- ", text, flags=re.MULTILINE)
    # Collapse excessive blank lines
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def create_webhook_router(
    bridge: Any,
    twilio_auth_token: str = "",
    bluebubbles_password: str = "",
    whatsapp_verify_token: str = "",
    whatsapp_app_secret: str = "",
    whatsapp_allowed_senders: str = "",
    homeassistant_webhook_secret: str = "",
    homeassistant_whatsapp_recipient: str = "",
    homeassistant_whatsapp_channel: str = "",
    homeassistant_telegram_recipient: str = "",
    homeassistant_telegram_channel: str = "",
    homeassistant_allowed_events: str = "",
    sendblue_channel: Any = None,
) -> APIRouter:
    """Create a FastAPI router with webhook endpoints.

    Args:
        bridge: ChannelBridge instance for routing messages.
        twilio_auth_token: Twilio auth token for signatures.
        bluebubbles_password: BlueBubbles server password.
        whatsapp_verify_token: WhatsApp verification token.
        whatsapp_app_secret: WhatsApp app secret for HMAC.
        whatsapp_allowed_senders: Optional comma-separated WhatsApp sender allowlist.
        homeassistant_webhook_secret: Shared secret for proactive HA events.
        homeassistant_whatsapp_recipient: WhatsApp recipient for HA alerts.
        homeassistant_whatsapp_channel: Channel type used to deliver HA alerts.
        homeassistant_telegram_recipient: Telegram chat ID for HA alerts.
        homeassistant_telegram_channel: Telegram channel type used for HA alerts.
        homeassistant_allowed_events: Optional comma-separated HA event allowlist.
        sendblue_channel: SendBlueChannel instance for reply-back.
    """
    router = APIRouter(prefix="/webhooks", tags=["webhooks"])

    def _claim_provider_update(
        active_bridge: Any,
        channel_type: str,
        update_id: str,
    ) -> bool:
        """Atomically claim a provider-native message ID where bridge storage exists."""
        update_id = str(update_id or "").strip()
        if not update_id:
            return False
        session_store = getattr(active_bridge, "_session_store", None)
        claim_update = getattr(session_store, "claim_update", None)
        if callable(claim_update):
            try:
                return bool(claim_update(channel_type, update_id))
            except Exception:
                logger.exception(
                    "Failed to claim %s update receipt",
                    channel_type,
                )
                return False
        # Without persistent receipt storage, fail closed rather than allow
        # replay or an unbounded in-memory fallback set.
        return False

    # ----------------------------------------------------------
    # Twilio SMS
    # ----------------------------------------------------------

    @router.post("/twilio")
    async def twilio_incoming(request: Request) -> Response:
        form = await request.form()
        params = dict(form)
        signature = request.headers.get("X-Twilio-Signature", "")
        url = str(request.url)

        # Fail closed: an unconfigured token means we cannot verify the sender,
        # so reject rather than trust unsigned input.
        if not twilio_auth_token:
            logger.error("Twilio webhook rejected: TWILIO_AUTH_TOKEN not configured.")
            return Response("Webhook signature verification not configured", 403)
        if not _validate_twilio_signature(twilio_auth_token, url, params, signature):
            return Response("Invalid signature", status_code=403)

        from_number = params.get("From", "")
        body = params.get("Body", "")

        if not from_number or not body:
            return Response(
                content="<Response></Response>",
                media_type="application/xml",
            )

        # Use bridge or app.state.channel_bridge
        active_bridge = bridge or getattr(
            request.app.state,
            "channel_bridge",
            None,
        )
        message_sid = str(params.get("MessageSid", "") or "").strip()
        if not _claim_provider_update(
            active_bridge,
            "twilio",
            message_sid,
        ):
            return Response(
                content="<Response></Response>",
                media_type="application/xml",
            )

        def _handle_twilio() -> None:

            # Send ack via Twilio API
            try:
                from twilio.rest import Client

                # Get creds from app state bindings
                mgr = getattr(
                    request.app.state,
                    "agent_manager",
                    None,
                )
                twilio_client = None
                twilio_from = ""
                if mgr:
                    for agent in mgr.list_agents():
                        aid = agent.get("id", "")
                        for b in mgr.list_channel_bindings(aid):
                            if b.get("channel_type") == "twilio":
                                cfg = b.get("config", {})
                                sid = cfg.get("account_sid", "")
                                tok = cfg.get("auth_token", "")
                                twilio_from = cfg.get(
                                    "phone_number",
                                    "",
                                )
                                if sid and tok:
                                    twilio_client = Client(
                                        sid,
                                        tok,
                                    )
                                break

                if twilio_client and twilio_from:
                    twilio_client.messages.create(
                        body=("Message received! Working on it now..."),
                        from_=twilio_from,
                        to=from_number,
                    )
            except Exception as _e:
                logger.warning("Twilio ack failed: %s", _e)

            # Process via bridge or agent directly
            response = ""
            if active_bridge:
                response = active_bridge.handle_incoming(
                    from_number,
                    body,
                    "twilio",
                    max_length=1600,
                    authorization_id=from_number,
                    chat_id=from_number,
                    requester_id=f"twilio:user:{from_number}",
                    correlation_id=str(
                        params.get("MessageSid") or signature or uuid.uuid4().hex
                    ),
                )
            else:
                # Direct agent fallback
                try:
                    from openjarvis.agents.deep_research import (
                        DeepResearchAgent,
                    )
                    from openjarvis.server.agent_manager_routes import (
                        _build_deep_research_tools,
                    )

                    engine = getattr(
                        request.app.state,
                        "engine",
                        None,
                    )
                    if engine:
                        tools = _build_deep_research_tools(
                            engine=engine,
                            model="",
                        )
                        agent = DeepResearchAgent(
                            engine=engine,
                            model=getattr(
                                engine,
                                "_model",
                                "",
                            ),
                            tools=tools,
                            bus=getattr(request.app.state, "bus", None),
                            capability_policy=getattr(
                                request.app.state, "capability_policy", None
                            ),
                            rate_limiter=getattr(
                                request.app.state, "rate_limiter", None
                            ),
                            agent_id="server:webhook:twilio",
                            max_turns=5,
                        )
                        from openjarvis.tools.request_context import request_context

                        with request_context(
                            requester_id=f"twilio:user:{from_number}",
                            chat_id=from_number,
                            correlation_id=str(
                                params.get("MessageSid")
                                or signature
                                or uuid.uuid4().hex
                            ),
                        ):
                            result = agent.run(body)
                        response = result.content or ""
                except Exception as _exc:
                    response = f"Error: {_exc}"

            # Send response via Twilio
            if response and twilio_client and twilio_from:
                try:
                    clean = _format_for_sms(response)
                    # Twilio SMS limit is 1600 chars
                    if len(clean) > 1500:
                        clean = clean[:1500] + "\n\n(truncated)"
                    twilio_client.messages.create(
                        body=clean,
                        from_=twilio_from,
                        to=from_number,
                    )
                except Exception as _e:
                    logger.warning(
                        "Twilio reply failed: %s",
                        _e,
                    )

        task = asyncio.create_task(
            asyncio.to_thread(_handle_twilio),
        )
        task.add_done_callback(_log_task_exception)

        return Response(
            content="<Response></Response>",
            media_type="application/xml",
        )

    # ----------------------------------------------------------
    # BlueBubbles (iMessage)
    # ----------------------------------------------------------

    @router.post("/bluebubbles")
    async def bluebubbles_incoming(
        request: Request,
    ) -> Response:
        auth = request.headers.get("Authorization", "")
        # Fail closed when no password is configured.
        if not bluebubbles_password:
            logger.error("BlueBubbles webhook rejected: password not configured.")
            return Response("Webhook authentication not configured", 403)
        if not hmac.compare_digest(auth, bluebubbles_password):
            return Response("Invalid password", status_code=403)

        payload = await request.json()
        msg_type = payload.get("type", "")
        if msg_type != "new-message":
            return Response("OK", status_code=200)

        data = payload.get("data", {})
        handle = data.get("handle", {})
        sender = handle.get("address", "")
        text = data.get("text", "")
        update_id = str(
            payload.get("guid") or data.get("guid") or data.get("message_guid") or ""
        ).strip()
        active_bridge = bridge or getattr(
            request.app.state,
            "channel_bridge",
            None,
        )
        if not active_bridge:
            return Response("OK", status_code=200)
        if not _claim_provider_update(
            active_bridge,
            "bluebubbles",
            update_id,
        ):
            return Response("OK", status_code=200)

        task = asyncio.create_task(
            asyncio.to_thread(
                active_bridge.handle_incoming,
                sender,
                text,
                "bluebubbles",
            )
        )
        task.add_done_callback(_log_task_exception)

        return Response("OK", status_code=200)

    # ----------------------------------------------------------
    # WhatsApp Cloud API
    # ----------------------------------------------------------

    @router.get("/whatsapp")
    async def whatsapp_verify(request: Request) -> Response:
        mode = request.query_params.get("hub.mode", "")
        token = request.query_params.get("hub.verify_token", "")
        challenge = request.query_params.get("hub.challenge", "")

        # Fail closed: never echo the challenge if no verify token is set,
        # otherwise an empty token would match an empty query value.
        if not whatsapp_verify_token:
            return Response("Forbidden", status_code=403)
        if mode == "subscribe" and hmac.compare_digest(token, whatsapp_verify_token):
            return PlainTextResponse(challenge)
        return Response("Forbidden", status_code=403)

    @router.post("/whatsapp")
    async def whatsapp_incoming(
        request: Request,
    ) -> Response:
        body_bytes = await request.body()

        # Fail closed: reject when no app secret is configured to verify HMAC.
        if not whatsapp_app_secret:
            logger.error("WhatsApp webhook rejected: app secret not configured.")
            return Response("Webhook signature verification not configured", 403)
        if not whatsapp_allowed_senders:
            logger.error("WhatsApp webhook rejected: sender allowlist not configured.")
            return Response("Sender allowlist not configured", 403)
        signature = request.headers.get("X-Hub-Signature-256", "")
        expected = (
            "sha256="
            + hmac.new(
                whatsapp_app_secret.encode(),
                body_bytes,
                hashlib.sha256,
            ).hexdigest()
        )
        if not hmac.compare_digest(signature, expected):
            return Response("Invalid signature", status_code=403)

        try:
            payload = json.loads(body_bytes)
        except json.JSONDecodeError:
            return Response("Invalid JSON", status_code=400)
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                for message in value.get("messages", []):
                    if message.get("type") != "text":
                        continue
                    sender = message.get("from", "")
                    text = message.get("text", {}).get("body", "")
                    if not sender or not text:
                        continue
                    update_id = str(message.get("id", "") or "").strip()

                    if whatsapp_allowed_senders:
                        if not _whatsapp_sender_allowed(
                            sender,
                            whatsapp_allowed_senders,
                        ):
                            logger.warning(
                                "Rejected unauthorized WhatsApp Cloud sender"
                            )
                            continue

                    active_bridge = bridge or getattr(
                        request.app.state,
                        "channel_bridge",
                        None,
                    )
                    if not active_bridge:
                        continue
                    if not _claim_provider_update(
                        active_bridge,
                        "whatsapp",
                        update_id,
                    ):
                        continue

                    def _handle_and_send(
                        sender_id: str = sender,
                        message_text: str = text,
                        active: Any = active_bridge,
                    ) -> None:
                        response = active.handle_incoming(
                            sender_id,
                            message_text,
                            "whatsapp",
                            authorization_id=sender_id,
                            chat_id=sender_id,
                            requester_id=f"whatsapp:user:{sender_id}",
                            correlation_id=str(update_id or uuid.uuid4().hex),
                        )
                        if not response:
                            return
                        requester_id = f"whatsapp:user:{sender_id}"
                        correlation_id = str(update_id or uuid.uuid4().hex)
                        send_metadata = {
                            "requester_id": requester_id,
                            "chat_id": sender_id,
                            "correlation_id": correlation_id,
                            "owner_id": "rest:local",
                        }
                        if hasattr(active, "send_to"):
                            active.send_to(
                                "whatsapp",
                                sender_id,
                                response,
                                requester_id=requester_id,
                                chat_id=sender_id,
                                correlation_id=correlation_id,
                                owner_id="rest:local",
                            )
                        elif hasattr(active, "send"):
                            active.send(
                                sender_id,
                                response,
                                metadata=send_metadata,
                            )

                    task = asyncio.create_task(asyncio.to_thread(_handle_and_send))
                    task.add_done_callback(_log_task_exception)

        return Response("OK", status_code=200)

    # ----------------------------------------------------------
    # Home Assistant proactive events
    # ----------------------------------------------------------

    @router.post("/homeassistant")
    async def homeassistant_event(request: Request) -> Response:
        if not homeassistant_webhook_secret:
            logger.error("Home Assistant webhook rejected: secret not configured.")
            return Response(
                "Webhook secret verification not configured",
                status_code=403,
            )

        presented = request.headers.get(
            "X-OpenJarvis-HomeAssistant-Secret",
            "",
        )
        if not presented:
            presented = request.headers.get(
                "X-Home-Assistant-Token",
                "",
            )
        if not presented:
            authorization = request.headers.get("Authorization", "")
            scheme, _, token = authorization.partition(" ")
            if scheme.lower() == "bearer":
                presented = token

        if not hmac.compare_digest(
            presented,
            homeassistant_webhook_secret,
        ):
            return Response("Invalid Home Assistant webhook secret", 403)

        try:
            payload = await request.json()
        except Exception:
            return Response("Invalid JSON", status_code=400)
        if not isinstance(payload, dict):
            return Response("JSON body must be an object", status_code=400)

        from openjarvis.smart_home.events import (
            format_homeassistant_event,
            merge_event_payload,
            normalize_homeassistant_event,
        )

        event = normalize_homeassistant_event(payload)
        event_name = event["title"] or event["entity_id"] or "homeassistant_event"

        allowed_events = {
            item.strip().lower()
            for item in homeassistant_allowed_events.split(",")
            if item.strip()
        }
        if allowed_events:
            merged_payload = merge_event_payload(payload)
            candidates = {
                str(merged_payload.get("event_type", "")).strip().lower(),
                str(merged_payload.get("type", "")).strip().lower(),
                str(event["title"]).strip().lower(),
                str(event["entity_id"]).strip().lower(),
            }
            if not any(candidate in allowed_events for candidate in candidates):
                return Response(
                    json.dumps({"delivered": False, "reason": "event_not_allowed"}),
                    status_code=202,
                    media_type="application/json",
                )

        rate_key = f"{event_name}:{event['location']}:{event['timestamp']}"
        rate_state = getattr(
            request.app.state,
            "_homeassistant_alert_timestamps",
            None,
        )
        if rate_state is None:
            import threading

            rate_state = {}
            rate_state["_lock"] = threading.Lock()
            request.app.state._homeassistant_alert_timestamps = rate_state
        lock = rate_state["_lock"]
        now = time.time()
        with lock:
            last = rate_state.get(rate_key, 0)
            if now - last < 300:
                return Response(
                    json.dumps({"delivered": False, "reason": "rate_limited"}),
                    status_code=202,
                    media_type="application/json",
                )
            rate_state[rate_key] = now

        active_bridge = bridge or getattr(
            request.app.state,
            "channel_bridge",
            None,
        )
        recipient = ""
        channel_type = ""

        if (
            homeassistant_telegram_channel == "telegram"
            or homeassistant_telegram_recipient
        ):
            channel_type = "telegram"
            recipient = homeassistant_telegram_recipient

        if channel_type == "telegram" and not recipient:
            channel_type = ""

        if channel_type == "telegram" and active_bridge is not None:
            available = (
                active_bridge.list_channels()
                if hasattr(active_bridge, "list_channels")
                else []
            )
            if "telegram" not in available:
                channel_type = ""
                recipient = ""

        if not recipient and not channel_type:
            recipient = homeassistant_whatsapp_recipient
            channel_type = homeassistant_whatsapp_channel
            if not recipient:
                for candidate in whatsapp_allowed_senders.split(","):
                    candidate = candidate.strip()
                    if candidate:
                        from openjarvis.smart_home.auth import normalize_whatsapp_sender

                        recipient = normalize_whatsapp_sender(candidate)
                        if recipient:
                            break

        if not channel_type and active_bridge is not None:
            available = (
                active_bridge.list_channels()
                if hasattr(active_bridge, "list_channels")
                else []
            )
            if "telegram" in available and homeassistant_telegram_recipient:
                channel_type = "telegram"
                recipient = homeassistant_telegram_recipient
            elif "whatsapp" in available:
                channel_type = "whatsapp"
            elif "whatsapp_baileys" in available:
                channel_type = "whatsapp_baileys"

        if not active_bridge or not recipient or not channel_type:
            return Response(
                json.dumps({"delivered": False, "reason": "not_configured"}),
                status_code=202,
                media_type="application/json",
            )

        message = format_homeassistant_event(payload)
        delivered = False
        requester_id = str(
            payload.get("requester_id") or payload.get("owner_id") or ""
        ).strip()
        owner_id = str(payload.get("owner_id") or requester_id or "").strip()
        chat_id = str(payload.get("chat_id") or recipient).strip()
        correlation_id = str(payload.get("correlation_id") or uuid.uuid4().hex).strip()
        if hasattr(active_bridge, "send_to"):
            delivered = active_bridge.send_to(
                channel_type,
                recipient,
                message,
                requester_id=requester_id,
                chat_id=chat_id,
                correlation_id=correlation_id,
                owner_id=owner_id,
            )
        elif hasattr(active_bridge, "send"):
            delivered = active_bridge.send(
                recipient,
                message,
                metadata={
                    "requester_id": requester_id,
                    "chat_id": chat_id,
                    "correlation_id": correlation_id,
                    "owner_id": owner_id,
                },
            )
        if not delivered and hasattr(active_bridge, "send"):
            delivered = active_bridge.send(
                recipient,
                message,
                metadata={
                    "requester_id": requester_id,
                    "chat_id": chat_id,
                    "correlation_id": correlation_id,
                    "owner_id": owner_id,
                },
            )

        return Response(
            json.dumps({"delivered": bool(delivered)}),
            status_code=200 if delivered else 503,
            media_type="application/json",
        )

    # ----------------------------------------------------------
    # SendBlue (iMessage / SMS)
    # ----------------------------------------------------------

    @router.post("/sendblue")
    async def sendblue_incoming(request: Request) -> Response:
        payload = await request.json()

        # Get the SendBlue channel — may be passed at init or set later
        sb = sendblue_channel or getattr(request.app.state, "sendblue_channel", None)

        # Fail closed: require a configured channel + webhook secret to verify
        # the sender before processing any inbound message.
        if sb is None or not getattr(sb, "webhook_secret", ""):
            logger.error("SendBlue webhook rejected: webhook_secret not configured.")
            return Response("Webhook secret not configured", status_code=403)
        header_secret = request.headers.get("x-sendblue-secret", "")
        if not hmac.compare_digest(header_secret, sb.webhook_secret):
            return Response("Invalid secret", status_code=403)

        # Ignore outbound status callbacks
        if payload.get("is_outbound", False):
            return Response("OK", status_code=200)

        from_number = payload.get("from_number", "")
        content = payload.get("content", "")
        update_id = str(
            payload.get("message_id")
            or payload.get("guid")
            or payload.get("message_handle")
            or payload.get("id")
            or ""
        ).strip()

        if not from_number or not content:
            return Response("OK", status_code=200)

        # Capture sb for the closure
        reply_channel = sb
        # Also check for a dynamically-created bridge on app.state
        active_bridge = bridge or getattr(request.app.state, "channel_bridge", None)

        if not active_bridge:
            logger.warning("No channel bridge — cannot process SendBlue msg")
            return Response("OK", status_code=200)
        if not _claim_provider_update(
            active_bridge,
            "sendblue",
            update_id,
        ):
            return Response("OK", status_code=200)

        # Message queue tracking (per-sender)
        _sendblue_queues = getattr(request.app.state, "_sendblue_queues", None)
        if _sendblue_queues is None:
            import threading as _th

            _sendblue_queues = {}
            _sendblue_queues["_lock"] = _th.Lock()
            request.app.state._sendblue_queues = _sendblue_queues

        def _handle_and_reply() -> None:
            import threading

            lock = _sendblue_queues["_lock"]
            requester_id = f"sendblue:user:{from_number}"
            correlation_id = uuid.uuid4().hex
            send_metadata = {
                "requester_id": requester_id,
                "chat_id": from_number,
                "correlation_id": correlation_id,
                "owner_id": "rest:local",
            }

            # Track queue depth for this sender
            with lock:
                q = _sendblue_queues.setdefault(from_number, {"pending": 0})
                q["pending"] += 1
                position = q["pending"]

            # Immediate acknowledgment
            if reply_channel:
                if position > 1:
                    reply_channel.send(
                        from_number,
                        f"Message received! Message {position} in"
                        f" queue, will respond ASAP",
                        metadata=send_metadata,
                    )
                else:
                    reply_channel.send(
                        from_number,
                        "Message received! Working on it now...",
                        metadata=send_metadata,
                    )

            # Periodic "still working" reminders every 60s
            done_event = threading.Event()

            def _send_reminders() -> None:
                while not done_event.wait(60):
                    if reply_channel:
                        reply_channel.send(
                            from_number,
                            "Still working! Will reply ASAP",
                            metadata=send_metadata,
                        )

            reminder = threading.Thread(target=_send_reminders, daemon=True)
            reminder.start()

            try:
                response = active_bridge.handle_incoming(
                    from_number,
                    content,
                    "sendblue",
                    authorization_id=from_number,
                    chat_id=from_number,
                    requester_id=f"sendblue:user:{from_number}",
                    correlation_id=correlation_id,
                )
            finally:
                done_event.set()
                with lock:
                    q["pending"] = max(0, q["pending"] - 1)

            # Format response for clean text message display
            if response and reply_channel:
                reply_channel.send(
                    from_number,
                    _format_for_sms(response),
                    metadata=send_metadata,
                )

        task = asyncio.create_task(asyncio.to_thread(_handle_and_reply))
        task.add_done_callback(_log_task_exception)

        return Response("OK", status_code=200)

    return router
