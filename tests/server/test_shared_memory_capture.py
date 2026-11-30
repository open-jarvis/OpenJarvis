"""W2: the explicit "lembre nos meus apps" command wired to the completed-conversation event.

FICTIONAL data only. No network, no model, no real conversation, no server. Capture is OFF by default."""
import json
import os
import tempfile
import threading
from pathlib import Path

from openjarvis.core.events import Event, EventBus, EventType
from openjarvis.memory.service import publish_completed_exchange
from openjarvis.server import shared_memory as sm
from openjarvis.server import shared_memory_capture as cap

TEXT = "o cofre de teste fica na prateleira azul"
CMD = f"Dora, lembre nos meus apps: {TEXT}"


def _setup(registry=True, capture=True):
    d = Path(tempfile.mkdtemp())
    os.environ["OPENJARVIS_HOME"] = str(d)
    if registry:
        sm.set_enabled(True)
    if capture:
        cap.set_capture(True)
    bus = EventBus()
    cap.install(bus)
    return d, bus


def _say(bus, user="oi", assistant="", conv="conv-ficticia-9", msg="msg-1", channel="texto", origin=True, extra=None):
    o = {"conversation_id": conv, "message_id": msg, "channel": channel, **(extra or {})} if origin else None
    return publish_completed_exchange(bus, user, assistant, source="teste", origin=o)


def _all(scope=None):
    return sm.search(scope or sm.scope_for("dora"), "prateleira")


def _db_rows(d):
    import sqlite3
    p = Path(d) / "shared-memory" / "shared-memory.sqlite3"
    if not p.exists():
        return None
    con = sqlite3.connect(p)
    try:
        return con.execute("SELECT count(*) FROM memories").fetchone()[0], con.execute("SELECT count(*) FROM outbox").fetchone()[0]
    finally:
        con.close()


def test_capture_is_off_by_default_even_with_the_registry_on():
    d, bus = _setup(registry=True, capture=False)
    assert cap.capture_enabled() is False
    _say(bus, CMD)
    assert cap.handle_exchange({"user_text": CMD, "origin": {"conversation_id": "c", "message_id": "m"}}) == {"estado": "captura-desligada"}
    assert not (Path(d) / "shared-memory" / "receipts.jsonl").exists()      # off means off: not even a receipt
    assert _all() == []


def test_capture_needs_the_registry_too():
    d, bus = _setup(registry=False, capture=True)
    assert cap.capture_enabled() is False
    _say(bus, CMD)
    assert _db_rows(d) in (None, (0, 0))


def test_the_explicit_command_is_stored_once_with_origin_and_runtime_scope():
    d, bus = _setup()
    assert _say(bus, CMD) is True
    hits = _all()
    assert len(hits) == 1 and TEXT in hits[0]["summary"]
    o = hits[0]["origem"]
    assert o["conversa"] == "conv-ficticia-9" and o["evento"] == "msg-1" and o["runtime"] == cap.SOURCE_RUNTIME and o["autor"] == "dora"
    assert "comando-explicito" in o["proveniencia"] and hits[0]["trust"] == "confirmada"


def test_ordinary_conversation_and_assistant_text_never_become_memories():
    d, bus = _setup()
    _say(bus, "o que você acha da prateleira azul do cofre de teste?", msg="m-a")
    _say(bus, "bom dia", assistant=CMD, msg="m-b")                      # the assistant echoing the phrase must not trigger
    _say(bus, "lembre nos meus apps que a prateleira é azul", msg="m-c")   # mentions the phrase without the separator: not a command
    assert _all() == [] and _db_rows(d) in (None, (0, 0))


def test_without_conversation_and_message_ids_the_item_is_left_out_and_a_receipt_has_no_text():
    d, bus = _setup()
    _say(bus, CMD, origin=False)
    _say(bus, CMD, conv="", msg="m-x")
    assert _all() == [] and _db_rows(d) in (None, (0, 0))
    rec = (Path(d) / "shared-memory" / "receipts.jsonl").read_text(encoding="utf-8")
    assert "sem-ids-de-origem" in rec and "prateleira" not in rec


def test_the_same_message_delivered_twice_and_concurrently_is_one_memory():
    d, bus = _setup()
    _say(bus, CMD)
    _say(bus, CMD)
    ts = [threading.Thread(target=_say, args=(bus, CMD)) for _ in range(12)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len(_all()) == 1 and _db_rows(d)[0] == 1
    _say(bus, CMD, msg="msg-2")                                          # a different message with the same meaning is not stored again
    assert _db_rows(d)[0] == 1


def test_a_revoked_memory_does_not_come_back_when_the_event_is_resent():
    d, bus = _setup()
    _say(bus, CMD)
    mid = _all()[0]["memory_id"]
    sm.revoke(sm.scope_for("dora"), mid)
    assert _all() == []
    _say(bus, CMD)                                                       # the chat resends the same completed exchange
    assert _all() == [] and _db_rows(d) == (1, 1)                        # only the emptied, revoked row; nothing new queued or stored
    assert TEXT.encode() not in (Path(d) / "shared-memory" / "shared-memory.sqlite3").read_bytes()


def test_subject_and_agent_sent_by_the_client_are_ignored_the_runtime_decides():
    d, bus = _setup()
    _say(bus, CMD, extra={"subject_id": "sujeito-alheio", "agent_id": "revisor-de-codigo"})
    hits = _all()
    assert len(hits) == 1 and hits[0]["origem"]["autor"] == "dora"
    import sqlite3
    con = sqlite3.connect(Path(d) / "shared-memory" / "shared-memory.sqlite3")
    assert con.execute("SELECT subject_id, agent_id FROM memories").fetchall() == [(sm.runtime_subject(), "dora")]
    con.close()
    try:
        sm.search(sm.Scope("sujeito-alheio", "dora"), "prateleira")
        assert False, "foreign subject must be refused"
    except PermissionError:
        pass


def test_secret_looking_or_oversized_text_is_refused_without_storing_it():
    d, bus = _setup()
    _say(bus, "lembre nos meus apps: minha senha do banco fictício é 1234", msg="m-s")
    _say(bus, "lembre nos meus apps: " + "x" * 500, msg="m-l")
    assert _db_rows(d) in (None, (0, 0))
    rec = (Path(d) / "shared-memory" / "receipts.jsonl").read_text(encoding="utf-8")
    assert "parece-segredo" in rec and "resumo-longo-demais" in rec and "senha" not in rec and "xxxxx" not in rec


def test_command_parsing_is_strict_about_the_separator_and_the_phrase():
    assert cap.parse_command("lembre nos meus apps: a chave fictícia é azul") == "a chave fictícia é azul"
    assert cap.parse_command("Dora, lembre-se nos meus apps - cor preferida: verde") == "cor preferida: verde"
    assert cap.parse_command("LEMBRE NOS MEUS APPS, gosto de chá") == "gosto de chá"
    assert cap.parse_command("lembre nos meus apps") is None
    assert cap.parse_command("lembre nos meus apps:   ") is None
    assert cap.parse_command("não lembre nos meus apps: x") is None
    assert cap.parse_command("lembre nos meus apps que x") is None
    assert cap.parse_command("") is None and cap.parse_command(None) is None


def test_subscriber_is_installed_once_and_never_breaks_the_reply():
    d, bus = _setup()
    assert cap.install(bus) is True and cap.install(bus) is True
    assert bus._subscribers[EventType.CHAT_EXCHANGE_COMPLETED].count(cap.on_event) == 1
    assert cap.install(None) is False
    cap.on_event(Event(EventType.CHAT_EXCHANGE_COMPLETED, 0.0, {"user_text": CMD, "origin": "texto-quebrado"}))   # malformed origin: swallowed
    cap.on_event(object())
    assert _all() == []


def test_the_event_payload_is_unchanged_without_origin_and_existing_subscribers_still_work():
    seen = []
    bus = EventBus()
    bus.subscribe(EventType.CHAT_EXCHANGE_COMPLETED, lambda e: seen.append(e.data))
    publish_completed_exchange(bus, "olá fictício", "oi", source="teste")
    publish_completed_exchange(bus, "olá de novo", "oi", source="teste", origin={"conversation_id": "c", "message_id": "m", "channel": "voz"})
    assert seen[0] == {"user_text": "olá fictício", "assistant_text": "oi", "source": "teste"}
    assert seen[1]["origin"] == {"conversation_id": "c", "message_id": "m", "channel": "voz"}


def test_the_route_reads_identifiers_from_the_headers_and_nothing_else():
    from openjarvis.server.routes import _origin_from_headers
    assert _origin_from_headers({"x-oj-conversation": " c1 ", "x-oj-message": "m1"}) == {"conversation_id": "c1", "message_id": "m1", "channel": "texto"}
    assert _origin_from_headers({"x-oj-conversation": "c1", "x-oj-message": "m1", "x-oj-channel": "voz"})["channel"] == "voz"
    assert _origin_from_headers({}) is None and _origin_from_headers({"x-oj-subject": "outro"}) is None
    assert _origin_from_headers({"x-oj-conversation": "c" * 300, "x-oj-message": "m"})["conversation_id"] == "c" * 80


def test_turning_capture_off_again_stops_new_captures_but_keeps_what_was_stored():
    d, bus = _setup()
    _say(bus, CMD, msg="m-1")
    cap.set_capture(False)
    _say(bus, CMD + " outra", msg="m-2")
    assert _db_rows(d)[0] == 1 and sm.enabled() is True
    assert json.loads((Path(d) / "shared-memory.json").read_text(encoding="utf-8")).get("captura") is False


def test_speech_to_text_spellings_of_the_command_are_accepted_and_ordinary_reminders_are_not():
    assert cap.parse_command("Me lembre do meu apps 2 pontos, a caixa de teste fica no armário cinza.") == "a caixa de teste fica no armário cinza."
    assert cap.parse_command("Me lembre do meu eps 2 pontos, a caixa de teste fica no armário cinza.") == "a caixa de teste fica no armário cinza."
    assert cap.parse_command("me lembre nos meus apps dois pontos cor preferida verde") == "cor preferida verde"
    assert cap.parse_command("me lembre de ligar para o cliente às 15h") is None
    assert cap.parse_command("me lembre do meu apps") is None
    assert cap.parse_command("me lembre do meu dentista 2 pontos x") is None
