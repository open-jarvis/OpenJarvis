"""Zepp bridge router -- the watch/phone as a remote control for OpenJarvis.

A Zepp OS mini-app cannot reach a LAN IP and must call HTTPS with declared
domains, so the watch talks to the server through an HTTPS tunnel (see
``cli/tunnel_cmd.py``). Because the watch has no microphone and a tiny UI, the
phone is the recommended remote; the same endpoints serve both.

Two endpoint groups:

* Admin group under ``/v1/zepp`` -- protected by :class:`AuthMiddleware`
  (server API key, mandatory for any non-loopback bind). Used to pair a device
  (``POST /v1/zepp/pair``), list/revoke devices and read bridge status.
* Device group under ``/zepp`` -- deliberately outside ``/v1`` so
  ``AuthMiddleware`` leaves it alone, exactly like the webhook routes. Each
  request authenticates with the device token issued at pairing via the
  ``X-Zepp-Token`` header, or with the shared ``OPENJARVIS_ZEPP_BRIDGE_TOKEN``
  fallback. A command is forwarded to the server agent and the reply returned
  for the watch/phone to display.

The whole bridge is optional: set ``OPENJARVIS_ZEPP_BRIDGE`` to ``0`` to
disable it (endpoints return 404), and it fails soft — with no agent wired the
command endpoint returns 503 instead of crashing.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

logger = logging.getLogger(__name__)

_ENV_TOKEN = "OPENJARVIS_ZEPP_BRIDGE_TOKEN"
_ENV_FLAG = "OPENJARVIS_ZEPP_BRIDGE"


def _bridge_enabled() -> bool:
    """Return True unless the bridge was explicitly disabled."""
    raw = os.environ.get(_ENV_FLAG, "").strip().lower()
    if not raw:
        return True
    return raw not in {"0", "false", "off", "no", "disabled"}


def _env_token() -> str:
    """Return the shared fallback device token, if configured."""
    return os.environ.get(_ENV_TOKEN, "").strip()


class _DeviceRegistry:
    """In-memory registry of paired devices (device_id -> token + name).

    Paired devices do not survive a restart; the ``OPENJARVIS_ZEPP_BRIDGE_TOKEN``
    fallback exists precisely so a device keeps working without re-pairing.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._devices: Dict[str, Dict[str, str]] = {}

    def add(self, name: str) -> tuple[str, str, str]:
        device_id = uuid.uuid4().hex
        token = secrets.token_urlsafe(24)
        created_at = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._devices[device_id] = {
                "name": name or "zepp-device",
                "token": token,
                "created_at": created_at,
            }
        return device_id, token, created_at

    def verify(self, token: str) -> str:
        """Return the device_id for *token*, or "" when it is not valid."""
        if not token:
            return ""
        with self._lock:
            for device_id, info in self._devices.items():
                if secrets.compare_digest(token, info["token"]):
                    return device_id
        return ""

    def list_devices(self) -> List[Dict[str, str]]:
        with self._lock:
            return [
                {
                    "device_id": device_id,
                    "name": info["name"],
                    "created_at": info["created_at"],
                }
                for device_id, info in self._devices.items()
            ]

    def revoke(self, device_id: str) -> bool:
        with self._lock:
            return self._devices.pop(device_id, None) is not None


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class PairRequest(BaseModel):
    device_name: str = ""


class PairResponse(BaseModel):
    device_id: str
    token: str
    created_at: str


class CommandRequest(BaseModel):
    text: str


class CommandResponse(BaseModel):
    reply: str
    device_id: str = ""


class BridgeStatus(BaseModel):
    enabled: bool
    device_count: int
    env_token_configured: bool
    has_agent: bool


# ---------------------------------------------------------------------------
# Router factory
# ---------------------------------------------------------------------------


def create_zepp_bridge_router() -> APIRouter:
    """Build the Zepp bridge router with its own in-memory device registry."""
    router = APIRouter(tags=["zepp"])
    registry = _DeviceRegistry()

    def _ensure_enabled() -> None:
        if not _bridge_enabled():
            raise HTTPException(status_code=404, detail="Zepp bridge disabled")

    def _authorize_command(token: str) -> str:
        """Return the acting device_id for *token*, or "" when unauthorized."""
        env_token = _env_token()
        if env_token and token and secrets.compare_digest(token, env_token):
            return "env-token"
        return registry.verify(token)

    # -- admin group (AuthMiddleware-protected under /v1) --------------------

    @router.get("/v1/zepp/status", response_model=BridgeStatus)
    async def zepp_status(request: Request) -> BridgeStatus:
        return BridgeStatus(
            enabled=_bridge_enabled(),
            device_count=len(registry.list_devices()),
            env_token_configured=bool(_env_token()),
            has_agent=getattr(request.app.state, "agent", None) is not None,
        )

    @router.post("/v1/zepp/pair", response_model=PairResponse)
    async def zepp_pair(body: PairRequest) -> PairResponse:
        _ensure_enabled()
        device_id, token, created_at = registry.add(body.device_name)
        logger.info("Zepp device paired: %s", device_id)
        return PairResponse(device_id=device_id, token=token, created_at=created_at)

    @router.get("/v1/zepp/devices")
    async def zepp_devices() -> Dict[str, Any]:
        _ensure_enabled()
        return {"devices": registry.list_devices()}

    @router.delete("/v1/zepp/devices/{device_id}")
    async def zepp_revoke(device_id: str) -> Dict[str, Any]:
        _ensure_enabled()
        if not registry.revoke(device_id):
            raise HTTPException(status_code=404, detail="Device not found")
        return {"status": "revoked", "device_id": device_id}

    # -- device group (self-authenticated, outside /v1) ----------------------

    @router.get("/zepp/ping")
    async def zepp_ping() -> Dict[str, bool]:
        _ensure_enabled()
        return {"ok": True}

    @router.post("/zepp/command", response_model=CommandResponse)
    async def zepp_command(body: CommandRequest, request: Request) -> CommandResponse:
        _ensure_enabled()
        token = request.headers.get("X-Zepp-Token", "")
        device_id = _authorize_command(token)
        if not device_id:
            raise HTTPException(status_code=401, detail="Invalid or missing device token")

        text = body.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="Empty command")

        agent = getattr(request.app.state, "agent", None)
        if agent is None:
            raise HTTPException(status_code=503, detail="No agent available")

        try:
            result = await asyncio.to_thread(agent.run, text)
        except Exception as exc:  # surface the failure to the device, don't 500
            logger.error("Zepp command failed: %s", exc, exc_info=True)
            raise HTTPException(status_code=500, detail=f"Command failed: {exc}") from exc

        reply = getattr(result, "content", "") or ""
        return CommandResponse(reply=reply, device_id=device_id)

    return router


__all__ = ["create_zepp_bridge_router"]
