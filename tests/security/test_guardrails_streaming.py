"""GuardrailsEngine scans streamed reply text before it reaches the sink."""

from __future__ import annotations

import pytest

from openjarvis.engine._stubs import InferenceEngine
from openjarvis.engine.streaming import current_engine_sink, engine_text_sink
from openjarvis.security.guardrails import GuardrailsEngine, SecurityBlockError
from openjarvis.security.types import RedactionMode

KEY = "sk-abc123def456ghi789jkl012"


class _FakeInner(InferenceEngine):
    engine_id = "fake"

    def __init__(self, deltas, raise_after=False):
        self.deltas = deltas
        self.raise_after = raise_after

    def generate(self, messages, *, model, **kwargs):
        sink = current_engine_sink()
        if sink is not None:
            for d in self.deltas:
                sink(d)
        if self.raise_after:
            raise RuntimeError("boom")
        return {"content": "".join(self.deltas), "usage": {}, "model": model}

    async def stream(self, *a, **k):  # pragma: no cover
        yield ""

    def list_models(self):  # pragma: no cover
        return []

    def health(self):  # pragma: no cover
        return True


def _run(ge, sink=None):
    out = []
    with engine_text_sink(out.append if sink is None else sink):
        resp = ge.generate([], model="m")
    return resp, "".join(out), out


def test_streamed_secret_split_across_deltas_is_redacted() -> None:
    deltas = ["Your key is sk-abc123def4", "56ghi789jkl012. All done now."]
    ge = GuardrailsEngine(_FakeInner(deltas), mode=RedactionMode.REDACT)
    resp, text, _ = _run(ge)
    assert "sk-abc123" not in text
    assert "ghi789jkl012" not in text
    assert "[REDACTED:" in text
    assert text == resp["content"]


def test_clean_text_streams_unchanged() -> None:
    deltas = ["Hello there, friend. ", "How are you today?"]
    ge = GuardrailsEngine(_FakeInner(deltas), mode=RedactionMode.REDACT)
    resp, text, _ = _run(ge)
    assert text == "".join(deltas) == resp["content"]


def test_warn_mode_streams_text_through() -> None:
    deltas = [f"Key {KEY}. Fine."]
    ge = GuardrailsEngine(_FakeInner(deltas), mode=RedactionMode.WARN)
    resp, text, _ = _run(ge)
    assert text == resp["content"] == deltas[0]


def test_block_mode_streams_nothing_until_scanned() -> None:
    ge = GuardrailsEngine(_FakeInner([f"Key {KEY}. Done."]), mode=RedactionMode.BLOCK)
    out: list[str] = []
    with engine_text_sink(out.append):
        with pytest.raises(SecurityBlockError):
            ge.generate([], model="m")
    assert out == []


def test_block_mode_clean_text_arrives_in_one_write() -> None:
    ge = GuardrailsEngine(
        _FakeInner(["Hello there, friend. ", "All good."]), mode=RedactionMode.BLOCK
    )
    resp, text, pieces = _run(ge)
    assert pieces == ["Hello there, friend. All good."]
    assert text == resp["content"]


def test_no_sink_or_scan_output_off_unchanged() -> None:
    ge = GuardrailsEngine(_FakeInner(["Key " + KEY]), mode=RedactionMode.REDACT)
    assert "sk-abc123" not in ge.generate([], model="m")["content"]
    ge2 = GuardrailsEngine(
        _FakeInner(["Key " + KEY]), mode=RedactionMode.REDACT, scan_output=False
    )
    _, text, _ = _run(ge2)
    assert text == "Key " + KEY  # scan_output off: behaves exactly as before


def test_inner_error_does_not_flush_partial_sentence() -> None:
    ge = GuardrailsEngine(
        _FakeInner(["Done sentence here. partial tail"], raise_after=True),
        mode=RedactionMode.REDACT,
    )
    out: list[str] = []
    with engine_text_sink(out.append):
        with pytest.raises(RuntimeError):
            ge.generate([], model="m")
    assert "partial tail" not in "".join(out)


# -- secrets split across a sentence/newline cut ------------------------------

from openjarvis.security.scanner import PIIScanner, SecretScanner  # noqa: E402


def _user_engine(deltas):
    return GuardrailsEngine(
        _FakeInner(deltas),
        mode=RedactionMode.REDACT,
        scanners=[SecretScanner(), PIIScanner(allow=["email"])],
    )


@pytest.mark.parametrize(
    "deltas,raw",
    [
        (['Set password = "Summer2024! go team" ok. Next.'], "Summer2024"),
        (['Set password = "Summer2024! ', 'go team" ok. Next.'], "go team"),
        (['The api_key: "abcd. ', 'efgh1234" is set. Next.'], "efgh1234"),
        (
            ["Your card on file is 4111\n", "1111 1111 1111 and it expires soon."],
            "1111 1111",
        ),
        (["You can reach me on (555)\n", "123-4567 any time today."], "123-4567"),
    ],
)
def test_secret_split_at_chunk_cut_is_redacted(deltas, raw) -> None:
    resp, text, _ = _run(_user_engine(deltas))
    assert raw not in text
    assert "[REDACTED:" in text
    assert text == resp["content"]


def test_normal_reply_streams_first_sentence_before_second() -> None:
    seen = []

    class Inner(_FakeInner):
        def generate(self, messages, *, model, **kwargs):
            sink = current_engine_sink()
            sink("The weather is sunny today. ")
            seen.append(list(out))
            sink("Bring a hat.")
            return {"content": "The weather is sunny today. Bring a hat."}

    out: list[str] = []
    ge = GuardrailsEngine(Inner([]), mode=RedactionMode.REDACT)
    with engine_text_sink(out.append):
        ge.generate([], model="m")
    assert seen[0] == ["The weather is sunny today. "]
