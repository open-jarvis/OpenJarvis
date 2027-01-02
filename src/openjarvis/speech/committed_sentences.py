"""DeepSeek sentence streaming with a local, pre-output-only fallback.

This is the generator behind the ``ReadyToAnswer`` phase of
:mod:`openjarvis.speech.authorized_voice`.  It calls ``InferenceEngine.stream``
without any tool schema and turns tokens into whole sentences.
"""

from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator, Mapping
from contextlib import aclosing
from typing import TYPE_CHECKING

from openjarvis.core.types import Message, Role
from openjarvis.speech.authorized_voice import (
    AnswerRoute,
    CommittedSentence,
    ReadyToAnswer,
)

if TYPE_CHECKING:
    from openjarvis.engine._stubs import InferenceEngine

logger = logging.getLogger(__name__)

CLOUD_LABEL = "Agent · Cloud"
LOCAL_FALLBACK_LABEL = "Agent · Local fallback"

# A sentence ends at terminal punctuation followed by whitespace (so "3.5" is
# not split), after CJK punctuation, or at a line break. A "1." that opens a
# line is a list marker and stays with its item.
# ponytail: abbreviations such as "e.g. " split early; use a real sentence
# tokenizer if that becomes audible in practice.
_SENTENCE_END = re.compile(
    r"(?<=[.!?…])(?<!^\d\.)(?<!^\d\d\.)\s+|(?<=[。！？])(?![。！？])\s*|\n+",
    re.MULTILINE,
)

# Wrappers and hosted engines that could answer from somewhere else.
_NOT_LOCAL_ENGINES = frozenset({"cloud", "litellm", "multi", "instrumented"})

_SPEAKABLE_ROLES = frozenset({Role.SYSTEM, Role.USER, Role.ASSISTANT})


class RoutedSentenceGenerator:
    """Stream committed sentences from DeepSeek, or locally if it never starts.

    ``ReadyToAnswer.prepared`` must be ``{"messages": [{"role", "content"}]}``.
    The local engine takes over only while no sentence has been committed.
    Afterwards a provider error propagates, so one answer never mixes models.

    Pass concrete engines, not a multiplexing wrapper: the reported route is the
    engine and model called here.
    """

    def __init__(
        self,
        *,
        cloud: InferenceEngine,
        cloud_model: str,
        local: InferenceEngine,
        local_model: str,
    ) -> None:
        # CloudEngine dispatches on this prefix; any other id would be answered
        # by a different provider while still being labelled DeepSeek.
        if not cloud_model.lower().startswith("deepseek"):
            raise ValueError(f"not a DeepSeek model: {cloud_model!r}")
        if cloud.engine_id != "cloud":
            raise ValueError("cloud engine must be a CloudEngine")
        if local.is_cloud or local.engine_id in _NOT_LOCAL_ENGINES:
            raise ValueError("fallback engine must be local")
        self._cloud = cloud
        self._local = local
        self._cloud_route = AnswerRoute(CLOUD_LABEL, "deepseek", cloud_model)
        self._local_route = AnswerRoute(
            LOCAL_FALLBACK_LABEL, local.engine_id, local_model
        )

    async def generate(self, ready: ReadyToAnswer) -> AsyncIterator[CommittedSentence]:
        messages = _messages(ready)
        committed = False
        try:
            async with aclosing(
                _sentences(self._cloud, self._cloud_route, messages)
            ) as sentences:
                async for sentence in sentences:
                    committed = True
                    yield sentence
        except Exception as exc:
            if committed:
                raise
            # Only the type: provider messages may echo prompts or credentials.
            logger.warning(
                "DeepSeek failed before the first sentence (%s)", type(exc).__name__
            )
        if committed:
            return

        async with aclosing(
            _sentences(self._local, self._local_route, messages)
        ) as sentences:
            async for sentence in sentences:
                committed = True
                yield sentence
        if not committed:
            raise RuntimeError("no provider produced a sentence")


async def _sentences(
    engine: InferenceEngine, route: AnswerRoute, messages: list[Message]
) -> AsyncIterator[CommittedSentence]:
    buffer = ""
    async with aclosing(engine.stream(messages, model=route.model)) as tokens:
        async for token in tokens:
            # Left-stripped so "^" in the pattern means "start of a sentence".
            *complete, buffer = _SENTENCE_END.split((buffer + token).lstrip(" "))
            for text in complete:
                if text.strip():
                    yield CommittedSentence(text.strip(), route)
    if buffer.strip():
        yield CommittedSentence(buffer.strip(), route)


def _messages(ready: ReadyToAnswer) -> list[Message]:
    prepared = ready.prepared
    items = prepared.get("messages") if isinstance(prepared, Mapping) else None
    if not isinstance(items, tuple) or not items:
        raise ValueError("prepared voice context needs a non-empty 'messages' list")

    messages = []
    for item in items:
        if not isinstance(item, Mapping) or not isinstance(item.get("content"), str):
            raise ValueError("each message needs a role and text content")
        role = Role(item.get("role"))
        if role not in _SPEAKABLE_ROLES:
            raise ValueError(f"unsupported message role: {role.value}")
        messages.append(Message(role=role, content=item["content"]))
    return messages


__all__ = ["CLOUD_LABEL", "LOCAL_FALLBACK_LABEL", "RoutedSentenceGenerator"]
