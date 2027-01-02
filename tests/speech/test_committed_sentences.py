"""Contract tests for DeepSeek committed-sentence streaming (#666)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from openjarvis.engine.cloud import CloudEngine
from openjarvis.speech.authorized_voice import (
    FAILURE_PROMPT,
    AuthorizedVoiceStreamer,
    ReadyToAnswer,
    VoiceTurnEventKind,
    VoiceTurnState,
)
from openjarvis.speech.committed_sentences import (
    CLOUD_LABEL,
    LOCAL_FALLBACK_LABEL,
    RoutedSentenceGenerator,
)

CLOUD_MODEL = "deepseek-v4-flash"
LOCAL_MODEL = "qwen3:8b"


class _Engine:
    def __init__(self, tokens, *, engine_id="ollama", is_cloud=False):
        self.tokens = tokens
        self.engine_id = engine_id
        self.is_cloud = is_cloud
        self.calls = []
        self.closed = False

    async def stream(self, messages, *, model, **kwargs):
        self.calls.append((messages, model, kwargs))
        try:
            for token in self.tokens:
                if isinstance(token, asyncio.Event):
                    await token.wait()
                    continue
                if isinstance(token, BaseException):
                    raise token
                yield token
        finally:
            self.closed = True


def _cloud(tokens):
    return _Engine(tokens, engine_id="cloud", is_cloud=True)


def _ready():
    return ReadyToAnswer(
        "turn-1",
        {
            "messages": [
                {"role": "system", "content": "Answer briefly."},
                {"role": "user", "content": "What is the plan?"},
            ]
        },
    )


def _streamer(cloud, local):
    return AuthorizedVoiceStreamer(
        RoutedSentenceGenerator(
            cloud=cloud,
            cloud_model=CLOUD_MODEL,
            local=local,
            local_model=LOCAL_MODEL,
        )
    )


async def _collect(events):
    return [event async for event in events]


@pytest.mark.asyncio
async def test_tokens_become_ordered_sentences_from_deepseek():
    cloud = _cloud(["Version 3", ".5 is out. Is ", "it stable? Yes!", " Ship it"])
    local = _Engine(["unused."])

    events = await _collect(_streamer(cloud, local).stream(_ready()))

    assert [event.message for event in events] == [
        "Version 3.5 is out.",
        "Is it stable?",
        "Yes!",
        "Ship it",
    ]
    assert local.calls == []
    messages, model, kwargs = cloud.calls[0]
    assert model == CLOUD_MODEL
    assert [(m.role.value, m.content) for m in messages] == [
        ("system", "Answer briefly."),
        ("user", "What is the plan?"),
    ]
    assert "tools" not in kwargs


@pytest.mark.asyncio
async def test_line_breaks_commit_unpunctuated_lines():
    cloud = _cloud(["First item\nSecond item\n\nDone."])

    events = await _collect(_streamer(cloud, _Engine([])).stream(_ready()))

    assert [event.message for event in events] == [
        "First item",
        "Second item",
        "Done.",
    ]


@pytest.mark.asyncio
async def test_cloud_events_carry_actual_provider_and_model():
    events = await _collect(_streamer(_cloud(["Hi."]), _Engine([])).stream(_ready()))

    route = events[0].route
    assert (route.label, route.provider, route.model) == (
        CLOUD_LABEL,
        "deepseek",
        CLOUD_MODEL,
    )


@pytest.mark.asyncio
async def test_first_sentence_arrives_before_generation_finishes():
    release = asyncio.Event()
    cloud = _cloud(["First. ", "Second", release, "."])
    events = _streamer(cloud, _Engine([])).stream(_ready())

    first = await asyncio.wait_for(anext(events), timeout=1)

    assert first.message == "First."
    assert not release.is_set()
    release.set()
    assert [event.message for event in await _collect(events)] == ["Second."]


@pytest.mark.parametrize(
    "tokens",
    [
        [ConnectionError("secret-detail")],
        ["An unfinished cloud dra", ConnectionError("secret-detail")],
        [],
        ["  \n "],
    ],
    ids=["refused", "dies-mid-first-sentence", "empty", "whitespace-only"],
)
@pytest.mark.asyncio
async def test_local_takes_over_only_before_first_committed_sentence(tokens, caplog):
    cloud = _cloud(tokens)
    local = _Engine(["Local answer."])

    events = await _collect(_streamer(cloud, local).stream(_ready()))

    assert [event.message for event in events] == ["Local answer."]
    route = events[0].route
    assert (route.label, route.provider, route.model) == (
        LOCAL_FALLBACK_LABEL,
        "ollama",
        LOCAL_MODEL,
    )
    assert cloud.closed
    assert local.calls[0][1] == LOCAL_MODEL
    assert "secret-detail" not in caplog.text


@pytest.mark.asyncio
async def test_no_provider_restart_after_first_committed_sentence():
    cloud = _cloud(["Committed. ", "Half", ConnectionError("secret-detail")])
    local = _Engine(["must not run."])
    streamer = _streamer(cloud, local)

    events = await _collect(streamer.stream(_ready()))

    assert [(event.kind, event.message) for event in events] == [
        (VoiceTurnEventKind.COMMITTED_SENTENCE, "Committed."),
        (VoiceTurnEventKind.FAILURE, FAILURE_PROMPT),
    ]
    assert local.calls == []
    assert streamer.state is VoiceTurnState.FAILED


@pytest.mark.parametrize("tokens", [[], [ConnectionError("down")]])
@pytest.mark.asyncio
async def test_both_providers_failing_fails_the_turn(tokens):
    streamer = _streamer(_cloud(tokens), _Engine(tokens))

    events = await _collect(streamer.stream(_ready()))

    assert [event.kind for event in events] == [VoiceTurnEventKind.FAILURE]
    assert streamer.state is VoiceTurnState.FAILED


@pytest.mark.asyncio
async def test_cancellation_is_not_treated_as_a_cloud_failure():
    local = _Engine(["must not run."])
    streamer = _streamer(_cloud([asyncio.CancelledError()]), local)

    with pytest.raises(asyncio.CancelledError):
        await _collect(streamer.stream(_ready()))

    assert local.calls == []
    assert streamer.state is VoiceTurnState.CANCELLED


@pytest.mark.asyncio
async def test_early_close_closes_the_provider_stream():
    cloud = _cloud(["One. ", "Two."])
    events = _streamer(cloud, _Engine([])).stream(_ready())

    await anext(events)
    await events.aclose()

    assert cloud.closed


@pytest.mark.parametrize(
    "prepared",
    [
        "not a mapping",
        {},
        {"messages": []},
        {"messages": ["not a mapping"]},
        {"messages": [{"role": "tool", "content": "result"}]},
        {"messages": [{"role": "user", "content": None}]},
    ],
)
@pytest.mark.asyncio
async def test_malformed_context_fails_without_calling_any_provider(prepared):
    cloud = _cloud(["x."])
    local = _Engine(["x."])
    streamer = _streamer(cloud, local)

    events = await _collect(streamer.stream(ReadyToAnswer("turn-1", prepared)))

    assert [event.kind for event in events] == [VoiceTurnEventKind.FAILURE]
    assert cloud.calls == []
    assert local.calls == []


@pytest.mark.parametrize(
    "model", ["gpt-5", "openrouter/deepseek/deepseek-r1", "qwen3:8b"]
)
def test_cloud_route_rejects_models_not_served_by_deepseek(model):
    with pytest.raises(ValueError, match="DeepSeek"):
        RoutedSentenceGenerator(
            cloud=_cloud([]),
            cloud_model=model,
            local=_Engine([]),
            local_model=LOCAL_MODEL,
        )


def test_local_fallback_rejects_a_cloud_engine():
    with pytest.raises(ValueError, match="local"):
        RoutedSentenceGenerator(
            cloud=_cloud([]),
            cloud_model=CLOUD_MODEL,
            local=_cloud([]),
            local_model=LOCAL_MODEL,
        )


@pytest.mark.asyncio
async def test_real_cloud_engine_reaches_the_deepseek_client(monkeypatch):
    """Offline check of the actual DeepSeek path: only the SDK client is faked."""
    requests = []

    def create(**kwargs):
        requests.append(kwargs)
        return iter(
            SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content=token))]
            )
            for token in ("From DeepSeek. ", "Still streaming.")
        )

    engine = CloudEngine()
    monkeypatch.setattr(
        engine,
        "_deepseek_client",
        SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        ),
    )

    events = await _collect(_streamer(engine, _Engine([])).stream(_ready()))

    assert [event.message for event in events] == [
        "From DeepSeek.",
        "Still streaming.",
    ]
    assert requests[0]["model"] == CLOUD_MODEL
    assert requests[0]["stream"] is True
    assert "tools" not in requests[0]


@pytest.mark.parametrize(
    ("tokens", "sentences"),
    [
        (
            ["今天天气很好。我们", "出去吧！！好吗？"],
            ["今天天气很好。", "我们出去吧！！", "好吗？"],
        ),
        (["1. ", "Open it. 2", ". Close it."], ["1. Open it.", "2. Close it."]),
        (["Steps:\n10. Restart. Done."], ["Steps:", "10. Restart.", "Done."]),
        (["Use version 3.5. Then stop."], ["Use version 3.5.", "Then stop."]),
    ],
    ids=["cjk", "numbered-list", "list-after-line", "trailing-decimal"],
)
@pytest.mark.asyncio
async def test_sentence_boundaries(tokens, sentences):
    events = await _collect(_streamer(_cloud(tokens), _Engine([])).stream(_ready()))

    assert [event.message for event in events] == sentences


@pytest.mark.parametrize("engine_id", ["cloud", "litellm", "multi", "instrumented"])
def test_local_fallback_rejects_engines_that_may_route_elsewhere(engine_id):
    with pytest.raises(ValueError, match="local"):
        RoutedSentenceGenerator(
            cloud=_cloud([]),
            cloud_model=CLOUD_MODEL,
            local=_Engine([], engine_id=engine_id, is_cloud=False),
            local_model=LOCAL_MODEL,
        )


def test_cloud_route_requires_the_cloud_engine():
    with pytest.raises(ValueError, match="CloudEngine"):
        RoutedSentenceGenerator(
            cloud=_Engine([], engine_id="ollama"),
            cloud_model="deepseek-r1:8b",
            local=_Engine([]),
            local_model=LOCAL_MODEL,
        )
