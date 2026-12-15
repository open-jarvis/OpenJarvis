"""Tests for the reply-stream primitives."""

from __future__ import annotations

from openjarvis.engine.streaming import (
    ReplyStream,
    SentenceChunker,
    current_engine_sink,
    current_reply,
    engine_text_sink,
    muted_reply,
    stream_reply_to,
)


def _stream() -> tuple[ReplyStream, list[str]]:
    sent: list[str] = []
    return ReplyStream(sent.append), sent


def test_feed_separates_responses():
    s, sent = _stream()
    s.feed("I'll check.")
    s.new_response()
    s.feed("You have 3.")
    assert s.text == "I'll check.\n\nYou have 3."
    assert "".join(sent) == s.text


def test_remainder_when_nothing_streamed():
    s, _ = _stream()
    assert s.remainder("Final answer.") == "Final answer."


def test_remainder_preamble_case():
    s, _ = _stream()
    s.feed("I'll check.")
    s.new_response()
    s.feed("You have 3.")
    assert s.remainder("You have 3.") == ""


def test_remainder_suffix():
    s, _ = _stream()
    s.feed("Hello there.")
    assert s.remainder("Hello there. Bye.").strip() == "Bye."


def test_remainder_when_final_not_in_streamed():
    s, _ = _stream()
    s.feed("I'll check.")
    final = "Maximum turns reached without a final answer."
    assert s.remainder(final) == final


def test_chunker_sentences_and_min_chars():
    out: list[str] = []
    c = SentenceChunker(out.append, min_chars=10)
    for d in ("Hi. ", "This is a test. And", " more"):
        c.feed(d)
    c.flush()
    assert out == ["Hi. This is a test. ", "And more"]


def test_chunker_drops_split_think_block():
    out: list[str] = []
    c = SentenceChunker(out.append)
    for d in ("<thi", "nk>secret</th", "ink>Answer."):
        c.feed(d)
    c.flush()
    assert out == ["Answer."]


def test_chunker_is_lossless():
    out: list[str] = []
    c = SentenceChunker(out.append, min_chars=5)
    deltas = ["Hello the", "re. How are", " you?\nFine", "! Thanks.\n", "\nBye"]
    for d in deltas:
        c.feed(d)
    c.flush()
    assert "".join(out) == "".join(deltas)


def test_chunker_lossless_with_think_removed():
    out: list[str] = []
    c = SentenceChunker(out.append, min_chars=5)
    for d in ("<think>x. y.</think>Hello there. ", "Next one."):
        c.feed(d)
    c.flush()
    assert "".join(out) == "Hello there. Next one."


def test_muted_reply_hides_stream():
    s, _ = _stream()
    assert current_reply() is None
    with stream_reply_to(s):
        assert current_reply() is s
        with muted_reply():
            assert current_reply() is None
        assert current_reply() is s
    assert current_reply() is None


def test_engine_text_sink_scoped():
    assert current_engine_sink() is None
    sink = [].append
    with engine_text_sink(sink):
        assert current_engine_sink() is sink
    assert current_engine_sink() is None
