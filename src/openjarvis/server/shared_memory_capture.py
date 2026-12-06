"""W2: the explicit "lembre nos meus apps" command, wired to the completed-conversation event.

INACTIVE BY DEFAULT. Nothing is captured unless BOTH are on in ``shared-memory.json``:
``enabled`` (the W1 registry) and ``captura`` (this adapter). With either off, the subscriber returns
at once without parsing the text, storing anything or writing a receipt.

Rules (from the plan):
- Only the USER's words can trigger a memory; the assistant's text is never read.
- Only the explicit command stores anything. Ordinary conversation is never captured.
- The event must carry the conversation id and the message id (``origin``); without them the item is
  left out instead of inventing authorship.
- Subject and agent come from the runtime (``scope_for``), never from the event or the client.
- A refused or ignored item leaves a receipt without the text.
"""
from __future__ import annotations

import re
from typing import Any

from openjarvis.server import shared_memory as sm

SOURCE_RUNTIME = "openjarvis-chat"
AGENT = "dora"
MAX_TEXT = sm.MAX_SUMMARY

# "lembre nos meus apps: <texto>"  (also "Dora, lembre-se nos meus apps - <texto>"). The separator is required so
# a sentence that merely mentions the phrase is not a command. Speech-to-text writes the same command in other ways
# ("Me lembre do meu apps 2 pontos, ...", "... eps dois pontos ..."), so those spellings count too: still the phrase
# "lembre ... meus apps" plus a separator, nothing looser.
_COMMAND = re.compile(
    r"^\s*(?:dora\s*[,:]?\s*)?(?:me\s+)?lembre(?:-se)?\s+(?:disso\s+)?(?:n?[oa]s?|d[oea]s?)\s+meus?\s+(?:app|ap|ep|api)s?\s*"
    r"(?:[:\-–—,]|(?:dois|2)\s+pontos?[:,]?)\s*(?P<texto>.+?)\s*$",
    re.IGNORECASE | re.DOTALL,
)


def capture_enabled() -> bool:
    """True only when the registry is on AND capture was turned on explicitly. Default: off."""
    return sm.enabled() and sm._settings().get("captura") is True


def set_capture(value: bool) -> None:
    """Turn capture on or off, keeping the registry's own settings."""
    data = dict(sm._settings())
    data["captura"] = bool(value)
    (sm._home() / "shared-memory.json").write_text(__import__("json").dumps(data), encoding="utf-8")


def parse_command(user_text: str) -> str | None:
    """The text to remember when the user's message is the explicit command, else None."""
    m = _COMMAND.match(user_text or "")
    if not m:
        return None
    texto = " ".join(m.group("texto").split())
    return texto or None


def handle_exchange(data: dict[str, Any]) -> dict[str, Any]:
    """Process one completed exchange (the payload of CHAT_EXCHANGE_COMPLETED)."""
    if not capture_enabled():
        return {"estado": "captura-desligada"}
    texto = parse_command(str(data.get("user_text", "") or ""))
    if texto is None:
        return {"estado": "sem-comando"}
    origin = data.get("origin") or {}
    conv = str(origin.get("conversation_id", "") or "").strip()
    msg = str(origin.get("message_id", "") or "").strip()
    if not conv or not msg:
        sm._receipt("recusado", motivo="sem-ids-de-origem")
        return {"estado": "recusado", "motivo": "sem-ids-de-origem"}
    if len(texto) > MAX_TEXT:
        sm._receipt("recusado", motivo="resumo-longo-demais", source_event_id=msg[:40])
        return {"estado": "recusado", "motivo": "resumo-longo-demais"}
    event = {
        "source_runtime": SOURCE_RUNTIME,
        "source_conversation_id": conv,
        "source_event_id": msg,
        "kind": "fato_confirmado",  # the user asked for it explicitly
        "summary": texto,
        "provenance": "chat:" + str(origin.get("channel") or "texto") + ":comando-explicito",
        "consent": sm.CONSENT,
    }
    scope = sm.scope_for(AGENT)
    result = sm.propose(scope, event)
    if result.get("estado") == "enfileirado":
        sm.process_queue(scope)
    return result


def on_event(event: Any) -> None:
    """EventBus subscriber. Never raises: memory is best-effort and must not break a reply."""
    try:
        handle_exchange(getattr(event, "data", None) or {})
    except Exception:  # noqa: BLE001
        pass


def install(bus: Any) -> bool:
    """Subscribe to completed exchanges (idempotent). Safe to call while capture is off."""
    if bus is None:
        return False
    from openjarvis.core.events import EventType

    listeners = getattr(bus, "_subscribers", {}).get(EventType.CHAT_EXCHANGE_COMPLETED, [])
    if on_event in listeners:
        return True
    bus.subscribe(EventType.CHAT_EXCHANGE_COMPLETED, on_event)
    return True


_REPLIES = {
    "sem-ids-de-origem": "Não consegui registrar: esta página não enviou os identificadores da conversa. Recarregue a página e repita.",
    "resumo-longo-demais": "Não registrei: o texto é longo demais. Diga uma frase curta.",
    "parece-segredo": "Não registrei: o texto parece conter um segredo (senha, chave, documento). Não guardo isso.",
}


async def handle_command(body: Any, request: Any = None):
    """Chat handler placed BEFORE the reminder handler: "me lembre do meu apps: x" is a memory, not a reminder.

    Returns None (so the normal chat flow continues) unless capture is on AND the message is the explicit command.
    """
    import asyncio

    msgs = getattr(body, "messages", None)
    if not msgs or msgs[-1].role != "user" or not isinstance(msgs[-1].content, str):
        return None
    if not capture_enabled() or parse_command(msgs[-1].content) is None:
        return None
    from openjarvis.prompt import dora_profile as dp
    from openjarvis.server.dora_skills_chat import _direct
    from openjarvis.server.routes import _origin_from_headers

    if not dp.memory_allowed():
        return None
    origin = _origin_from_headers(request.headers) if request is not None else None
    result = await asyncio.to_thread(handle_exchange, {"user_text": msgs[-1].content, "origin": origin or {}})
    estado = result.get("estado")
    if estado in ("registrada", "enfileirado", "duplicado", "ja-registrada"):
        return _direct(body, "[expressao: neutro] Registrei na memória compartilhada: " + (parse_command(msgs[-1].content) or "") + (" (já estava registrado)" if estado in ("duplicado", "ja-registrada") else ""))
    if estado == "equivalente":
        return _direct(body, "[expressao: neutro] Já tenho isso na memória compartilhada (com outras palavras), então não dupliquei: " + (parse_command(msgs[-1].content) or ""))
    if estado == "ignorado":
        return _direct(body, "[expressao: neutro] Esta memória foi revogada antes; o mesmo pedido não a traz de volta. Diga de novo com outras palavras se quiser guardá-la.")
    return _direct(body, "[expressao: neutro] " + _REPLIES.get(result.get("motivo", ""), "Não consegui registrar na memória compartilhada."))
