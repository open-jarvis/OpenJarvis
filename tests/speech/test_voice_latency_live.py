"""Secret-gated first-audio benchmark against the real providers (#669).

Skipped unless ``DEEPSEEK_API_KEY``, ``GEMINI_API_KEY`` and
``OPENJARVIS_GEMINI_LIVE_MODEL`` are set.  It calls paid APIs.  Run it with::

    uv run pytest tests/speech/test_voice_latency_live.py -m live -s

The printed lines are the redacted evidence: traces and a report, no prompts,
answers or audio.  Timing starts when preparation starts, because there is no
Gemini Live final-turn event to start from yet.
"""

from __future__ import annotations

import json
import os
import secrets

import pytest

from openjarvis.speech.authorized_voice import (
    AuthorizedVoicePreparer,
    AuthorizedVoiceStreamer,
    ReadyToAnswer,
    VoiceTurnEventKind,
    VoiceTurnRequest,
)
from openjarvis.speech.committed_sentences import RoutedSentenceGenerator
from openjarvis.speech.voice_renderer import GeminiLiveRenderer, VoiceRenderSession
from openjarvis.speech.voice_trace import (
    MIN_SAMPLES,
    VoiceTurnTracer,
    first_audio_report,
)

_REQUIRED = ("DEEPSEEK_API_KEY", "GEMINI_API_KEY", "OPENJARVIS_GEMINI_LIVE_MODEL")

pytestmark = [
    pytest.mark.live,
    pytest.mark.cloud,
    pytest.mark.skipif(
        not all(os.environ.get(name) for name in _REQUIRED),
        reason=f"needs {', '.join(_REQUIRED)}",
    ),
]

# Written for this benchmark: no user data, nothing that needs a tool.
_PROMPTS = (
    "Giải thích ngắn gọn vì sao bầu trời có màu xanh.",
    "Cho tôi một mẹo để ngủ ngon hơn.",
    "Sự khác nhau giữa bộ nhớ RAM và ổ cứng là gì?",
    "Gợi ý một món ăn sáng đơn giản.",
    "Làm thế nào để học ngoại ngữ hiệu quả?",
)


class _ToolFreeAuthority:
    async def prepare(self, request):
        return ReadyToAnswer(
            request.turn_id,
            {"messages": [{"role": "user", "content": request.payload}]},
        )


@pytest.mark.asyncio
async def test_vietnamese_tool_free_first_audio_meets_the_budget():
    from google import genai

    from openjarvis.engine.cloud import CloudEngine
    from openjarvis.engine.ollama import OllamaEngine

    generator = RoutedSentenceGenerator(
        cloud=CloudEngine(),
        cloud_model=os.environ.get("OPENJARVIS_DEEPSEEK_MODEL", "deepseek-v4-flash"),
        local=OllamaEngine(),
        local_model="qwen3:8b",
    )
    session = VoiceRenderSession(
        GeminiLiveRenderer(
            genai.Client(), model=os.environ["OPENJARVIS_GEMINI_LIVE_MODEL"]
        )
    )
    await session.start()
    records = []
    hash_key, session_id = secrets.token_bytes(32), secrets.token_hex(8)
    try:
        for turn in range(MIN_SAMPLES):
            tracer = VoiceTurnTracer(session_id, hash_key=hash_key)
            ready = None
            request = VoiceTurnRequest(f"turn-{turn}", _PROMPTS[turn % len(_PROMPTS)])
            preparer = AuthorizedVoicePreparer(_ToolFreeAuthority())
            async for event in preparer.prepare(request):
                tracer.observe(event)
                if event.kind is VoiceTurnEventKind.READY:
                    ready = event.outcome
            assert ready is not None
            streamer = AuthorizedVoiceStreamer(generator)
            async for item in session.speak(streamer.stream(ready)):
                tracer.observe(item)
            records.append(tracer.finish())
    finally:
        await session.close()

    report = first_audio_report(records)
    for record in records:
        print(json.dumps(record, ensure_ascii=False))
    print(json.dumps(report))
    assert report["passed"], report
