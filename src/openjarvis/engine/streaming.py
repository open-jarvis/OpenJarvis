"""Primitives for streaming a reply while the model is still writing it.

Two context variables carry the plumbing across layers without changing any
signatures:

* the *consumer-level* variable holds the current :class:`ReplyStream`
  (set by whoever wants to show or speak the reply);
* the *engine-level* variable holds a write callable that an engine feeds
  text deltas into as they arrive.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Optional

__all__ = [
    "ReplyStream",
    "SentenceChunker",
    "current_engine_sink",
    "current_reply",
    "engine_text_sink",
    "muted_reply",
    "stream_reply_to",
]

_reply_var: ContextVar[Optional["ReplyStream"]] = ContextVar(
    "openjarvis_reply_stream", default=None
)
_engine_sink_var: ContextVar[Optional[Callable[[str], None]]] = ContextVar(
    "openjarvis_engine_text_sink", default=None
)


class ReplyStream:
    """Accumulates streamed reply text and forwards it to ``write``.

    Fed from one worker thread; ``.text`` may be read from another.
    """

    def __init__(self, write: Callable[[str], None]) -> None:
        self._write = write
        self._lock = threading.Lock()
        self._parts: list[str] = []
        self._new_response = False

    def feed(self, text: str) -> None:
        """Forward ``text`` to the writer and add it to the accumulated text."""
        if not text:
            return
        with self._lock:
            if self._new_response:
                self._new_response = False
                if "".join(self._parts):
                    text = "\n\n" + text
            self._parts.append(text)
            self._write(text)

    def new_response(self) -> None:
        """Mark the start of a new model response (e.g. after a tool call)."""
        with self._lock:
            self._new_response = True

    @property
    def text(self) -> str:
        with self._lock:
            return "".join(self._parts)

    def remainder(self, final: str) -> str:
        """Return the part of ``final`` that has not been streamed yet."""
        streamed = self.text
        if not streamed.strip():
            return final
        if final.strip() in streamed:
            return ""
        suffix = _unstreamed_suffix(streamed, final)
        return final if suffix is None else suffix


def _unstreamed_suffix(streamed: str, final: str) -> Optional[str]:
    """Suffix of ``final`` after ``streamed``, ignoring whitespace differences."""
    i = j = 0
    while j < len(streamed):
        if streamed[j].isspace():
            j += 1
            while i < len(final) and final[i].isspace():
                i += 1
        elif i < len(final) and final[i] == streamed[j]:
            i += 1
            j += 1
        else:
            return None
    return final[i:]


@contextmanager
def stream_reply_to(stream: ReplyStream) -> Iterator[None]:
    """Make ``stream`` the current reply stream inside the block."""
    token = _reply_var.set(stream)
    try:
        yield
    finally:
        _reply_var.reset(token)


@contextmanager
def muted_reply() -> Iterator[None]:
    """Hide the current reply stream inside the block (e.g. sub-agents)."""
    token = _reply_var.set(None)
    try:
        yield
    finally:
        _reply_var.reset(token)


def current_reply() -> Optional[ReplyStream]:
    return _reply_var.get()


@contextmanager
def engine_text_sink(write: Optional[Callable[[str], None]]) -> Iterator[None]:
    """Set the callable engines feed text deltas into inside the block."""
    token = _engine_sink_var.set(write)
    try:
        yield
    finally:
        _engine_sink_var.reset(token)


def current_engine_sink() -> Optional[Callable[[str], None]]:
    return _engine_sink_var.get()


_THINK_OPEN = "<think>"
_THINK_CLOSE = "</think>"
_SENTENCE_END = ".!?…"


def _partial_tail(text: str, tag: str) -> int:
    """Length of the longest suffix of ``text`` that is a proper prefix of ``tag``."""
    for k in range(min(len(tag) - 1, len(text)), 0, -1):
        if text.endswith(tag[:k]):
            return k
    return 0


class SentenceChunker:
    """Groups streamed deltas into sentence-sized pieces.

    Lossless: the concatenated pieces equal the input with ``<think>...</think>``
    blocks removed. A piece ends after sentence punctuation (or a newline) plus
    the whitespace that follows it, and is at least ``min_chars`` long.
    """

    def __init__(self, emit: Callable[[str], None], min_chars: int = 20) -> None:
        self._emit = emit
        self._min_chars = min_chars
        self._raw = ""  # undecided text (possible partial tag, or think body)
        self._in_think = False
        self._buf = ""  # visible text not yet emitted

    def feed(self, delta: str) -> None:
        self._raw += delta
        while True:
            if self._in_think:
                i = self._raw.find(_THINK_CLOSE)
                if i < 0:
                    keep = _partial_tail(self._raw, _THINK_CLOSE)
                    self._raw = self._raw[len(self._raw) - keep:]
                    break
                self._raw = self._raw[i + len(_THINK_CLOSE):]
                self._in_think = False
            else:
                i = self._raw.find(_THINK_OPEN)
                if i >= 0:
                    self._buf += self._raw[:i]
                    self._raw = self._raw[i + len(_THINK_OPEN):]
                    self._in_think = True
                else:
                    keep = _partial_tail(self._raw, _THINK_OPEN)
                    cut = len(self._raw) - keep
                    self._buf += self._raw[:cut]
                    self._raw = self._raw[cut:]
                    break
        self._drain()

    def _drain(self) -> None:
        buf = self._buf
        start = 0
        i = 0
        while i < len(buf):
            c = buf[i]
            boundary = c == "\n" or (
                c in _SENTENCE_END and i + 1 < len(buf) and buf[i + 1].isspace()
            )
            if boundary:
                end = i + 1
                while end < len(buf) and buf[end].isspace():
                    end += 1
                if end - start >= self._min_chars:
                    self._emit(buf[start:end])
                    start = i = end
                    continue
            i += 1
        self._buf = buf[start:]

    def flush(self) -> None:
        """Emit whatever is left (an unfinished think block is dropped)."""
        if not self._in_think:
            self._buf += self._raw
        self._raw = ""
        self._in_think = False
        if self._buf:
            self._emit(self._buf)
        self._buf = ""
