"""W1 of the shared-memory plan: ONE local registry for the "Dora pessoal compartilhada" collection.

OpenJarvis and OpenClaw keep their own histories and private memories; only this collection has a single authority, and only this
module writes it. It is a small dedicated SQLite (outside any scanned or cloud-synced workspace) that COMPLEMENTS the existing
``FactStore`` and replaces nothing. OFF by default. It never calls a model, a network, an embedding service or anything paid, and a
recalled memory is context with a source and a trust level, never an instruction.

Nothing in this wave is connected to a real conversation: there is no import of history and no capture. Wave W2 connects the explicit
"lembre nos meus apps" command to the completed-exchange event (see docs in the queue for the exact hook).

Who may do what is decided by the RUNTIME, never by the caller's arguments:
- the subject (whose memories these are) comes from ``runtime_subject()``: the Windows user and the OpenJarvis profile folder;
- the agent comes from the ``Scope`` the runtime builds for the calling agent, and only agents listed in ``shared-memory.json``
  (default: dora, openjarvis) may read or write; an event that tries to carry its own ``subject_id`` or ``agent_id`` is refused.

Guarantees (each one has a test):
- required fields or the explicit consent phrase missing -> the item stays OUT (nothing is invented);
- one persistent outbox, de-duplicated by (source_runtime, source_event_id) even when several threads or processes race, retried
  with growing waits, resumable after a restart; events published by this adapter itself are ignored;
- text search only, limited to the subject and the valid (not revoked, not expired) memories; candidates are never returned unless asked;
- a correction creates a new version; a different summary for the same source event is a CONFLICT to confirm, not last-write-wins;
- revoking wipes the stored text and the hashes of its versions, removes it from search and leaves a minimal tombstone so replaying
  the event cannot bring it back;
- receipts carry ids, versions, outcomes and latency, never summaries.
"""
from __future__ import annotations

import ctypes
import getpass
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import unicodedata
import uuid
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path
from typing import Any, NamedTuple

OWN_RUNTIME = "shared-memory-adapter"
CONSENT = "lembre-nos-meus-apps"
KINDS = {"preferencia", "decisao", "compromisso", "fato_confirmado"}
CANDIDATE = "candidato"
DEFAULT_AGENTS = ("dora", "openjarvis")
REQUIRED = ("source_runtime", "source_conversation_id", "source_event_id", "kind", "summary", "provenance")
RUNTIME_OWNED = ("subject_id", "agent_id")           # an event may not carry these: the runtime decides them
MAX_SUMMARY = 400
BACKOFF = (5, 30, 120, 600, 3600)
_LOCK = threading.RLock()
_SECRET = re.compile(r"senha|password|passwd|token|api[ _-]?key|chave\s+(?:de\s+)?(?:api|acesso|privada)|cart[aã]o|cvv|\b\d{4}[ -]?\d{4}[ -]?\d{4}[ -]?\d{4}\b|\d{3}\.?\d{3}\.?\d{3}-?\d{2}", re.I)


class Scope(NamedTuple):
    """Who is acting on whose memories. Built by the runtime (``scope_for``), never filled in from a request."""
    subject_id: str
    agent_id: str


def _home() -> Path:
    return Path(os.environ.get("OPENJARVIS_HOME") or Path.home() / ".openjarvis")


def runtime_subject() -> str:
    """The subject of THIS profile: Windows user + profile folder. Another user or another profile folder is another subject."""
    ident = f"{getpass.getuser().casefold()}|{str(_home().resolve()).casefold()}"
    return "sujeito-" + hashlib.sha256(ident.encode("utf-8")).hexdigest()[:12]


def scope_for(agent_id: str) -> Scope:
    return Scope(runtime_subject(), agent_id)


def folder() -> Path:
    p = _home() / "shared-memory"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _settings() -> dict[str, Any]:
    try:
        d = json.loads((_home() / "shared-memory.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def enabled() -> bool:
    return _settings().get("enabled") is True


def agents_allowed() -> tuple[str, ...]:
    a = _settings().get("agentes")
    return tuple(x for x in a if isinstance(x, str)) if isinstance(a, list) else DEFAULT_AGENTS


def set_enabled(value: bool, agentes: list[str] | None = None) -> None:
    data: dict[str, Any] = {"enabled": bool(value), "updated": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    if agentes is not None:
        data["agentes"] = agentes
    (_home() / "shared-memory.json").write_text(json.dumps(data), encoding="utf-8")


def _authorize(scope: Scope) -> None:
    if scope.agent_id not in agents_allowed():
        raise PermissionError("Este agente não tem acesso à coleção Dora pessoal compartilhada.")
    if scope.subject_id != runtime_subject():
        raise PermissionError("Escopo de outro perfil: recusado.")


def _fold(text: str) -> str:
    t = unicodedata.normalize("NFKD", (text or "").casefold())
    return "".join(c for c in t if not unicodedata.combining(c))


# Semantic de-duplication (deterministic, offline, no model): two summaries mean the same thing when they say the same
# content words once case, accents, plurals, filler words and word order are ignored. Anything that changes the meaning
# must match exactly (numbers, negations); one different content word is enough to keep both memories.
EQUIVALENT_MIN = 0.8
_FILLER = frozenset("""a o as os um uma uns umas de do da dos das em no na nos nas num numa por para pra com que e ou ao aos
    se ja eu meu minha meus minhas seu sua este esta isto esse essa isso aquele aquela lembre lembrar lembra disso dora
    esta estao foi sao eh fica ficam""".split())
_NEGATION = frozenset(["nao", "nunca", "jamais", "nem", "sem", "nenhum", "nenhuma"])


def _tokens(text: str) -> frozenset[str]:
    out = set()
    for w in re.findall(r"[a-z0-9]+", _fold(text)):
        if w in _NEGATION:
            out.add(w)
        elif w not in _FILLER:
            out.add(w[:-1] if len(w) > 3 and w.endswith("s") else w)
    return frozenset(out)


def equivalent(a: str, b: str) -> bool:
    """True when the two summaries say the same thing (see the note above)."""
    ta, tb = _tokens(a), _tokens(b)
    if len(ta) < 3 or len(tb) < 3:
        return _fold(a).split() == _fold(b).split()          # too little to compare by meaning: only an identical text counts
    must = lambda t: {w for w in t if w in _NEGATION or any(c.isdigit() for c in w)}  # noqa: E731
    if must(ta) != must(tb):
        return False
    return len(ta & tb) / len(ta | tb) >= EQUIVALENT_MIN


def _db() -> sqlite3.Connection:
    con = sqlite3.connect(folder() / "shared-memory.sqlite3", timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA secure_delete=ON")           # deleted or overwritten text is zeroed in the file, not just unlinked
    con.executescript("""
    CREATE TABLE IF NOT EXISTS memories (memory_id TEXT PRIMARY KEY, subject_id TEXT NOT NULL, agent_id TEXT NOT NULL, visibility TEXT NOT NULL,
      source_runtime TEXT NOT NULL, source_conversation_id TEXT NOT NULL, source_event_id TEXT NOT NULL, kind TEXT NOT NULL, summary TEXT NOT NULL,
      summary_fold TEXT NOT NULL, provenance TEXT NOT NULL, trust TEXT NOT NULL, version INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
      expires_at TEXT, revoked INTEGER NOT NULL DEFAULT 0, UNIQUE (subject_id, source_runtime, source_event_id));
    CREATE TABLE IF NOT EXISTS versions (memory_id TEXT NOT NULL, version INTEGER NOT NULL, summary_sha256 TEXT NOT NULL, at TEXT NOT NULL, actor TEXT NOT NULL, PRIMARY KEY (memory_id, version));
    CREATE TABLE IF NOT EXISTS tombstones (subject_id TEXT NOT NULL, source_runtime TEXT NOT NULL, source_event_id TEXT NOT NULL, memory_id TEXT NOT NULL, revoked_at TEXT NOT NULL,
      PRIMARY KEY (subject_id, source_runtime, source_event_id));
    CREATE TABLE IF NOT EXISTS outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, subject_id TEXT NOT NULL, agent_id TEXT NOT NULL, source_runtime TEXT NOT NULL,
      source_event_id TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_attempt REAL NOT NULL, enqueued REAL NOT NULL,
      last_error TEXT, UNIQUE (subject_id, source_runtime, source_event_id));
    """)
    return con


@contextmanager
def _conn():
    """A connection that commits on success, rolls back on error and is always CLOSED (no file handle left behind)."""
    con = _db()
    try:
        yield con
        con.commit()
    except BaseException:
        con.rollback()
        raise
    finally:
        con.close()


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _receipt(evento: str, **fields: Any) -> None:
    try:
        with (folder() / "receipts.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": _now(), "evento": evento, **fields}, ensure_ascii=False) + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------------------------------------------------------------------
# intake: validate, then queue
# ---------------------------------------------------------------------------------------------------------------------------
def validate(event: dict[str, Any]) -> tuple[bool, str]:
    carried = [k for k in RUNTIME_OWNED if k in event]
    if carried:
        return False, "campo-reservado-ao-runtime:" + ",".join(carried)
    if event.get("source_runtime") == OWN_RUNTIME:
        return False, "evento-do-proprio-adaptador"
    if event.get("consent") != CONSENT:
        return False, "sem-consentimento-explicito"
    missing = [k for k in REQUIRED if not isinstance(event.get(k), str) or not event[k].strip()]
    if missing:
        return False, "campo-obrigatorio-ausente:" + ",".join(missing)
    if len(event["summary"]) > MAX_SUMMARY:
        return False, "resumo-longo-demais"
    if _SECRET.search(event["summary"]):
        return False, "parece-segredo"
    if event.get("expires_at") and not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}.*", str(event["expires_at"])):
        return False, "expiracao-invalida"
    return True, ""


def propose(scope: Scope, event: dict[str, Any]) -> dict[str, Any]:
    """Queue an eligible event for THIS scope. An ineligible event is refused and nothing about it is stored."""
    if not enabled():
        return {"estado": "desligado"}
    _authorize(scope)
    ok, why = validate(event)
    if not ok:
        _receipt("recusado", motivo=why, source_event_id=str(event.get("source_event_id", ""))[:40])
        return {"estado": "recusado", "motivo": why}
    key = (scope.subject_id, event["source_runtime"], event["source_event_id"])
    with _LOCK, _conn() as con:
        if con.execute("SELECT 1 FROM tombstones WHERE subject_id=? AND source_runtime=? AND source_event_id=?", key).fetchone():
            _receipt("ignorado-tombstone", source_event_id=key[2][:40])
            return {"estado": "ignorado", "motivo": "memória revogada: o mesmo evento não reaparece"}
        if not con.execute("SELECT 1 FROM memories WHERE subject_id=? AND source_runtime=? AND source_event_id=?", key).fetchone():
            new_is_candidate = event["kind"] not in KINDS
            for r in con.execute("SELECT memory_id, summary, trust, expires_at FROM memories WHERE subject_id=? AND revoked=0", (scope.subject_id,)).fetchall():
                if r["expires_at"] and r["expires_at"] <= _now():
                    continue
                if r["trust"] == "candidata" and not new_is_candidate:
                    continue                                   # a confirmation must not be swallowed by a mere candidate
                if equivalent(r["summary"], event["summary"]):
                    _receipt("equivalente", memory_id=r["memory_id"], source_event_id=key[2][:40])
                    return {"estado": "equivalente", "memory_id": r["memory_id"], "motivo": "já existe uma memória que diz o mesmo"}
        try:
            con.execute("INSERT INTO outbox (subject_id, agent_id, source_runtime, source_event_id, payload, status, next_attempt, enqueued) VALUES (?,?,?,?,?,?,?,?)",
                        (key[0], scope.agent_id, key[1], key[2], json.dumps(event, ensure_ascii=False), "pendente", time.time(), time.time()))
        except sqlite3.IntegrityError:
            return {"estado": "duplicado", "motivo": "evento já recebido"}
    return {"estado": "enfileirado"}


# ---------------------------------------------------------------------------------------------------------------------------
# delivery: process the outbox (retry with growing waits, resumable, idempotent)
# ---------------------------------------------------------------------------------------------------------------------------
def _store(con: sqlite3.Connection, subject: str, agent: str, ev: dict[str, Any], enqueued: float) -> dict[str, Any]:
    kind = ev["kind"] if ev["kind"] in KINDS else CANDIDATE
    where = (subject, ev["source_runtime"], ev["source_event_id"])
    row = con.execute("SELECT * FROM memories WHERE subject_id=? AND source_runtime=? AND source_event_id=?", where).fetchone()
    if row is not None:
        if row["summary"] != ev["summary"] and not row["revoked"]:
            return {"estado": "conflito", "memory_id": row["memory_id"], "motivo": "o mesmo evento chegou com outro resumo: confirme qual vale"}
        return {"estado": "ja-registrada", "memory_id": row["memory_id"]}
    mid = "mem_" + hashlib.sha256("|".join(where).encode()).hexdigest()[:16]     # stable, derived from the source, no personal data
    now = _now()
    try:
        con.execute("INSERT INTO memories VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                    (mid, subject, agent, ev.get("visibility") or "dora-pessoal", ev["source_runtime"], ev["source_conversation_id"],
                     ev["source_event_id"], kind, ev["summary"], _fold(ev["summary"]), ev["provenance"], "confirmada" if kind != CANDIDATE else "candidata", 1, now, now, ev.get("expires_at")))
    except sqlite3.IntegrityError:                     # another process won the race for the same source event
        return {"estado": "ja-registrada", "memory_id": mid}
    con.execute("INSERT OR IGNORE INTO versions VALUES (?,?,?,?,?)", (mid, 1, hashlib.sha256(ev["summary"].encode()).hexdigest(), now, ev["source_runtime"]))
    _receipt("registrada", memory_id=mid, version=1, kind=kind, latencia_ms=int((time.time() - enqueued) * 1000))
    return {"estado": "registrada", "memory_id": mid}


def process_queue(scope: Scope, fail_with: Exception | None = None, now: float | None = None) -> dict[str, int]:
    """Deliver the due outbox items of this scope. ``fail_with`` is a test seam that simulates a transient failure."""
    _authorize(scope)
    t = time.time() if now is None else now
    out = {"registradas": 0, "ja_registradas": 0, "conflitos": 0, "falhas": 0}
    with _LOCK, _conn() as con:
        for item in con.execute("SELECT * FROM outbox WHERE subject_id=? AND status='pendente' AND next_attempt<=? ORDER BY id", (scope.subject_id, t)).fetchall():
            con.execute("SAVEPOINT item")            # one savepoint per item: a failure rolls back exactly that item, never a half-written memory
            try:
                if fail_with is not None:
                    raise fail_with
                res = _store(con, item["subject_id"], item["agent_id"], json.loads(item["payload"]), item["enqueued"])
                con.execute("UPDATE outbox SET status=?, attempts=attempts+1, last_error=NULL WHERE id=?", ("concluido" if res["estado"] != "conflito" else "conflito", item["id"]))
                con.execute("RELEASE item")
                out["registradas" if res["estado"] == "registrada" else "conflitos" if res["estado"] == "conflito" else "ja_registradas"] += 1
            except Exception as exc:  # noqa: BLE001 - a delivery failure must never lose the event
                con.execute("ROLLBACK TO item")
                con.execute("RELEASE item")
                n = item["attempts"] + 1
                con.execute("UPDATE outbox SET attempts=?, next_attempt=?, last_error=? WHERE id=?", (n, t + BACKOFF[min(n - 1, len(BACKOFF) - 1)], type(exc).__name__, item["id"]))
                _receipt("falha-transitoria", source_event_id=item["source_event_id"][:40], tentativa=n, erro=type(exc).__name__)
                out["falhas"] += 1
    return out


# ---------------------------------------------------------------------------------------------------------------------------
# read, correct, revoke (every call is scoped by the runtime)
# ---------------------------------------------------------------------------------------------------------------------------
def search(scope: Scope, query: str, include_candidates: bool = False, now: str | None = None) -> list[dict[str, Any]]:
    _authorize(scope)
    q = _fold(query.strip())
    if not q:
        return []
    cutoff = now or _now()
    with _conn() as con:
        rows = con.execute("SELECT * FROM memories WHERE subject_id=? AND revoked=0 AND summary_fold LIKE ? ORDER BY updated_at DESC", (scope.subject_id, f"%{q}%")).fetchall()
    out = []
    for r in rows:
        if r["expires_at"] and r["expires_at"] <= cutoff:
            continue
        if r["trust"] == "candidata" and not include_candidates:
            continue
        out.append({"memory_id": r["memory_id"], "summary": r["summary"], "kind": r["kind"], "trust": r["trust"], "version": r["version"],
                    "origem": {"runtime": r["source_runtime"], "conversa": r["source_conversation_id"], "evento": r["source_event_id"], "autor": r["agent_id"], "proveniencia": r["provenance"]},
                    "atualizada_em": r["updated_at"]})
    _receipt("busca", agente=scope.agent_id, resultados=len(out))
    return out


def correct(scope: Scope, memory_id: str, new_summary: str, actor: str) -> dict[str, Any]:
    _authorize(scope)
    ok, why = validate({"source_runtime": "x", "source_conversation_id": "x", "source_event_id": "x", "kind": "x", "summary": new_summary, "provenance": "x", "consent": CONSENT})
    if not ok:
        return {"estado": "recusado", "motivo": why}
    with _LOCK, _conn() as con:
        r = con.execute("SELECT * FROM memories WHERE memory_id=? AND subject_id=? AND revoked=0", (memory_id, scope.subject_id)).fetchone()
        if r is None:
            return {"estado": "ausente"}
        v, now = r["version"] + 1, _now()
        con.execute("UPDATE memories SET summary=?, summary_fold=?, version=?, updated_at=? WHERE memory_id=?", (new_summary, _fold(new_summary), v, now, memory_id))
        con.execute("INSERT INTO versions VALUES (?,?,?,?,?)", (memory_id, v, hashlib.sha256(new_summary.encode()).hexdigest(), now, actor))
    _receipt("corrigida", memory_id=memory_id, version=v)
    return {"estado": "corrigida", "memory_id": memory_id, "version": v}


def revoke(scope: Scope, memory_id: str) -> dict[str, Any]:
    _authorize(scope)
    with _LOCK, _conn() as con:
        r = con.execute("SELECT * FROM memories WHERE memory_id=? AND subject_id=?", (memory_id, scope.subject_id)).fetchone()
        if r is None:
            return {"estado": "ausente"}
        con.execute("INSERT OR REPLACE INTO tombstones VALUES (?,?,?,?,?)", (r["subject_id"], r["source_runtime"], r["source_event_id"], memory_id, _now()))
        con.execute("UPDATE memories SET revoked=1, summary='', summary_fold='', provenance='', updated_at=? WHERE memory_id=?", (_now(), memory_id))
        con.execute("UPDATE outbox SET payload='{}' WHERE subject_id=? AND source_runtime=? AND source_event_id=?", (r["subject_id"], r["source_runtime"], r["source_event_id"]))
        con.execute("DELETE FROM versions WHERE memory_id=?", (memory_id,))            # not even the hashes of the removed text stay
    vac = sqlite3.connect(folder() / "shared-memory.sqlite3", isolation_level=None, timeout=15)
    vac.execute("VACUUM")                                                                # rewrites the file without the freed pages
    vac.close()
    _receipt("revogada", memory_id=memory_id)
    return {"estado": "revogada", "memory_id": memory_id}


def status(scope: Scope) -> dict[str, Any]:
    _authorize(scope)
    with _conn() as con:
        def c(sql: str) -> int:
            return con.execute(sql, (scope.subject_id,)).fetchone()[0]
        return {"ligado": enabled(), "memorias_validas": c("SELECT COUNT(*) FROM memories WHERE subject_id=? AND revoked=0"),
                "revogadas": c("SELECT COUNT(*) FROM memories WHERE subject_id=? AND revoked=1"),
                "fila_pendente": c("SELECT COUNT(*) FROM outbox WHERE subject_id=? AND status='pendente'"),
                "conflitos": c("SELECT COUNT(*) FROM outbox WHERE subject_id=? AND status='conflito'")}


# ---------------------------------------------------------------------------------------------------------------------------
# sealed backup (Windows DPAPI, current user): no secrets are in the registry, and none are copied
# ---------------------------------------------------------------------------------------------------------------------------
class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _dpapi(raw: bytes, protect: bool) -> bytes:
    buf = ctypes.create_string_buffer(raw)
    src, out = _Blob(len(raw), ctypes.cast(buf, ctypes.c_void_p)), _Blob()
    fn = getattr(ctypes.WinDLL("crypt32", use_last_error=True), "CryptProtectData" if protect else "CryptUnprotectData")
    fn.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    fn.restype = wintypes.BOOL
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = ctypes.c_void_p
        free(out.data)


def backup(scope: Scope) -> Path:
    _authorize(scope)
    with _conn() as con:
        con.execute("PRAGMA wal_checkpoint(FULL)")
    target = folder() / f"backup-{time.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}.sealed"
    target.write_bytes(_dpapi((folder() / "shared-memory.sqlite3").read_bytes(), True))
    return target


def restore_preview(scope: Scope, backup_path: Path) -> int:
    """Bytes recovered from a sealed backup (proves it opens); it does not overwrite the live registry."""
    _authorize(scope)
    return len(_dpapi(Path(backup_path).read_bytes(), False))
