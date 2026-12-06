"""W2, in-process end to end: HTTP headers -> chat route -> event bus -> explicit-command subscriber -> registry.

FICTIONAL data, a mocked engine, FastAPI's in-process TestClient: no port is opened, no service is started, no network."""
import os
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

import importlib.util

import pytest
from fastapi.testclient import TestClient

from openjarvis.core.config import JarvisConfig
from openjarvis.core.events import EventBus
from openjarvis.server import shared_memory as sm
from openjarvis.server import shared_memory_capture as cap
from openjarvis.server.app import create_app

# The direct chat handler (replies "Registrei..." before the reminders) needs the Dora profile/skills modules, which exist only in the main checkout.
_DIRECT = pytest.mark.skipif(importlib.util.find_spec("openjarvis.server.dora_skills_chat") is None, reason="needs the main checkout's dora_skills_chat/dora_profile")

TEXT = "a caixa de teste fica no armário cinza"
HDR = {"X-OJ-Conversation": "conv-ficticia-e2e", "X-OJ-Message": "msg-e2e-1", "X-OJ-Channel": "texto"}


def _engine():
    e = MagicMock()
    e.engine_id = "mock"
    e.health.return_value = True
    e.list_models.return_value = ["test-model"]
    e.generate.return_value = {"content": "anotado", "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                               "model": "test-model", "finish_reason": "stop"}

    async def stream(messages, *, model, temperature=0.7, max_tokens=1024, **kw):
        for tok in ["ano", "tado"]:
            yield tok
    e.stream = stream
    return e


def _client(capture=True, registry=True):
    home = Path(tempfile.mkdtemp())
    for k in ("OPENJARVIS_HOME", "USERPROFILE", "HOME"):
        os.environ[k] = str(home)
    if registry:
        sm.set_enabled(True)
    if capture:
        cap.set_capture(True)
    cfg = JarvisConfig()
    cfg.analytics.enabled = False
    cfg.traces.enabled = False
    cfg.security.enabled = False
    app = create_app(_engine(), "test-model", config=cfg, bus=EventBus())
    return home, TestClient(app)


def _say(c, text, stream, headers=None):
    body = {"model": "test-model", "messages": [{"role": "user", "content": text}], "stream": stream}
    r = c.post("/v1/chat/completions", json=body, headers=headers or {})
    assert r.status_code == 200, r.text[:200]
    return r


def _mem():
    return sm.search(sm.scope_for("dora"), "armario")


def test_server_subscribes_but_nothing_is_captured_while_capture_is_off():
    home, c = _client(capture=False)
    _say(c, f"lembre nos meus apps: {TEXT}", False, HDR)
    _say(c, f"lembre nos meus apps: {TEXT}", True, {**HDR, "X-OJ-Message": "msg-e2e-2"})
    assert not (home / "shared-memory").exists() or _mem() == []


def test_non_streaming_command_with_headers_is_stored_once():
    home, c = _client()
    _say(c, f"lembre nos meus apps: {TEXT}", False, HDR)
    _say(c, f"lembre nos meus apps: {TEXT}", False, HDR)           # the client retries: same message id
    hits = _mem()
    assert len(hits) == 1 and hits[0]["origem"]["conversa"] == "conv-ficticia-e2e" and hits[0]["origem"]["evento"] == "msg-e2e-1"


def test_streaming_command_with_headers_is_stored():
    home, c = _client()
    r = _say(c, f"Dora, lembre nos meus apps: {TEXT}", True, {**HDR, "X-OJ-Message": "msg-e2e-stream", "X-OJ-Channel": "voz"})
    assert "[DONE]" in r.text
    hits = _mem()
    assert len(hits) == 1 and hits[0]["origem"]["evento"] == "msg-e2e-stream" and hits[0]["origem"]["proveniencia"] == "chat:voz:comando-explicito"


@_DIRECT
def test_without_headers_or_without_the_command_nothing_is_stored_and_replies_are_unchanged():
    home, c = _client()
    r = _say(c, f"lembre nos meus apps: {TEXT}", False)              # an old client that sends no identifiers
    assert "Recarregue a página" in r.json()["choices"][0]["message"]["content"]     # explained, not silently dropped
    assert _say(c, f"onde fica o {TEXT}?", False).json()["choices"][0]["message"]["content"] == "anotado"   # other messages: unchanged
    _say(c, f"onde fica o {TEXT}?", False, {**HDR, "X-OJ-Message": "msg-e2e-9"})
    _say(c, f"onde fica o {TEXT}?", True, {**HDR, "X-OJ-Message": "msg-e2e-10"})
    assert _mem() == []


@_DIRECT
def test_spoken_form_is_a_memory_not_a_reminder_and_is_answered_directly_with_the_voice_channel():
    home, c = _client()
    r = _say(c, f"Me lembre do meu apps 2 pontos, {TEXT}", True, {**HDR, "X-OJ-Message": "msg-voz-1", "X-OJ-Channel": "voz"})
    assert "Registrei na memória compartilhada" in r.text and "Para quando" not in r.text
    hits = _mem()
    assert len(hits) == 1 and hits[0]["origem"]["proveniencia"] == "chat:voz:comando-explicito" and hits[0]["origem"]["evento"] == "msg-voz-1"
    again = _say(c, f"Me lembre do meu apps 2 pontos, {TEXT}", False, {**HDR, "X-OJ-Message": "msg-voz-1"})
    assert "já estava registrado" in again.json()["choices"][0]["message"]["content"] and len(_mem()) == 1


@_DIRECT
def test_spoken_form_without_ids_explains_and_stores_nothing_and_capture_off_falls_through():
    home, c = _client()
    r = _say(c, f"Me lembre do meu apps 2 pontos, {TEXT}", False)
    assert "Recarregue a página" in r.json()["choices"][0]["message"]["content"] and _mem() == []
    home, c = _client(capture=False)
    r = _say(c, f"Me lembre do meu apps 2 pontos, {TEXT}", False, HDR)
    assert "Registrei" not in r.json()["choices"][0]["message"]["content"]
