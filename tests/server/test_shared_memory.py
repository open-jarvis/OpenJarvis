"""W1 of the shared-memory plan: local registry proofs with FICTIONAL data only (no network, no model, no real conversation)."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from openjarvis.server import shared_memory as sm

SRC = str(Path(__file__).resolve().parents[2] / "src")
DORA = "dora"


def _setup(on=True):
    d = Path(tempfile.mkdtemp())
    os.environ["OPENJARVIS_HOME"] = str(d)
    if on:
        sm.set_enabled(True)
    return d


def _scope(agent=DORA):
    return sm.scope_for(agent)


def _event(n=1, summary="Preferência fictícia: o aparelho de teste usa a cor verde-musgo", **over):
    ev = {"source_runtime": "openjarvis", "source_conversation_id": "conv-ficticia-1", "source_event_id": f"evt-{n}", "kind": "preferencia",
          "summary": summary, "provenance": "evento fictício de teste", "consent": sm.CONSENT}
    ev.update(over)
    return ev


def _py(code, home, env_extra=None):
    """Run python code in a FRESH interpreter (new process, new database connections) against the same profile folder."""
    env = {**os.environ, "OPENJARVIS_HOME": str(home), **(env_extra or {})}
    cp = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, r'{SRC}')\n" + code], capture_output=True, text=True, timeout=120, env=env)
    assert cp.returncode == 0, cp.stderr[-600:]
    return cp.stdout.strip()


def _refused(fn):
    try:
        fn()
    except PermissionError:
        return True
    return False


def test_it_is_off_by_default_and_a_disabled_registry_accepts_nothing():
    _setup(on=False)
    assert sm.enabled() is False and sm.propose(_scope(), _event()) == {"estado": "desligado"}
    assert sm.status(_scope())["memorias_validas"] == 0


def test_a_written_memory_is_read_back_after_the_database_is_reopened_by_another_process():
    d = _setup()
    assert sm.propose(_scope(), _event())["estado"] == "enfileirado"
    assert sm.process_queue(_scope())["registradas"] == 1
    out = _py("from openjarvis.server import shared_memory as sm\nh=sm.search(sm.scope_for('dora'),'verde-musgo')\nimport json;print(json.dumps(h,ensure_ascii=False))", d)
    hit = json.loads(out)[0]
    assert hit["summary"].startswith("Preferência fictícia") and hit["version"] == 1 and hit["trust"] == "confirmada"
    assert hit["origem"] == {"runtime": "openjarvis", "conversa": "conv-ficticia-1", "evento": "evt-1", "autor": "dora", "proveniencia": "evento fictício de teste"}
    assert hit["memory_id"].startswith("mem_") and "verde" not in hit["memory_id"]


def test_the_same_event_twice_never_creates_two_memories_and_a_restart_resumes_the_queue():
    d = _setup()
    sm.propose(_scope(), _event())
    assert sm.propose(_scope(), _event())["estado"] == "duplicado"
    sm.propose(_scope(), _event(2, "Compromisso fictício: revisão do teste toda sexta", kind="compromisso"))
    assert sm.status(_scope())["fila_pendente"] == 2
    assert _py("from openjarvis.server import shared_memory as sm\nprint(sm.status(sm.scope_for('dora'))['fila_pendente'])", d) == "2"      # the queue survives a restart
    assert sm.process_queue(_scope())["registradas"] == 2
    assert sm.process_queue(_scope()) == {"registradas": 0, "ja_registradas": 0, "conflitos": 0, "falhas": 0}
    assert sm.status(_scope())["memorias_validas"] == 2


def test_concurrent_attempts_in_one_process_still_produce_exactly_one_memory():
    _setup()
    results, errors = [], []

    def worker():
        try:
            results.append(sm.propose(_scope(), _event(7))["estado"])
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))

    threads = [threading.Thread(target=worker) for _ in range(16)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and results.count("enfileirado") == 1 and results.count("duplicado") == 15
    done = []
    pt = [threading.Thread(target=lambda: done.append(sm.process_queue(_scope()))) for _ in range(8)]
    [t.start() for t in pt]
    [t.join() for t in pt]
    assert sum(r["registradas"] for r in done) == 1 and sum(r["falhas"] for r in done) == 0
    assert sm.status(_scope())["memorias_validas"] == 1 and len(sm.search(_scope(), "verde-musgo")) == 1


def test_concurrent_attempts_from_separate_processes_still_produce_exactly_one_memory():
    d = _setup()
    code = ("from openjarvis.server import shared_memory as sm\n"
            "s=sm.scope_for('dora')\n"
            "ev={'source_runtime':'openjarvis','source_conversation_id':'conv-p','source_event_id':'evt-proc','kind':'preferencia','summary':'Preferência fictícia entre processos','provenance':'teste','consent':sm.CONSENT}\n"
            "print(sm.propose(s,ev)['estado'], sm.process_queue(s)['falhas'])")
    procs = [subprocess.Popen([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, r'{SRC}')\n" + code], env={**os.environ, "OPENJARVIS_HOME": str(d)},
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(5)]
    outs = [p.communicate(timeout=120) for p in procs]
    assert all(p.returncode == 0 for p in procs), [o[1][-300:] for o in outs]
    states = [o[0].split()[0] for o in outs]
    assert states.count("enfileirado") == 1 and states.count("duplicado") == 4
    assert sm.status(_scope())["memorias_validas"] == 1 and len(sm.search(_scope(), "entre processos")) == 1


def test_isolation_by_profile_another_windows_user_or_a_foreign_scope_sees_and_changes_nothing():
    d = _setup()
    sm.propose(_scope(), _event())
    sm.process_queue(_scope())
    mid = sm.search(_scope(), "verde-musgo")[0]["memory_id"]
    other = _py("from openjarvis.server import shared_memory as sm\nprint(sm.runtime_subject())", d, {"USERNAME": "outro-usuario-ficticio", "USER": "outro-usuario-ficticio", "LOGNAME": "outro-usuario-ficticio"})
    assert other != sm.runtime_subject()                                                   # another Windows user is another subject
    foreign = sm.Scope("sujeito-de-outro-perfil", DORA)
    for call in (lambda: sm.search(foreign, "verde"), lambda: sm.propose(foreign, _event(9)), lambda: sm.process_queue(foreign), lambda: sm.correct(foreign, mid, "x", "y"),
                 lambda: sm.revoke(foreign, mid), lambda: sm.status(foreign), lambda: sm.backup(foreign)):
        assert _refused(call)
    assert len(sm.search(_scope(), "verde-musgo")) == 1                                    # nothing of it leaked or changed


def test_isolation_by_agent_only_agents_the_runtime_allows_can_read_or_write():
    _setup()
    sm.propose(_scope(), _event())
    sm.process_queue(_scope())
    for agent in ("revisor-de-codigo", "triagem", "claw3d", "agente-novo-ficticio"):
        s = _scope(agent)
        for call in (lambda s=s: sm.search(s, "verde"), lambda s=s: sm.propose(s, _event(3)), lambda s=s: sm.status(s)):
            assert _refused(call), agent
    assert len(sm.search(_scope("openjarvis"), "verde-musgo")) == 1                         # the second allowed reader
    sm.set_enabled(True, agentes=["dora"])                                                  # the owner narrows it further
    assert _refused(lambda: sm.search(_scope("openjarvis"), "verde")) and len(sm.search(_scope(DORA), "verde-musgo")) == 1


def test_the_scope_is_decided_by_the_runtime_an_event_cannot_carry_its_own_subject_or_agent():
    d = _setup()
    assert sm.propose(_scope(), _event(1, subject_id="sujeito-forjado"))["motivo"] == "campo-reservado-ao-runtime:subject_id"
    assert sm.propose(_scope(), _event(2, agent_id="dora", subject_id="x"))["motivo"] == "campo-reservado-ao-runtime:subject_id,agent_id"
    sm.propose(_scope("openjarvis"), _event(3))
    sm.process_queue(_scope("openjarvis"))
    hit = sm.search(_scope(), "verde-musgo")[0]
    assert hit["origem"]["autor"] == "openjarvis"                                           # the author is the runtime's scope, not a field of the event
    import sqlite3
    row = sqlite3.connect(d / "shared-memory" / "shared-memory.sqlite3").execute("SELECT subject_id, agent_id FROM memories").fetchone()
    assert row == (sm.runtime_subject(), "openjarvis")


def test_a_transient_failure_keeps_the_event_retries_later_and_never_duplicates():
    _setup()
    sm.propose(_scope(), _event())
    t0 = time.time()
    assert sm.process_queue(_scope(), fail_with=ConnectionError("rede"), now=t0)["falhas"] == 1
    assert sm.status(_scope())["fila_pendente"] == 1 and sm.search(_scope(), "verde") == []
    assert sm.process_queue(_scope(), now=t0 + 1)["registradas"] == 0                       # too early: the wait grew, nothing is retried yet
    assert sm.process_queue(_scope(), now=t0 + 6)["registradas"] == 1                       # first backoff (5 s) elapsed
    assert len(sm.search(_scope(), "verde")) == 1
    receipts = (sm.folder() / "receipts.jsonl").read_text(encoding="utf-8")
    assert "falha-transitoria" in receipts and "ConnectionError" in receipts and "verde-musgo" not in receipts


def test_events_without_consent_or_required_fields_or_with_secrets_are_kept_out_and_own_events_are_ignored():
    _setup()
    assert sm.propose(_scope(), _event(1, consent="outra"))["motivo"] == "sem-consentimento-explicito"
    assert sm.propose(_scope(), {**_event(2), "source_conversation_id": ""})["motivo"].startswith("campo-obrigatorio-ausente:source_conversation_id")
    assert sm.propose(_scope(), _event(3, summary="minha senha do banco é 1234"))["motivo"] == "parece-segredo"
    assert sm.propose(_scope(), _event(4, source_runtime=sm.OWN_RUNTIME))["motivo"] == "evento-do-proprio-adaptador"
    assert sm.propose(_scope(), _event(5, summary="x" * 401))["motivo"] == "resumo-longo-demais"
    assert sm.status(_scope())["fila_pendente"] == 0 and sm.process_queue(_scope())["registradas"] == 0


def test_uncertain_kinds_are_candidates_and_expired_memories_are_hidden():
    _setup()
    sm.propose(_scope(), _event(1, "Resultado de ferramenta fictício: talvez a cor seja azul", kind="resultado_de_ferramenta"))
    sm.propose(_scope(), _event(2, "Compromisso fictício vencido de teste", kind="compromisso", expires_at="2026-11-01T00:00:00-04:00"))
    sm.process_queue(_scope())
    assert sm.search(_scope(), "azul") == []
    c = sm.search(_scope(), "azul", include_candidates=True)
    assert len(c) == 1 and c[0]["trust"] == "candidata" and c[0]["kind"] == "candidato"
    assert sm.search(_scope(), "vencido", now="2026-11-29T12:00:00-04:00") == []
    assert len(sm.search(_scope(), "vencido", now="2026-10-01T12:00:00-04:00")) == 1


def test_a_correction_is_a_new_version_and_a_different_summary_for_the_same_event_is_a_conflict():
    _setup()
    sm.propose(_scope(), _event())
    sm.process_queue(_scope())
    mid = sm.search(_scope(), "verde-musgo")[0]["memory_id"]
    assert sm.correct(_scope(), mid, "Preferência fictícia corrigida: a cor do teste é cinza-grafite", "dono") == {"estado": "corrigida", "memory_id": mid, "version": 2}
    assert sm.search(_scope(), "verde-musgo") == [] and sm.search(_scope(), "cinza-grafite")[0]["version"] == 2
    with sm._conn() as con:                                 # simulate an outbox that was cleaned up, so the same source event can arrive again
        con.execute("DELETE FROM outbox")
    assert sm.propose(_scope(), _event(summary="Preferência fictícia contraditória sobre outra cor"))["estado"] == "enfileirado"
    out = sm.process_queue(_scope())
    assert out["conflitos"] == 1 and out["registradas"] == 0
    assert len(sm.search(_scope(), "cinza-grafite")) == 1 and sm.search(_scope(), "contraditória") == []    # the memory was NOT overwritten
    assert sm.status(_scope())["conflitos"] == 1


def test_revoking_removes_search_wipes_the_text_and_a_replay_from_any_process_cannot_bring_it_back():
    d = _setup()
    sm.propose(_scope(), _event(1, "O código fictício do teste de memória é azul-quase-violeta-77"))
    sm.process_queue(_scope())
    mid = sm.search(_scope(), "azul-quase-violeta")[0]["memory_id"]
    assert sm.revoke(_scope(), mid)["estado"] == "revogada"
    assert sm.search(_scope(), "azul-quase-violeta") == []
    raw = b"".join(p.read_bytes() for p in (d / "shared-memory").glob("shared-memory.sqlite3*"))
    assert b"azul-quase-violeta" not in raw and "azul-quase-violeta".encode("utf-16-le") not in raw     # not even freed pages keep the text
    again = {"source_runtime": "openjarvis", "source_conversation_id": "conv-ficticia-1", "source_event_id": "evt-1", "kind": "preferencia",
             "summary": "O código fictício do teste de memória é azul-quase-violeta-77", "provenance": "reenvio", "consent": sm.CONSENT}
    assert sm.propose(_scope(), again)["estado"] == "ignorado" and sm.process_queue(_scope())["registradas"] == 0
    other_proc = _py("from openjarvis.server import shared_memory as sm\ns=sm.scope_for('dora')\n"
                     "ev={'source_runtime':'openjarvis','source_conversation_id':'conv-ficticia-1','source_event_id':'evt-1','kind':'preferencia','summary':'O código fictício do teste de memória é azul-quase-violeta-77','provenance':'reenvio','consent':sm.CONSENT}\n"
                     "print(sm.propose(s,ev)['estado'], len(sm.search(s,'azul-quase-violeta')))", d)
    assert other_proc == "ignorado 0"                                                                    # the tombstone survives reopening the database
    assert sm.search(_scope(), "azul-quase-violeta") == [] and sm.status(_scope())["revogadas"] == 1
    receipts = (d / "shared-memory" / "receipts.jsonl").read_text(encoding="utf-8")
    assert "revogada" in receipts and "ignorado-tombstone" in receipts and "azul-quase" not in receipts


def test_a_sealed_backup_opens_and_does_not_contain_the_text_in_the_clear():
    _setup()
    sm.propose(_scope(), _event(1, "Preferência fictícia de teste do backup selado"))
    sm.process_queue(_scope())
    b = sm.backup(_scope())
    assert b.exists() and b.suffix == ".sealed" and b"backup selado" not in b.read_bytes()
    assert sm.restore_preview(_scope(), b) > 0 and sm.status(_scope())["memorias_validas"] == 1
