"""WhatsApp digest redaction, classification, and section placement."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from openjarvis.agents.whatsapp_digest import (
    ClassifiedItem,
    WhatsAppSectionContext,
    build_whatsapp_section,
    classify_messages,
    drop_marketing,
    redact_sensitive,
)
from openjarvis.connectors._stubs import Document
from openjarvis.core.config import DigestConfig
from openjarvis.core.registry import ConnectorRegistry

NOW = datetime(2026, 11, 22, 8, 0, tzinfo=timezone.utc)
CARD = "4111111111111111"
OTP = "482913"
STREET = "221 Baker Street"


def _doc(
    author: str = "Acme",
    content: str = "package shipped",
    *,
    hours_ago: float = 1,
    category: str = "",
    buttons: list[str] | None = None,
    doc_id: str = "",
) -> Document:
    metadata: dict = {
        "business_tier": "certified",
        "message_type": 0,
        "template_category": category,
        "chat_jid": f"{author}@s.whatsapp.net",
    }
    if buttons is not None:
        metadata["button_texts"] = buttons
    return Document(
        doc_id=doc_id or f"whatsapp_desktop:{author}:{hours_ago}",
        source="whatsapp_desktop",
        doc_type="message",
        content=content,
        author=author,
        timestamp=NOW - timedelta(hours=hours_ago),
        metadata=metadata,
    )


def _section(docs, monkeypatch, items, **overrides):
    def _classify(seen, engine, model):
        del engine, model
        return items(seen)

    monkeypatch.setattr(
        "openjarvis.agents.whatsapp_digest.classify_messages", _classify
    )
    kwargs = {
        "engine": object(),
        "model": "local",
        "default_engine": "ollama",
        "local_reachable": True,
        "awaiting_review": 0,
        "now": NOW,
    }
    kwargs.update(overrides)
    return build_whatsapp_section(docs, WhatsAppSectionContext(**kwargs))


def test_redact_masks_card_otp_and_street():
    text = redact_sensitive(
        f"Card {CARD} and {CARD[:4]} {CARD[4:8]} {CARD[8:12]} {CARD[12:]}. "
        f"Your OTP is {OTP}. Deliver to {STREET} today. Order 4829 arrived."
    )

    assert CARD not in text
    assert "4111 1111 1111 1111" not in text
    assert OTP not in text
    assert STREET not in text
    assert "[card]" in text
    assert "[otp]" in text
    assert "[address]" in text
    assert "4829" in text


def test_redact_button_text_with_otp():
    assert OTP not in redact_sensitive(f"OTP {OTP}")
    assert "[otp]" in redact_sensitive(f"OTP {OTP}")


def test_drop_marketing_keeps_utility_and_plain_text():
    marketing = _doc(content="50% off", category="MARKETING")
    utility = _doc(content="shipped", category="UTILITY", doc_id="u")
    plain = _doc(content="hello", category="", doc_id="p")

    kept = drop_marketing([marketing, utility, plain])

    assert kept == [utility, plain]


def test_cloud_default_skips_without_calling_classifier(monkeypatch):
    def _boom(*_args, **_kwargs):
        raise AssertionError("classifier must not run")

    monkeypatch.setattr("openjarvis.agents.whatsapp_digest.classify_messages", _boom)
    for engine_id in ("cloud", "openai", "anthropic", "litellm", "OpenAI"):
        assert (
            build_whatsapp_section(
                [_doc()],
                WhatsAppSectionContext(
                    engine=object(),
                    model="local",
                    default_engine=engine_id,
                    local_reachable=True,
                    awaiting_review=3,
                    now=NOW,
                ),
            )
            is None
        )


def test_unreachable_or_missing_engine_skips(monkeypatch):
    def _boom(*_args, **_kwargs):
        raise AssertionError("classifier must not run")

    monkeypatch.setattr("openjarvis.agents.whatsapp_digest.classify_messages", _boom)
    common = {
        "model": "local",
        "default_engine": "ollama",
        "awaiting_review": 2,
        "now": NOW,
    }
    assert (
        build_whatsapp_section(
            [_doc()],
            WhatsAppSectionContext(
                engine=object(),
                local_reachable=False,
                **common,
            ),
        )
        is None
    )
    assert (
        build_whatsapp_section(
            [_doc()],
            WhatsAppSectionContext(
                engine=None,
                local_reachable=True,
                **common,
            ),
        )
        is None
    )
    assert (
        build_whatsapp_section(
            [_doc()],
            WhatsAppSectionContext(
                engine=object(),
                local_reachable=True,
                model="",
                default_engine="ollama",
                awaiting_review=2,
                now=NOW,
            ),
        )
        is None
    )


def test_classify_failure_skips_section():
    class _Offline:
        def generate(self, *_args, **_kwargs):
            raise RuntimeError("ollama down")

    assert (
        build_whatsapp_section(
            [_doc(content="package out for delivery")],
            WhatsAppSectionContext(
                engine=_Offline(),
                model="local",
                default_engine="ollama",
                local_reachable=True,
                awaiting_review=4,
                now=NOW,
            ),
        )
        is None
    )


def test_classify_one_json_call_redacts_and_unknown_is_ignore():
    class _Engine:
        calls = 0

        def generate(self, messages, *, model, **_kwargs):
            self.calls += 1
            self.model = model
            self.blob = "\n".join(message.content or "" for message in messages)
            return {
                "content": json.dumps(
                    [
                        {
                            "id": "0",
                            "label": "order",
                            "topic": "parcel",
                            "status": "shipped",
                            "when": None,
                        },
                        {
                            "id": "1",
                            "label": "nope",
                            "topic": "ad",
                            "status": "buy now",
                            "when": None,
                        },
                    ]
                )
            }

    engine = _Engine()
    docs = [
        _doc(content=f"paid with {CARD}", buttons=[f"OTP {OTP}"], doc_id="a"),
        _doc(author="Other", content="flash sale", doc_id="b"),
    ]
    items = classify_messages(docs, engine, "local-model")

    assert engine.calls == 1
    assert engine.model == "local-model"
    assert CARD not in engine.blob
    assert OTP not in engine.blob
    assert [(item.label, item.business, item.topic) for item in items] == [
        ("order", "Acme", "parcel"),
        ("ignore", "Other", "ad"),
    ]
    assert items[0].status == "shipped"
    assert items[0].doc_id == "a"


def test_section_collapses_latest_and_looks_ahead(monkeypatch):
    docs = [
        _doc(author="Acme", content="shipped", hours_ago=2, doc_id="old"),
        _doc(author="Acme", content="out for delivery", hours_ago=1, doc_id="new"),
        _doc(author="Acme", content="second parcel", hours_ago=0.5, doc_id="other"),
        _doc(author="OldOrder", content="too old", hours_ago=30, doc_id="stale-order"),
        _doc(author="Clinic", content="see you", hours_ago=24 * 10, doc_id="visit"),
        _doc(author="Far", content="next week", hours_ago=48, doc_id="far"),
        _doc(author="Bank", content="emi", hours_ago=24 * 5, doc_id="emi"),
        _doc(author="Sale", content="50% off", hours_ago=1, category="MARKETING"),
        _doc(author="Promo", content="buy", hours_ago=1, doc_id="promo"),
    ]

    def _items(seen):
        assert all(doc.metadata.get("template_category") != "MARKETING" for doc in seen)
        assert "Sale" not in {doc.author for doc in seen}
        spec = {
            "old": ("order", "parcel", "shipped", None),
            "new": ("order", "parcel", "out for delivery", None),
            "other": ("order", "second", "packed", None),
            "stale-order": ("order", "parcel", "too old", None),
            "visit": (
                "appointment",
                "checkup",
                "clinic visit",
                NOW + timedelta(hours=6),
            ),
            "far": ("appointment", "later", "too far", NOW + timedelta(hours=72)),
            "emi": ("bill_due", "emi", "EMI due", NOW + timedelta(hours=20)),
            "promo": ("ignore", "ad", "buy now", None),
        }
        items = []
        for doc in seen:
            label, topic, status, when = spec[doc.doc_id]
            items.append(
                ClassifiedItem(
                    doc_id=doc.doc_id,
                    business=doc.author,
                    label=label,
                    topic=topic,
                    status=status,
                    timestamp=doc.timestamp,
                    when=when,
                )
            )
        return items

    text = _section(docs, monkeypatch, _items)
    assert text is not None
    lines = text.splitlines()
    assert lines == [
        "Clinic: clinic visit",
        "Bank: EMI due",
        "Acme: packed",
        "Acme: out for delivery",
    ]
    assert "shipped" not in text
    assert "too old" not in text
    assert "too far" not in text
    assert "50% off" not in text
    assert "buy now" not in text


def test_section_caps_eight_soonest_first(monkeypatch):
    docs = []
    for hour in range(1, 11):
        docs.append(
            _doc(author=f"B{hour}", content="due", hours_ago=48, doc_id=f"d{hour}")
        )

    def _items(seen):
        items = []
        for doc in seen:
            hour = int(doc.doc_id[1:])
            items.append(
                ClassifiedItem(
                    doc_id=doc.doc_id,
                    business=doc.author,
                    label="bill_due",
                    topic=f"bill-{hour}",
                    status=f"due in {hour}h",
                    timestamp=doc.timestamp,
                    when=NOW + timedelta(hours=hour),
                )
            )
        return items

    text = _section(docs, monkeypatch, _items)
    lines = text.splitlines()
    assert lines == [f"B{hour}: due in {hour}h" for hour in range(1, 9)]


def test_review_line_has_count_and_no_names(monkeypatch):
    hidden = "Hidden Grocery"

    def _items(seen):
        doc = seen[0]
        return [
            ClassifiedItem(
                doc_id=doc.doc_id,
                business=doc.author,
                label="order",
                topic="parcel",
                status="shipped",
                timestamp=doc.timestamp,
                when=None,
            )
        ]

    text = _section([_doc()], monkeypatch, _items, awaiting_review=2)
    assert text is not None
    assert "Hidden Grocery" not in text
    assert hidden not in text
    assert text.splitlines()[-1] == "2 new businesses awaiting review"


def test_status_line_is_redacted(monkeypatch):
    def _items(seen):
        doc = seen[0]
        return [
            ClassifiedItem(
                doc_id=doc.doc_id,
                business=doc.author,
                label="order",
                topic="parcel",
                status=f"OTP {OTP} at {STREET} card {CARD}",
                timestamp=doc.timestamp,
                when=None,
            )
        ]

    text = _section([_doc(content=f"use {CARD}")], monkeypatch, _items)
    assert text is not None
    assert OTP not in text
    assert CARD not in text
    assert STREET not in text
    assert "[otp]" in text
    assert "[card]" in text
    assert "[address]" in text


def test_stale_age_is_mentioned(monkeypatch):
    def _items(seen):
        doc = seen[0]
        return [
            ClassifiedItem(
                doc_id=doc.doc_id,
                business=doc.author,
                label="travel",
                topic="flight",
                status="boarding pass ready",
                timestamp=doc.timestamp,
                when=None,
            )
        ]

    text = _section(
        [_doc(content="PNR secret-pnr")],
        monkeypatch,
        _items,
        newest_age_hours=13,
    )
    assert text is not None
    assert "12 hours" in text
    assert "secret-pnr" not in text


def test_empty_after_filters_is_none(monkeypatch):
    def _items(seen):
        return [
            ClassifiedItem(
                doc_id=doc.doc_id,
                business=doc.author,
                label="ignore",
                topic="ad",
                status="sale",
                timestamp=doc.timestamp,
                when=None,
            )
            for doc in seen
        ]

    assert _section([_doc(category="MARKETING")], monkeypatch, _items) is None
    assert _section([_doc()], monkeypatch, _items, awaiting_review=0) is None


def test_review_only_when_nothing_actionable(monkeypatch):
    def _items(_seen):
        return []

    text = _section([], monkeypatch, _items, awaiting_review=3)
    assert text == "3 new businesses awaiting review"


def test_section_order_helpers_place_whatsapp_after_calendar():
    from openjarvis.agents.morning_digest import _SECTION_PROMPTS, MorningDigestAgent
    from openjarvis.tools.digest_collect import _SECTION_ORDER

    names = [name for name, _ids in _SECTION_ORDER]
    assert "WHATSAPP" not in names

    cfg = DigestConfig()
    assert cfg.sections[cfg.sections.index("calendar") + 1] == "whatsapp"
    assert cfg.whatsapp.sources == ["whatsapp_desktop"]

    assert "whatsapp" in _SECTION_PROMPTS
    agent = MorningDigestAgent(
        MagicMock(),
        "m",
        tools=[],
        sections=["calendar", "whatsapp"],
    )
    assert set(agent._resolve_sources()) == {"whatsapp_desktop", "gcalendar"}
    assert "whatsapp" in agent._build_system_prompt().casefold()


def test_collect_without_engine_emits_no_whatsapp_text():
    from openjarvis.tools.digest_collect import DigestCollectTool

    secret = _doc(content=f"body {OTP} {CARD} {STREET}")

    tool = DigestCollectTool()
    calendar = Document(
        doc_id="evt-1",
        source="gcalendar",
        doc_type="event",
        content="When: 2026-11-22T09:00:00 – 2026-11-22T09:30:00",
        title="Standup",
        timestamp=NOW,
    )

    def _get(source: str):
        docs = [calendar] if source == "gcalendar" else [secret]
        connector = MagicMock()
        connector.return_value.is_connected.return_value = True
        connector.return_value.sync.return_value = docs
        return connector

    with (
        patch.object(ConnectorRegistry, "contains", return_value=True),
        patch.object(ConnectorRegistry, "get", side_effect=_get),
    ):
        result = tool.execute(sources=["gcalendar", "whatsapp_desktop"], hours_back=24)

    assert "=== CALENDAR ===" in result.content
    assert "=== WHATSAPP ===" not in result.content
    assert OTP not in result.content
    assert CARD not in result.content
    assert STREET not in result.content
    assert "body" not in result.content


def test_collect_with_local_engine_does_not_rebuild_whatsapp_section(monkeypatch):
    from openjarvis.tools.digest_collect import DigestCollectTool

    secret = _doc(content=f"secret-body {OTP}")
    calendar = Document(
        doc_id="evt-1",
        source="gcalendar",
        doc_type="event",
        content="standup",
        title="Standup",
        timestamp=NOW,
    )

    def _items(seen):
        doc = seen[0]
        return [
            ClassifiedItem(
                doc_id=doc.doc_id,
                business="Acme",
                label="order",
                topic="parcel",
                status="shipped",
                timestamp=doc.timestamp,
                when=None,
            )
        ]

    monkeypatch.setattr(
        "openjarvis.agents.whatsapp_digest.classify_messages",
        lambda docs, engine, model: _items(docs),
    )
    tool = DigestCollectTool()

    def _get(source: str):
        docs = [calendar] if source == "gcalendar" else [secret]
        connector = MagicMock()
        connector.return_value.is_connected.return_value = True
        connector.return_value.sync.return_value = docs
        return connector

    with (
        patch.object(ConnectorRegistry, "contains", return_value=True),
        patch.object(ConnectorRegistry, "get", side_effect=_get),
    ):
        result = tool.execute(
            sources=["whatsapp_desktop", "gcalendar"],
            hours_back=24,
            engine=object(),
            model="local",
            default_engine="ollama",
            local_reachable=True,
            awaiting_review=1,
            now=NOW,
        )

    text = result.content
    assert "=== CALENDAR ===" in text
    assert "=== WHATSAPP ===" not in text
    assert "Acme: shipped" not in text
    assert "1 new businesses awaiting review" not in text
    assert "secret-body" not in text
    assert OTP not in text


def test_collect_cloud_engine_kwarg_emits_nothing():
    from openjarvis.tools.digest_collect import DigestCollectTool

    class _Offline:
        def generate(self, *_args, **_kwargs):
            raise AssertionError("cloud path must not classify")

    secret = _doc(content="secret-body")
    tool = DigestCollectTool()
    connector = MagicMock()
    connector.return_value.is_connected.return_value = True
    connector.return_value.sync.return_value = [secret]
    with (
        patch.object(ConnectorRegistry, "contains", return_value=True),
        patch.object(ConnectorRegistry, "get", return_value=connector),
    ):
        result = tool.execute(
            sources=["whatsapp_desktop"],
            engine=_Offline(),
            model="gpt-4",
            default_engine="cloud",
            local_reachable=True,
            now=NOW,
        )

    assert "=== WHATSAPP ===" not in result.content
    assert "secret-body" not in result.content


@pytest.fixture
def _agent_parts(tmp_path):
    from openjarvis.core.types import ToolResult

    collect = ToolResult(
        tool_name="digest_collect",
        content=(
            "=== CALENDAR ===\n"
            "[gcalendar] 9:00 AM — Standup\n"
            "\n"
            "=== WORLD ===\n"
            "[news] headline\n"
        ),
        success=True,
    )
    tts = ToolResult(
        tool_name="text_to_speech",
        content=str(tmp_path / "digest.mp3"),
        success=True,
        metadata={"audio_path": str(tmp_path / "digest.mp3")},
    )
    return collect, tts


def test_morning_digest_splices_redacted_section(monkeypatch, tmp_path, _agent_parts):
    from openjarvis.agents.morning_digest import MorningDigestAgent

    collect, tts = _agent_parts
    # The agent classifies against wall-clock now, so the message has to be recent.
    doc = _doc(content=f"OTP {OTP} at {STREET}")
    doc.timestamp = datetime.now(timezone.utc) - timedelta(hours=1)

    def _items(seen):
        return [
            ClassifiedItem(
                doc_id=seen[0].doc_id,
                business=seen[0].author,
                label="order",
                topic="parcel",
                status="out for delivery",
                timestamp=seen[0].timestamp,
                when=None,
            )
        ]

    monkeypatch.setattr(
        "openjarvis.agents.whatsapp_digest.classify_messages",
        lambda docs, engine, model: _items(docs),
    )
    monkeypatch.setattr(
        "openjarvis.agents.whatsapp_digest.load_whatsapp_documents",
        lambda **_kwargs: ([doc], 2, 13.0),
    )
    cfg = MagicMock()
    cfg.engine.default = "ollama"
    monkeypatch.setattr("openjarvis.core.config.load_config", lambda *a, **k: cfg)

    engine = MagicMock()
    engine.is_cloud = False
    engine.engine_id = "ollama"
    engine.health.return_value = True
    engine.generate.return_value = {
        "content": "Good morning. Acme is out for delivery.",
        "usage": {},
    }
    agent = MorningDigestAgent(
        engine,
        "local",
        tools=[],
        sections=["calendar", "whatsapp", "world"],
        section_sources={
            "calendar": ["gcalendar"],
            "whatsapp": ["whatsapp_desktop"],
            "world": ["news_rss"],
        },
        digest_store_path=str(tmp_path / "digest.db"),
    )
    with patch.object(
        agent._executor, "execute", side_effect=[collect, tts]
    ) as execute:
        result = agent.run("Generate morning digest")
        sources = json.loads(execute.call_args_list[0].args[0].arguments)["sources"]

    user = engine.generate.call_args.args[0][-1].content
    assert user.index("=== CALENDAR ===") < user.index("=== WHATSAPP ===")
    assert user.index("=== WHATSAPP ===") < user.index("=== WORLD ===")
    assert "Acme: out for delivery" in user
    assert "2 new businesses awaiting review" in user
    assert "12 hours" in user
    assert OTP not in user
    assert STREET not in user
    assert "whatsapp_desktop" not in sources
    assert "Good morning" in result.content


def _cloud_leaf():
    """Cloud backend whose id is not in the known-cloud set.

    ``is_cloud=True`` is the signal wrappers must not hide. A listed id such
    as ``cloud`` would be visible through GuardrailsEngine.engine_id alone.
    """

    class _Leaf:
        engine_id = "custom-backend"
        is_cloud = True
        prompts: list[str]

        def __init__(self) -> None:
            self.prompts = []

        def health(self) -> bool:
            return True

        def generate(self, messages, **_kwargs):
            blob = "\n".join(
                getattr(message, "content", "") or "" for message in messages
            )
            self.prompts.append(blob)
            return {"content": "Good morning.", "usage": {}}

        def list_models(self) -> list[str]:
            return []

    return _Leaf()


def _wrap_cloud(leaf):
    """InstrumentedEngine around GuardrailsEngine, matching the runtime stack."""
    from openjarvis.core.events import EventBus
    from openjarvis.security.guardrails import GuardrailsEngine
    from openjarvis.telemetry.instrumented_engine import InstrumentedEngine

    guarded = GuardrailsEngine(leaf, scanners=[])
    return InstrumentedEngine(guarded, EventBus())


def test_wrapped_cloud_engine_skips_whatsapp(monkeypatch, tmp_path, _agent_parts):
    from openjarvis.agents.morning_digest import MorningDigestAgent
    from openjarvis.agents.whatsapp_digest import probe_local_engine
    from openjarvis.core.events import EventBus
    from openjarvis.telemetry.instrumented_engine import InstrumentedEngine

    marker = "parcel-marker-not-for-cloud"
    classify_calls: list[object] = []

    def _classify(*args, **kwargs):
        classify_calls.append((args, kwargs))
        return []

    monkeypatch.setattr(
        "openjarvis.agents.whatsapp_digest.classify_messages",
        _classify,
    )
    leaf = _cloud_leaf()
    wrapped = _wrap_cloud(leaf)
    assert wrapped.engine_id == "instrumented"
    assert wrapped.is_cloud is False
    assert probe_local_engine(wrapped) is False
    assert (
        build_whatsapp_section(
            [_doc(content=marker)],
            WhatsAppSectionContext(
                engine=wrapped,
                model="gpt-4",
                default_engine="ollama",
                local_reachable=True,
                awaiting_review=3,
                now=NOW,
            ),
        )
        is None
    )
    assert classify_calls == []

    class _NamedCloud:
        engine_id = "openai"
        is_cloud = False

        def health(self) -> bool:
            return True

    assert probe_local_engine(InstrumentedEngine(_NamedCloud(), EventBus())) is False

    class _Local:
        engine_id = "ollama"
        is_cloud = False

        def health(self) -> bool:
            return True

    assert probe_local_engine(InstrumentedEngine(_Local(), EventBus())) is True

    doc = _doc(content=marker)
    doc.timestamp = datetime.now(timezone.utc) - timedelta(hours=1)
    monkeypatch.setattr(
        "openjarvis.agents.whatsapp_digest.load_whatsapp_documents",
        lambda **_kwargs: ([doc], 3, 1.0),
    )
    cfg = MagicMock()
    cfg.engine.default = "ollama"
    monkeypatch.setattr("openjarvis.core.config.load_config", lambda *a, **k: cfg)

    collect, tts = _agent_parts
    agent = MorningDigestAgent(
        wrapped,
        "gpt-4",
        tools=[],
        sections=["calendar", "whatsapp", "world"],
        digest_store_path=str(tmp_path / "digest.db"),
        temperature=0.0,
        max_tokens=256,
    )
    with patch.object(agent._executor, "execute", side_effect=[collect, tts]):
        agent.run("Generate morning digest")

    assert classify_calls == []
    assert leaf.prompts
    assert all(marker not in prompt for prompt in leaf.prompts)
    assert all("=== WHATSAPP ===" not in prompt for prompt in leaf.prompts)


def test_classify_cap_still_returns_section():
    class _Engine:
        def generate(self, messages, *, model, max_tokens=1024, **_kwargs):
            del model
            self.max_tokens = max_tokens
            payload = json.loads(messages[-1].content)
            self.count = len(payload)
            self.blob = messages[-1].content
            rows = []
            for item in payload:
                label = "order" if "newest-parcel" in item["text"] else "ignore"
                rows.append(
                    {
                        "id": item["id"],
                        "label": label,
                        "topic": "parcel",
                        "status": "shipped",
                        "when": None,
                    }
                )
            return {"content": json.dumps(rows)}

    engine = _Engine()
    one_business = []
    for index in range(20):
        if index == 0:
            content = "newest-parcel"
        elif index == 19:
            content = "dropped-by-cap"
        else:
            content = f"note-{index}"
        one_business.append(
            _doc(
                author="Acme",
                content=content,
                hours_ago=float(index),
                doc_id=f"one-{index}",
            )
        )
    text = build_whatsapp_section(
        one_business,
        WhatsAppSectionContext(
            engine=engine,
            model="local",
            default_engine="ollama",
            local_reachable=True,
            awaiting_review=0,
            now=NOW,
        ),
    )
    assert engine.count == 8
    assert engine.max_tokens >= 2048
    assert "newest-parcel" in engine.blob
    assert "dropped-by-cap" not in engine.blob
    assert text == "Acme: shipped"

    many = []
    for biz in range(6):
        for index in range(10):
            age = biz * 10 + index
            many.append(
                _doc(
                    author=f"B{biz}",
                    content="newest-parcel" if age == 0 else f"note-{age}",
                    hours_ago=float(age),
                    doc_id=f"m-{age}",
                )
            )
    many_engine = _Engine()
    many_text = build_whatsapp_section(
        many,
        WhatsAppSectionContext(
            engine=many_engine,
            model="local",
            default_engine="ollama",
            local_reachable=True,
            awaiting_review=0,
            now=NOW,
        ),
    )
    assert many_engine.count == 40
    assert "note-59" not in many_engine.blob
    assert many_text == "B0: shipped"
