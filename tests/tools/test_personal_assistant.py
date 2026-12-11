"""Tests for custom personal assistant tools and ElevenLabs TTS wiring/fallback."""

from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx

from openjarvis.core.config import JarvisConfig, SpeechConfig, load_config
from openjarvis.core.env import load_env_files
from openjarvis.core.registry import ToolRegistry, TTSRegistry
from openjarvis.speech import elevenlabs_tts
from openjarvis.speech._tts_discovery import synthesize_with_fallback, tts_model_for
from openjarvis.speech.elevenlabs_tts import ElevenLabsTTSBackend
from openjarvis.tools.personal_assistant import (
    AddScheduleEventTool,
    GetScheduleTool,
    IngestStudyPDFTool,
    QuizMeTool,
    SetAlarmTool,
    SetTimerTool,
    set_alert_callback,
    shutdown_alert_scheduler,
)
from openjarvis.tools.text_to_speech import TextToSpeechTool

CUSTOM_TOOL_NAMES = (
    "set_alarm",
    "set_timer",
    "add_schedule_event",
    "get_schedule",
    "ingest_study_pdf",
    "quiz_me",
)


def _create_minimal_pdf(path: Path, pages: list[str]) -> Path:
    """Create a valid multi-page PDF with extractable text using standard PDF syntax."""
    objects: list[bytes] = []

    # 1: Catalog, 2: Pages, 3: Helvetica font
    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    page_obj_ids = [4 + i * 2 for i in range(len(pages))]
    kids = " ".join(f"{oid} 0 R" for oid in page_obj_ids).encode("ascii")
    objects.append(
        b"2 0 obj\n<< /Type /Pages /Kids ["
        + kids
        + f"] /Count {len(pages)} >>\nendobj\n".encode("ascii")
    )
    objects.append(
        b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n"
    )

    for idx, text in enumerate(pages):
        page_id = 4 + idx * 2
        content_id = page_id + 1
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET\n".encode("latin-1")
        objects.append(
            f"{page_id} 0 obj\n"
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>\n"
            f"endobj\n".encode("ascii")
        )
        objects.append(
            f"{content_id} 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"endstream\nendobj\n"
        )

    header = b"%PDF-1.4\n"
    offsets: list[int] = []
    body = bytearray(header)
    for obj in objects:
        offsets.append(len(body))
        body.extend(obj)

    xref_pos = len(body)
    body.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        body.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    body.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    path.write_bytes(bytes(body))
    return path


def test_custom_tools_register_in_tool_registry():
    import importlib

    import openjarvis.tools  # noqa: F401
    import openjarvis.tools.personal_assistant as pa_mod

    importlib.reload(pa_mod)

    for name in CUSTOM_TOOL_NAMES:
        assert ToolRegistry.contains(name), f"Tool {name!r} not registered"
        tool = ToolRegistry.get(name)()
        assert tool.spec.name == name
        assert tool.spec.description


def test_schedule_add_and_get_roundtrip(tmp_path):
    db = tmp_path / "assistant.db"
    add_tool = AddScheduleEventTool(db_path=db)
    get_tool = GetScheduleTool(db_path=db)

    tomorrow = (datetime.now().astimezone() + timedelta(days=1)).strftime("%Y-%m-%d")
    r1 = add_tool.execute(
        title="Algorithms Lecture",
        category="class",
        start_time=f"{tomorrow} 10:00",
        end_time=f"{tomorrow} 11:30",
        location="Room 204",
    )
    r2 = add_tool.execute(
        title="Evening Cafe Shift",
        category="work",
        start_time=f"{tomorrow} 17:00",
    )
    r3 = add_tool.execute(
        title="Problem Set 4 Submission",
        category="deadline",
        start_time=f"{tomorrow} 23:59",
    )
    assert r1.success and r2.success and r3.success

    all_res = get_tool.execute(from_date=tomorrow)
    assert all_res.success
    assert all_res.metadata["count"] == 3
    assert "Algorithms Lecture" in all_res.content
    assert "Evening Cafe Shift" in all_res.content
    assert "Problem Set 4 Submission" in all_res.content

    class_only = get_tool.execute(category="class", from_date=tomorrow)
    assert class_only.success
    assert class_only.metadata["count"] == 1
    assert "Algorithms Lecture" in class_only.content
    assert "Evening Cafe Shift" not in class_only.content


def test_alarm_and_timer_apscheduler_fire(tmp_path):
    db = tmp_path / "assistant.db"
    fired_event = threading.Event()
    fired_payloads: list[dict] = []

    def _on_fire(payload):
        fired_payloads.append(payload)
        fired_event.set()

    set_alert_callback(_on_fire)
    try:
        # Alarm scheduled in the future persists cleanly.
        alarm_tool = SetAlarmTool(db_path=db)
        future_iso = (datetime.now().astimezone() + timedelta(hours=2)).isoformat(
            timespec="seconds"
        )
        alarm_res = alarm_tool.execute(time=future_iso, label="Morning lecture")
        assert alarm_res.success
        assert alarm_res.metadata["kind"] == "alarm"

        # Short timer actually fires via APScheduler background job.
        timer_tool = SetTimerTool(db_path=db)
        timer_res = timer_tool.execute(duration_seconds=0.3, label="Tea steep")
        assert timer_res.success

        assert fired_event.wait(timeout=5.0), "APScheduler timer did not fire in time"
        assert fired_payloads[0]["label"] == "Tea steep"

        # Give SQLite update a brief moment to commit if needed.
        time.sleep(0.05)
        with sqlite3.connect(str(db)) as conn:
            row = conn.execute(
                "SELECT status FROM alarms_timers WHERE id = ?",
                (timer_res.metadata["id"],),
            ).fetchone()
            assert row is not None and row[0] == "fired"
    finally:
        set_alert_callback(None)
        shutdown_alert_scheduler()


def test_ingest_study_pdf_and_quiz_me(tmp_path):
    db = tmp_path / "assistant.db"
    pdf_path = _create_minimal_pdf(
        tmp_path / "ml_lecture_3.pdf",
        [
            "Gradient descent iteratively updates model weights in the negative gradient direction to minimize loss.",
            "Regularization techniques such as L2 weight decay penalize large parameters to prevent overfitting.",
        ],
    )

    ingest = IngestStudyPDFTool(db_path=db)
    res = ingest.execute(file_path=str(pdf_path), title="ML Lecture 3")
    assert res.success
    assert res.metadata["page_count"] == 2
    assert res.metadata["pages_indexed"] == 2

    quiz = QuizMeTool(db_path=db)
    q_res = quiz.execute(topic="overfitting", num_questions=2, difficulty="medium")
    assert q_res.success
    assert q_res.metadata["num_questions"] >= 1
    assert "ML Lecture 3, p. 2" in q_res.content
    assert "Regularization" in q_res.content


def test_dotenv_loader_reads_elevenlabs_key_without_overriding(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "ELEVENLABS_API_KEY=sk_test_from_dotenv\nELEVENLABS_MODEL=eleven_flash_v2_5\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    monkeypatch.setenv("ELEVENLABS_MODEL", "already_set_model")

    loaded = load_env_files([env_file])
    assert loaded == [env_file]
    assert elevenlabs_tts.os.environ["ELEVENLABS_API_KEY"] == "sk_test_from_dotenv"
    assert elevenlabs_tts.os.environ["ELEVENLABS_MODEL"] == "already_set_model"


def test_elevenlabs_model_config_and_fallback_on_missing_key_or_quota(
    monkeypatch, tmp_path, capsys
):
    cfg = JarvisConfig(
        speech=SpeechConfig(
            tts_backend="elevenlabs",
            tts_model="eleven_flash_v2_5",
            voice_id="z3zYFzY2KtTTLjvOecBO",
        )
    )
    assert tts_model_for(cfg) == "eleven_flash_v2_5"

    # 1. Verify voice_id and eleven_flash_v2_5 are passed when key is present.
    backend = ElevenLabsTTSBackend(api_key="sk_dummy_key")
    with patch(
        "openjarvis.speech.elevenlabs_tts._elevenlabs_synthesize",
        return_value=b"fake-mp3",
    ) as synth:
        result = backend.synthesize(
            "Good evening.",
            voice_id="z3zYFzY2KtTTLjvOecBO",
            model="eleven_flash_v2_5",
        )
    assert result.voice_id == "z3zYFzY2KtTTLjvOecBO"
    assert result.metadata["model"] == "eleven_flash_v2_5"
    assert synth.call_args.kwargs["model"] == "eleven_flash_v2_5"

    # 2. Verify clean fallback to terminal when ELEVENLABS_API_KEY is missing
    #    and no local TTS backend is healthy.
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    monkeypatch.setattr(
        "openjarvis.speech._tts_discovery.get_tts_backend",
        lambda preferred="", attempted=None: None,
    )
    res_obj, active, reason = synthesize_with_fallback(
        "Your timer has finished.",
        config=cfg,
        allow_terminal_print=True,
    )
    assert res_obj is None
    assert active == "terminal"
    assert reason
    assert "Your timer has finished." in capsys.readouterr().out

    # 3. Verify clean fallback when ElevenLabs returns HTTP 429 (quota reached).
    monkeypatch.setenv("ELEVENLABS_API_KEY", "sk_quota_exceeded")
    TTSRegistry.register_value("elevenlabs", ElevenLabsTTSBackend)
    req = httpx.Request(
        "POST", "https://api.elevenlabs.io/v1/text-to-speech/z3zYFzY2KtTTLjvOecBO"
    )
    resp_429 = httpx.Response(429, request=req)
    monkeypatch.setattr(elevenlabs_tts.httpx, "post", lambda *a, **kw: resp_429)
    monkeypatch.setattr("openjarvis.core.config.load_config", lambda *a, **kw: cfg)
    monkeypatch.setattr(
        "openjarvis.speech._tts_discovery.get_tts_backend",
        lambda preferred="", attempted=None: None,
    )

    tts_tool = TextToSpeechTool()
    tool_res = tts_tool.execute(text="Quota fallback check.", output_dir=str(tmp_path))
    assert tool_res.success is True
    assert tool_res.metadata["backend"] == "terminal"
    assert tool_res.metadata["fallback"] is True
    assert "429" in tool_res.metadata["fallback_reason"]


def test_user_config_has_elevenlabs_tools_and_british_persona():
    user_config_path = Path.home() / ".openjarvis" / "config.toml"
    cfg = load_config(user_config_path)
    assert cfg.speech.tts_backend == "elevenlabs"
    assert cfg.speech.tts_model == "eleven_flash_v2_5"
    assert cfg.speech.voice_id == "z3zYFzY2KtTTLjvOecBO"
    assert "British" in cfg.agent.default_system_prompt
    enabled = cfg.tools.enabled
    if isinstance(enabled, str):
        enabled_list = [x.strip() for x in enabled.split(",") if x.strip()]
    else:
        enabled_list = list(enabled)
    for name in CUSTOM_TOOL_NAMES:
        assert name in enabled_list
