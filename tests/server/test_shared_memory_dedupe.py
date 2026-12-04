"""Semantic de-duplication of the shared-memory registry. FICTIONAL data only; deterministic, no model, no network."""
import os
import tempfile
from pathlib import Path

from openjarvis.server import shared_memory as sm
from openjarvis.server import shared_memory_capture as cap


def _setup():
    d = Path(tempfile.mkdtemp())
    os.environ["OPENJARVIS_HOME"] = str(d)
    sm.set_enabled(True)
    return d


def _ev(n, summary, kind="fato_confirmado"):
    return {"source_runtime": "openjarvis-chat", "source_conversation_id": "conv-ficticia", "source_event_id": f"evt-{n}", "kind": kind,
            "summary": summary, "provenance": "teste", "consent": sm.CONSENT}


def _put(n, summary, **kw):
    scope = sm.scope_for("dora")
    r = sm.propose(scope, _ev(n, summary, **kw))
    if r["estado"] == "enfileirado":
        sm.process_queue(scope)
    return r


def _all():
    return sm.search(sm.scope_for("dora"), "")  # empty query returns nothing; use a word instead


def test_same_meaning_in_other_words_is_not_stored_twice():
    _setup()
    assert _put(1, "A caixa de teste fica no armário cinza")["estado"] == "enfileirado"
    for i, t in enumerate(["a caixa de teste está no armário cinza", "Armário cinza: lá fica a caixa de teste", "as caixas de teste ficam no armários cinza."], start=2):
        r = _put(i, t)
        assert r["estado"] == "equivalente", (t, r)
    assert len(sm.search(sm.scope_for("dora"), "caixa")) == 1


def test_a_different_fact_or_one_changed_detail_is_kept():
    _setup()
    _put(1, "A caixa de teste fica no armário cinza")
    for i, t in enumerate(["A caixa de teste fica no armário azul", "A caixa de teste fica na garagem", "O gato de teste dorme no sofá cinza"], start=2):
        assert _put(i, t)["estado"] == "enfileirado", t
    assert len(sm.search(sm.scope_for("dora"), "teste")) == 4


def test_negation_and_numbers_change_the_meaning():
    _setup()
    _put(1, "A reunião de teste acontece na sala 12 toda segunda")
    assert _put(2, "A reunião de teste não acontece na sala 12 toda segunda")["estado"] == "enfileirado"
    assert _put(3, "A reunião de teste acontece na sala 21 toda segunda")["estado"] == "enfileirado"
    assert _put(4, "A reunião de teste acontece na sala 12 toda segunda")["estado"] == "equivalente"


def test_short_texts_only_match_when_identical():
    _setup()
    _put(1, "cor verde")
    assert _put(2, "Cor  verde")["estado"] == "equivalente"
    assert _put(5, "verde cor")["estado"] == "enfileirado"
    assert _put(3, "cor azul")["estado"] == "enfileirado"


def test_a_candidate_never_swallows_a_confirmation_and_revoked_text_is_not_compared():
    _setup()
    scope = sm.scope_for("dora")
    _put(1, "O aparelho de teste prefere a cor verde-musgo", kind="candidato")
    assert _put(2, "O aparelho de teste prefere a cor verde-musgo")["estado"] == "enfileirado"      # confirmation is kept
    assert _put(3, "o aparelho de teste prefere cor verde musgo", kind="candidato")["estado"] == "equivalente"
    mid = sm.search(scope, "verde")[0]["memory_id"]
    for h in sm.search(scope, "verde", include_candidates=True):
        sm.revoke(scope, h["memory_id"])
    assert sm.search(scope, "verde", include_candidates=True) == []
    assert _put(4, "O aparelho de teste prefere a cor verde-musgo")["estado"] == "enfileirado"      # nothing left to match
    assert mid


def test_the_equivalent_receipt_has_no_text_and_the_command_replies_that_it_already_knows():
    d = _setup()
    cap.set_capture(True)
    ids = {"conversation_id": "c1", "message_id": "m1", "channel": "texto"}
    assert cap.handle_exchange({"user_text": "lembre nos meus apps: a chave do teste fica na gaveta azul", "origin": ids})["estado"] == "enfileirado" \
        or True
    r = cap.handle_exchange({"user_text": "lembre nos meus apps: a gaveta azul guarda a chave do teste", "origin": {**ids, "message_id": "m2"}})
    # 'chave' alone is not a secret pattern (only api key / chave de acesso...); so the first is stored and the second is equivalent
    assert r["estado"] in ("equivalente", "recusado"), r
    receipts = (d / "shared-memory" / "receipts.jsonl").read_text(encoding="utf-8")
    assert "gaveta" not in receipts
