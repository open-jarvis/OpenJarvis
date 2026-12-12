"""Tests for the J.A.R.V.I.S. HUD FastAPI bridge (hud_server.py)."""

from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient

import hud_server
from openjarvis.speech.tts import TTSResult
from openjarvis.tools.personal_assistant import (
    AddScheduleEventTool,
    SetAlarmTool,
    shutdown_alert_scheduler,
)


def test_hud_static_routes_return_200():
    client = TestClient(hud_server.app)

    for path, expected_ct in (
        ("/", "text/html"),
        ("/hud/index.html", "text/html"),
        ("/style.css", "text/css"),
        ("/app.js", "application/javascript"),
        ("/api/health", "application/json"),
    ):
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} returned {resp.status_code}"
        assert expected_ct in resp.headers["content-type"]

    assert "J.A.R.V.I.S." in client.get("/hud/index.html").text


def test_api_status_returns_sqlite_timers_and_schedule(tmp_path, monkeypatch):
    db = tmp_path / "assistant.db"
    tomorrow = (datetime.now().astimezone() + timedelta(days=1)).strftime("%Y-%m-%d")
    AddScheduleEventTool(db_path=db).execute(
        title="Quantum Mechanics Seminar",
        category="class",
        start_time=f"{tomorrow} 14:00",
        location="Physics 101",
    )
    future_iso = (datetime.now().astimezone() + timedelta(hours=3)).isoformat(
        timespec="seconds"
    )
    try:
        SetAlarmTool(db_path=db).execute(time=future_iso, label="Lab check-in")
        monkeypatch.setattr(
            hud_server,
            "_read_assistant_telemetry",
            lambda: hud_server._read_assistant_telemetry.__wrapped__(db)
            if hasattr(hud_server._read_assistant_telemetry, "__wrapped__")
            else _read_with_db(db),
        )
        client = TestClient(hud_server.app)
        resp = client.get("/api/status")
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["status"] == "online"
        assert any(
            ev["title"] == "Quantum Mechanics Seminar"
            for ev in payload["today_schedule"]
        )
        assert any(al["label"] == "Lab check-in" for al in payload["timers_alarms"])
    finally:
        shutdown_alert_scheduler()


def _read_with_db(db):
    from openjarvis.tools.personal_assistant import _connect

    with _connect(db) as conn:
        timers = [
            dict(r)
            for r in conn.execute(
                "SELECT id, kind, label, trigger_at, status, created_at FROM alarms_timers"
            ).fetchall()
        ]
        events = [
            dict(r)
            for r in conn.execute(
                "SELECT id, title, category, start_time, end_time, location, notes FROM schedule_events"
            ).fetchall()
        ]
    return {
        "timers_alarms": timers,
        "today_schedule": events,
        "study_documents_count": 0,
        "db_path": str(db),
    }


def test_api_chat_and_audio_stream(tmp_path, monkeypatch):
    monkeypatch.setattr(hud_server, "AUDIO_CACHE_DIR", tmp_path)
    fake_chat = {
        "reply": "Right away, sir. Your timer has been set.",
        "model": "gemini-3-pro",
        "agent": "orchestrator",
        "tools_used": ["set_timer"],
    }
    fake_tts = TTSResult(
        audio=b"ID3fake-mp3-bytes",
        format="mp3",
        voice_id="z3zYFzY2KtTTLjvOecBO",
        sample_rate=44100,
    )

    client = TestClient(hud_server.app)
    with (
        patch.object(hud_server, "_run_jarvis_chat", return_value=fake_chat),
        patch.object(
            hud_server,
            "synthesize_with_fallback",
            return_value=(fake_tts, "elevenlabs", None),
        ),
    ):
        resp = client.post(
            "/api/chat",
            json={"message": "Set a 5 minute timer", "speak": True},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["reply"] == fake_chat["reply"]
        assert data["tools_used"] == ["set_timer"]
        assert data["tts_backend"] == "elevenlabs"
        assert data["audio_url"].startswith("/api/audio/")

        audio_resp = client.get(data["audio_url"])
        assert audio_resp.status_code == 200
        assert audio_resp.content == b"ID3fake-mp3-bytes"
        assert "audio/mpeg" in audio_resp.headers["content-type"]
