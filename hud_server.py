"""FastAPI bridge connecting the J.A.R.V.I.S. web HUD to OpenJarvis.

Serves ``hud/index.html`` (and its CSS/JS assets) and exposes:
  - ``GET  /api/health``         — readiness probe
  - ``GET  /api/status``         — active timers/alarms, schedule, and config telemetry
  - ``POST /api/chat``           — forwards prompts to OpenJarvis + synthesizes TTS audio
  - ``GET  /api/audio/{file}``   — streams generated ElevenLabs / local TTS audio
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from openjarvis.core.config import load_config
from openjarvis.core.env import load_env_files
from openjarvis.speech._tts_discovery import synthesize_with_fallback, tts_model_for
from openjarvis.tools.personal_assistant import _connect, get_assistant_db_path

logger = logging.getLogger(__name__)

# Load ~/.openjarvis/.env and project .env on startup without overriding env vars.
load_env_files()

REPO_ROOT = Path(__file__).resolve().parent
HUD_DIR = REPO_ROOT / "hud"
AUDIO_CACHE_DIR = Path(tempfile.gettempdir()) / "openjarvis_hud_audio"
AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)

_SAFE_AUDIO_RE = re.compile(r"^[a-f0-9]{16}\.(mp3|wav)$")

app = FastAPI(title="OpenJarvis J.A.R.V.I.S. HUD Bridge", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

_jarvis_lock = asyncio.Lock()
_jarvis_client: Any = None


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=8000)
    speak: bool = True


def _enabled_tool_names(cfg: Any) -> list[str]:
    raw = getattr(cfg.tools, "enabled", "")
    if isinstance(raw, str):
        return [item.strip() for item in raw.split(",") if item.strip()]
    return [str(item).strip() for item in (raw or []) if str(item).strip()]


def _get_jarvis_client(cfg: Any) -> Any:
    global _jarvis_client
    if _jarvis_client is None:
        from openjarvis.sdk import Jarvis

        _jarvis_client = Jarvis(config=cfg)
    return _jarvis_client


def _run_jarvis_chat(message: str) -> dict[str, Any]:
    """Execute a prompt synchronously through OpenJarvis SDK (called in worker thread)."""
    cfg = load_config()
    client = _get_jarvis_client(cfg)
    agent_name = (getattr(cfg.agent, "default_agent", "") or "orchestrator").strip()
    tools = _enabled_tool_names(cfg)

    result = client.ask_full(
        message,
        agent=agent_name,
        tools=tools,
    )
    reply = (result.get("content") or "").strip()
    tool_results = result.get("tool_results") or []
    tools_used: list[str] = []
    for item in tool_results:
        name = getattr(item, "tool_name", None) or (
            item.get("tool_name") if isinstance(item, dict) else None
        )
        if name and name not in tools_used:
            tools_used.append(str(name))

    return {
        "reply": reply,
        "model": result.get("model") or cfg.intelligence.default_model,
        "agent": agent_name,
        "tools_used": tools_used,
    }


def _synthesize_audio(reply_text: str) -> tuple[Optional[str], str, Optional[str]]:
    """Synthesize reply text via ElevenLabs (or fallback) and return audio URL."""
    if not reply_text.strip():
        return None, "none", None

    cfg = load_config()
    # Keep spoken HUD replies crisp and prevent massive TTS jobs on long outputs.
    spoken_text = reply_text[:1200]
    tts_result, active_backend, fallback_reason = synthesize_with_fallback(
        spoken_text,
        config=cfg,
        output_format="mp3",
        allow_terminal_print=False,
    )
    if tts_result is None or not getattr(tts_result, "audio", None):
        return None, active_backend, fallback_reason

    ext = tts_result.format if tts_result.format in ("mp3", "wav") else "mp3"
    filename = f"{uuid.uuid4().hex[:16]}.{ext}"
    audio_path = AUDIO_CACHE_DIR / filename
    tts_result.save(audio_path)

    # Prune older cached clips to keep temp directory tidy (retain newest 40).
    try:
        clips = sorted(
            AUDIO_CACHE_DIR.iterdir(),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for stale in clips[40:]:
            stale.unlink(missing_ok=True)
    except OSError:
        pass

    return f"/api/audio/{filename}", active_backend, fallback_reason


def _read_assistant_telemetry(db_path: Optional[Path] = None) -> dict[str, Any]:
    """Query timers, alarms, schedule events, and study document count from SQLite."""
    resolved_db = get_assistant_db_path(db_path)
    now = datetime.now().astimezone()
    recent_cutoff = (now - timedelta(minutes=2)).isoformat(timespec="seconds")
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat(
        timespec="seconds"
    )
    week_end = (now + timedelta(days=7)).replace(
        hour=23, minute=59, second=59, microsecond=0
    ).isoformat(timespec="seconds")

    with _connect(resolved_db) as conn:
        timers_alarms = [
            dict(row)
            for row in conn.execute(
                "SELECT id, kind, label, trigger_at, status, created_at "
                "FROM alarms_timers "
                "WHERE status = 'scheduled' "
                "   OR (status = 'fired' AND trigger_at >= ?) "
                "ORDER BY trigger_at ASC LIMIT 25",
                (recent_cutoff,),
            ).fetchall()
        ]
        schedule_rows = [
            dict(row)
            for row in conn.execute(
                "SELECT id, title, category, start_time, end_time, location, notes "
                "FROM schedule_events "
                "WHERE start_time >= ? AND start_time <= ? "
                "ORDER BY start_time ASC LIMIT 30",
                (today_start, week_end),
            ).fetchall()
        ]
        study_row = conn.execute("SELECT COUNT(*) AS cnt FROM study_documents").fetchone()
        study_count = int(study_row["cnt"]) if study_row else 0

    return {
        "timers_alarms": timers_alarms,
        "today_schedule": schedule_rows,
        "study_documents_count": study_count,
        "db_path": str(resolved_db),
    }


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get("/")
@app.get("/hud/index.html")
async def serve_index() -> FileResponse:
    index_path = HUD_DIR / "index.html"
    if not index_path.is_file():
        raise HTTPException(status_code=404, detail="hud/index.html not found")
    return FileResponse(index_path, media_type="text/html")


@app.get("/style.css")
@app.get("/hud/style.css")
async def serve_css() -> FileResponse:
    css_path = HUD_DIR / "style.css"
    if not css_path.is_file():
        raise HTTPException(status_code=404, detail="hud/style.css not found")
    return FileResponse(css_path, media_type="text/css")


@app.get("/app.js")
@app.get("/hud/app.js")
async def serve_js() -> FileResponse:
    js_path = HUD_DIR / "app.js"
    if not js_path.is_file():
        raise HTTPException(status_code=404, detail="hud/app.js not found")
    return FileResponse(js_path, media_type="application/javascript")


@app.get("/api/health")
async def api_health() -> dict[str, Any]:
    return {"ok": True, "service": "openjarvis-hud"}


@app.get("/api/status")
async def api_status() -> dict[str, Any]:
    cfg = load_config()
    telemetry = _read_assistant_telemetry()
    elevenlabs_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    return {
        "status": "online",
        "server_time": datetime.now().astimezone().isoformat(timespec="seconds"),
        "engine": cfg.engine.default,
        "model": cfg.intelligence.default_model,
        "agent": cfg.agent.default_agent,
        "tts_backend": cfg.speech.tts_backend,
        "tts_model": tts_model_for(cfg) or os.environ.get("ELEVENLABS_MODEL", ""),
        "voice_id": cfg.speech.voice_id,
        "elevenlabs_ready": elevenlabs_key.startswith("sk_"),
        **telemetry,
    }


@app.post("/api/chat")
async def api_chat(req: ChatRequest) -> dict[str, Any]:
    message = req.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    async with _jarvis_lock:
        try:
            chat_result = await asyncio.to_thread(_run_jarvis_chat, message)
        except Exception as exc:
            logger.exception("OpenJarvis chat execution failed")
            raise HTTPException(
                status_code=500,
                detail=f"Jarvis backend error: {type(exc).__name__}: {exc}",
            ) from None

    audio_url: Optional[str] = None
    tts_backend = "muted"
    tts_fallback_reason: Optional[str] = None
    if req.speak and chat_result["reply"]:
        audio_url, tts_backend, tts_fallback_reason = await asyncio.to_thread(
            _synthesize_audio, chat_result["reply"]
        )

    return {
        **chat_result,
        "audio_url": audio_url,
        "tts_backend": tts_backend,
        "tts_fallback_reason": tts_fallback_reason,
    }


@app.get("/api/audio/{filename}")
async def serve_audio(filename: str) -> FileResponse:
    if not _SAFE_AUDIO_RE.match(filename):
        raise HTTPException(status_code=400, detail="Invalid audio filename")
    audio_path = AUDIO_CACHE_DIR / filename
    if not audio_path.is_file():
        raise HTTPException(status_code=404, detail="Audio clip not found")
    media_type = "audio/wav" if filename.endswith(".wav") else "audio/mpeg"
    return FileResponse(audio_path, media_type=media_type)


if __name__ == "__main__":
    import uvicorn

    host = os.environ.get("JARVIS_HUD_HOST", "127.0.0.1")
    port = int(os.environ.get("JARVIS_HUD_PORT", "8765"))
    uvicorn.run(app, host=host, port=port, log_level="info")
