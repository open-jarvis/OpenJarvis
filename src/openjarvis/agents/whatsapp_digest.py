"""Local WhatsApp section for the morning digest.

Marketing templates are dropped before the model runs. Classification stays
on the local engine, and every line that leaves this module is redacted.
A cloud default, a cloud leaf behind a telemetry or guardrails wrapper,
or an unreachable local engine skips the section.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from openjarvis.connectors._stubs import Document
from openjarvis.core.types import Message, Role

logger = logging.getLogger(__name__)

_LABELS = frozenset({"order", "appointment", "travel", "bill_due", "ignore"})
_RECENT_LABELS = frozenset({"order", "travel"})
_LOOKAHEAD_LABELS = frozenset({"appointment", "bill_due"})
_CLOUD_ENGINE_IDS = frozenset(
    {
        "cloud",
        "openai",
        "anthropic",
        "litellm",
        "claude",
        "gemini",
        "google",
        "openrouter",
        "deepseek",
        "codex",
        "minimax",
    }
)
# One completion returns a JSON object per message. A 14-day history can be
# hundreds of rows, and a truncated array fails the parse and drops the
# section. Keep the newest rows per business, then the newest overall, and
# give that shorter array enough tokens to finish.
_CLASSIFY_MAX_PER_BUSINESS = 8
_CLASSIFY_MAX_MESSAGES = 40
_CLASSIFY_MAX_TOKENS = 2048
# InstrumentedEngine stores the backend on ``_inner``; GuardrailsEngine uses
# ``_engine``. ``wrapped`` / ``engine`` cover the same nesting in fakes.
_WRAPPER_ATTRS = ("_inner", "_engine", "wrapped", "engine")
_LATER_SECTIONS = (
    "=== WORLD ===",
    "=== MUSIC ===",
    "=== OTHER ===",
    "=== ERRORS ===",
)

# 13–19 digits, spaces or dashes allowed between digits. Applied before the
# shorter OTP pattern so a card cannot be partially masked as a code.
_CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12}\d(?:[ -]?\d){0,6}(?!\d)")
_OTP_WORD = (
    r"(?:otp|one[-\s]?time(?:\s+password)?|passcode|"
    r"verification\s+code|security\s+code|pin)"
)
_OTP_RE = re.compile(
    rf"(?i)(?:\b{_OTP_WORD}\b\D{{0,24}})(\d{{4,8}})\b"
    rf"|\b(\d{{4,8}})\b(?=\D{{0,24}}\b{_OTP_WORD}\b)"
)
_STREET_RE = re.compile(
    r"\b\d{1,6}[A-Za-z]?(?:\s+[\w.'-]{1,30}){1,5}\s+"
    r"(?:Street|St|Road|Rd|Avenue|Ave|Lane|Ln|Drive|Dr|"
    r"Boulevard|Blvd|Way|Place|Pl|Nagar|Marg|Colony)\b",
    re.IGNORECASE,
)

_CLASSIFY_PROMPT = """You label WhatsApp business messages for a spoken morning digest.

Return a JSON array only. Each element has:
- id: the id you were given
- label: one of order, appointment, travel, bill_due, ignore
- topic: a short stable key so updates about the same order or booking collapse
- status: a short phrase with no card numbers, one-time codes, amounts, or addresses
- when: ISO-8601 datetime for an appointment or due time, or null

Use ignore for promotions, marketing, one-time codes, and confirmations of
payments already made. Use order for orders and deliveries, appointment for
appointments and reservations, travel for travel bookings, and bill_due for
bills, recharges, credit-card payments, and EMI payments that are due.
"""


@dataclass
class ClassifiedItem:
    """One labeled message. ``ignore`` items never become digest lines."""

    doc_id: str
    business: str
    label: str
    topic: str
    status: str
    timestamp: datetime
    when: datetime | None = None


@dataclass(frozen=True)
class WhatsAppSectionContext:
    """Inputs needed to build the WHATSAPP section from connector documents."""

    engine: Any
    model: str
    default_engine: str
    local_reachable: bool
    awaiting_review: int
    now: datetime
    newest_age_hours: float | None = None


def redact_sensitive(text: str) -> str:
    """Mask card numbers, OTP-like codes, and street addresses.

    Button labels are ordinary text: callers pass each label through here
    before it reaches the model or the spoken section.
    """
    if not text:
        return text
    # Codes go before streets. Otherwise "OTP 482913 at 221 Baker Street"
    # looks like one address and the code never gets its own mask.
    masked = _CARD_RE.sub("[card]", text)

    def _otp(match: re.Match[str]) -> str:
        digits = match.group(1) or match.group(2) or ""
        return match.group(0).replace(digits, "[otp]", 1)

    masked = _OTP_RE.sub(_otp, masked)
    return _STREET_RE.sub("[address]", masked)


def drop_marketing(docs: list[Document]) -> list[Document]:
    """Drop template messages Meta already marked MARKETING."""
    return [doc for doc in docs if doc.metadata.get("template_category") != "MARKETING"]


def is_cloud_default_engine(engine_id: str) -> bool:
    """True when the configured default engine is a known cloud id."""
    return str(engine_id or "").strip().lower() in _CLOUD_ENGINE_IDS


def _is_engine_like(obj: object) -> bool:
    scalars = (str, bytes, int, float, bool, list, dict, tuple)
    if obj is None or isinstance(obj, scalars):
        return False
    if callable(getattr(type(obj), "generate", None)):
        return True
    cls = type(obj)
    # Class fields count: a leaf can be cloud via ``is_cloud`` or ``engine_id``
    # without this probe ever calling ``generate``.
    if isinstance(getattr(cls, "engine_id", None), str):
        return True
    if isinstance(getattr(cls, "is_cloud", None), bool):
        return True
    data = getattr(obj, "__dict__", None)
    return isinstance(data, dict) and ("engine_id" in data or "is_cloud" in data)


def _wrapper_child(current: object) -> object | None:
    """Next engine inside a wrapper, ignoring attributes the object never set.

    ``getattr`` on a ``MagicMock`` invents children, which would look like an
    endless wrapper chain and hide a local engine.
    """
    defined = getattr(current, "__dict__", None)
    if not isinstance(defined, dict):
        return None
    for attr in _WRAPPER_ATTRS:
        if attr not in defined:
            continue
        child = defined[attr]
        if child is None or child is current or not _is_engine_like(child):
            continue
        return child
    return None


def _leaf_engine(engine: object) -> object:
    """Follow wrapper attributes until the engine that actually infers."""
    seen: set[int] = set()
    current = engine
    for _ in range(8):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        child = _wrapper_child(current)
        if child is None:
            break
        current = child
    return current


def _engine_is_cloud(engine: object) -> bool:
    """True when the leaf is marked cloud or its id is a known cloud id.

    Wrappers such as ``InstrumentedEngine`` report ``engine_id``
    ``instrumented`` and inherit ``is_cloud=False``, so the wrapper's own
    fields cannot be trusted.
    """
    if engine is None:
        return False
    leaf = _leaf_engine(engine)
    if getattr(leaf, "is_cloud", False):
        return True
    return is_cloud_default_engine(str(getattr(leaf, "engine_id", "") or ""))


def probe_local_engine(engine: object) -> bool:
    """True when the leaf engine is local and answers a health check."""
    if engine is None or _engine_is_cloud(engine):
        return False
    health = getattr(engine, "health", None)
    if not callable(health):
        health = getattr(_leaf_engine(engine), "health", None)
    if not callable(health):
        return False
    try:
        return bool(health())
    except Exception:
        logger.warning("Local engine health check failed", exc_info=True)
        return False


def classify_messages(
    docs: list[Document],
    engine: Any,
    model: str,
) -> list[ClassifiedItem]:
    """Label messages with one local JSON completion.

    Raises on any failure so the caller can skip the section. Sensitive
    digits are redacted before they are sent, including ``button_texts``.
    """
    if engine is None or not str(model or "").strip():
        raise RuntimeError("whatsapp classify needs a local engine")
    # See ``_CLASSIFY_MAX_MESSAGES``: a full 14-day export does not fit in one
    # completion, so only the newest capped rows are labeled.
    docs = _cap_for_classify(docs)
    payload = [
        {
            "id": str(index),
            "business": doc.author,
            "text": _text_for_model(doc),
            "timestamp": _utc(doc.timestamp).isoformat(),
        }
        for index, doc in enumerate(docs)
    ]
    messages = [
        Message(role=Role.SYSTEM, content=_CLASSIFY_PROMPT),
        Message(role=Role.USER, content=json.dumps(payload)),
    ]
    result = engine.generate(
        messages,
        model=model,
        temperature=0.0,
        max_tokens=_CLASSIFY_MAX_TOKENS,
    )
    if not isinstance(result, dict):
        raise RuntimeError("whatsapp classify returned no content")
    entries = _parse_json_array(str(result.get("content") or ""))
    items: list[ClassifiedItem] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        index = _doc_index(entry, docs)
        if index is None:
            continue
        doc = docs[index]
        label = str(entry.get("label", "ignore")).strip().lower().replace("-", "_")
        if label not in _LABELS:
            label = "ignore"
        topic = str(entry.get("topic") or label).strip() or label
        status = str(entry.get("status") or "").strip()
        items.append(
            ClassifiedItem(
                doc_id=doc.doc_id,
                business=doc.author or "Business",
                label=label,
                topic=topic,
                status=status,
                timestamp=doc.timestamp,
                when=_parse_when(entry.get("when")),
            )
        )
    return items


def build_whatsapp_section(
    docs: list[Document],
    context: WhatsAppSectionContext,
) -> str | None:
    """Build redacted ``business: status`` lines, or None to skip the section.

    Fails closed when the default engine is a known cloud id, the leaf
    engine is cloud (including behind a wrapper), the local engine was not
    reached, or the engine and model were not provided. Classification
    errors also skip the section, review count included.
    """
    engine = context.engine
    model = context.model
    if engine is None or not str(model or "").strip():
        return None
    if (
        is_cloud_default_engine(context.default_engine)
        or _engine_is_cloud(engine)
        or not context.local_reachable
    ):
        return None

    kept = drop_marketing(docs)
    if kept:
        try:
            classified = classify_messages(kept, engine, model)
        except Exception:
            logger.warning("WhatsApp classification failed; skipping section")
            return None
        lines = _select_lines(classified, context.now)
    else:
        lines = []

    if context.awaiting_review > 0:
        lines.append(f"{int(context.awaiting_review)} new businesses awaiting review")
    if lines and context.newest_age_hours is not None and context.newest_age_hours > 12:
        lines.append("WhatsApp data is more than 12 hours old.")
    if not lines:
        return None
    return "\n".join(lines)


def merge_whatsapp_into_digest(
    collected: str,
    *,
    engine: Any,
    model: str,
    enabled_sections: set[str],
) -> str:
    """Append a redacted WHATSAPP block, or return *collected* unchanged."""
    if "whatsapp" not in enabled_sections:
        return collected
    try:
        from openjarvis.core.config import load_config

        now = datetime.now(timezone.utc)
        default_engine = str(load_config().engine.default or "")
        local_reachable = probe_local_engine(engine)
        # Do not open the desktop database once the section is already skipped.
        if is_cloud_default_engine(default_engine) or not local_reachable:
            return collected
        docs, awaiting, age = load_whatsapp_documents(now=now)
        section = build_whatsapp_section(
            docs,
            WhatsAppSectionContext(
                engine=engine,
                model=model,
                default_engine=default_engine,
                local_reachable=local_reachable,
                awaiting_review=awaiting,
                now=now,
                newest_age_hours=age,
            ),
        )
    except Exception:
        logger.warning("WhatsApp section skipped", exc_info=True)
        return collected
    if not section:
        return collected
    return splice_whatsapp_section(collected, section)


def splice_whatsapp_section(collected: str, section: str) -> str:
    """Insert a WHATSAPP block after CALENDAR and before later sections."""
    body = section.strip()
    if not body:
        return collected
    block = ["=== WHATSAPP ===", *body.splitlines(), ""]
    lines = collected.splitlines()
    insert_at = len(lines)
    for index, line in enumerate(lines):
        if line.strip() in _LATER_SECTIONS:
            insert_at = index
            break
    head = lines[:insert_at]
    tail = lines[insert_at:]
    if head and head[-1].strip():
        head.append("")
    merged = head + block
    if tail and merged[-1].strip():
        merged.append("")
    merged.extend(tail)
    text = "\n".join(merged).strip("\n")
    return f"{text}\n" if text else ""


def load_whatsapp_documents(
    *,
    now: datetime,
    connector: Any = None,
) -> tuple[list[Document], int, float | None]:
    """Read 14 days of business messages plus the unnamed review count.

    The count is profile-tier chats that are not approved. Certified and
    utility-preapproved chats are not awaiting review. A read failure
    returns nothing so the section can be skipped.
    """
    from openjarvis.connectors.whatsapp_businesses import (
        is_approved,
        load_business_decisions,
    )
    from openjarvis.connectors.whatsapp_desktop import WhatsAppDesktopConnector

    if connector is None:
        connector = WhatsAppDesktopConnector()
    try:
        if not connector.is_connected():
            return [], 0, None
        docs = list(connector.sync(since=now - timedelta(days=14)))
        decisions = load_business_decisions()
        awaiting = sum(
            1
            for candidate in connector.list_review_candidates()
            if getattr(candidate, "tier", "") == "profile"
            and not is_approved(getattr(candidate, "jid", ""), decisions)
        )
        age = connector.newest_message_age_hours()
    except (OSError, sqlite3.Error):
        logger.warning("WhatsApp desktop read failed; skipping section")
        return [], 0, None
    return docs, awaiting, age


def _cap_for_classify(docs: list[Document]) -> list[Document]:
    """Newest messages that still fit in one classify completion."""
    grouped: dict[str, list[Document]] = {}
    for doc in docs:
        key = (doc.author or "").casefold().strip()
        grouped.setdefault(key, []).append(doc)
    per_business: list[Document] = []
    for group in grouped.values():
        group.sort(key=lambda doc: _utc(doc.timestamp), reverse=True)
        per_business.extend(group[:_CLASSIFY_MAX_PER_BUSINESS])
    per_business.sort(key=lambda doc: _utc(doc.timestamp), reverse=True)
    return per_business[:_CLASSIFY_MAX_MESSAGES]


def _text_for_model(doc: Document) -> str:
    parts = [doc.content or ""]
    buttons = doc.metadata.get("button_texts") or []
    if isinstance(buttons, list):
        parts.extend(str(button) for button in buttons)
    return redact_sensitive("\n".join(parts))


def _select_lines(items: list[ClassifiedItem], now: datetime) -> list[str]:
    latest: dict[tuple[str, str], ClassifiedItem] = {}
    for item in items:
        if not _qualifies(item, now):
            continue
        key = (item.business.casefold().strip(), (item.topic or item.label).casefold())
        current = latest.get(key)
        if current is None or _utc(item.timestamp) >= _utc(current.timestamp):
            latest[key] = item
    ordered = sorted(latest.values(), key=lambda item: _sort_key(item, now))
    return [_format_line(item) for item in ordered[:8]]


def _qualifies(item: ClassifiedItem, now: datetime) -> bool:
    if item.label in _RECENT_LABELS:
        return _utc(item.timestamp) >= _utc(now) - timedelta(hours=24)
    if item.label not in _LOOKAHEAD_LABELS:
        return False
    if item.when is None:
        return _utc(item.timestamp) >= _utc(now) - timedelta(hours=24)
    when = _utc(item.when)
    current = _utc(now)
    return _utc(item.timestamp) >= current - timedelta(
        days=14
    ) and current <= when <= current + timedelta(hours=48)


def _sort_key(item: ClassifiedItem, now: datetime) -> tuple[int, float]:
    del now
    if item.when is not None:
        return (0, _utc(item.when).timestamp())
    return (1, -_utc(item.timestamp).timestamp())


def _format_line(item: ClassifiedItem) -> str:
    business = redact_sensitive(item.business).strip() or "Business"
    status = redact_sensitive(item.status).strip() or "update"
    return redact_sensitive(f"{business}: {status}")


def _parse_json_array(content: str) -> list[Any]:
    text = re.sub(
        r"<think>.*?</think>\s*",
        "",
        content,
        flags=re.DOTALL | re.IGNORECASE,
    )
    text = re.sub(r"^.*?</think>\s*", "", text, flags=re.DOTALL | re.IGNORECASE)
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end <= start:
        raise RuntimeError("whatsapp classify response was not a JSON array")
    try:
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise RuntimeError("whatsapp classify response was not JSON") from exc
    if not isinstance(payload, list):
        raise RuntimeError("whatsapp classify response was not a JSON array")
    return payload


def _doc_index(entry: dict[str, Any], docs: list[Document]) -> int | None:
    raw = entry.get("id")
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int) and 0 <= raw < len(docs):
        return raw
    if isinstance(raw, str):
        if raw.isdigit():
            index = int(raw)
            if 0 <= index < len(docs):
                return index
        for index, doc in enumerate(docs):
            if doc.doc_id == raw:
                return index
    return None


def _parse_when(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
