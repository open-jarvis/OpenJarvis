"""LLM-backed extraction of durable facts from a conversation turn.

The extractor takes a single (user, assistant) exchange and asks a small
local model to distill any long-term, user-specific facts worth remembering.
It is deliberately defensive: extraction runs on a background thread far from
the request path, so *any* failure — a dropped Ollama connection, a timeout, a
``BrokenPipeError`` when the client went away, or simply unparseable output —
must degrade to "no facts" rather than propagate.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from typing import Any, List, Optional, Tuple

from openjarvis.core.types import Message, Role

logger = logging.getLogger(__name__)

_UPDATE_SYSTEM_PROMPT = (
    "You extract durable, long-term facts about the user from a single "
    "conversation exchange and keep existing memory accurate. A good fact is "
    "stable over time and useful in future conversations: preferences, "
    "identity, goals, ongoing projects, constraints, or relationships. Ignore "
    "one-off task details, small talk, and anything the assistant said about "
    "itself.\n\n"
    "You are also given existing stored facts. When the new exchange updates, "
    "corrects, or replaces an existing fact (for example a changed preference, "
    "role, or location), include the exact existing fact text in "
    '"supersede".\n\n'
    'Respond with ONLY a JSON object: {"add": [<new fact strings under 200 '
    'chars>], "supersede": [<exact outdated fact strings to remove>]}. '
    'If nothing changed, respond with {"add": [], "supersede": []}.'
)


_DEFAULT_SYSTEM_PROMPT = (
    "You extract durable, long-term facts about the user from a single "
    "conversation exchange. A good fact is stable over time and useful in "
    "future conversations: preferences, identity, goals, ongoing projects, "
    "constraints, or relationships. Ignore one-off task details, small talk, "
    "and anything the assistant said about itself.\n\n"
    "Respond with ONLY a JSON array of short fact strings (each under 200 "
    "characters). If there is nothing worth remembering, respond with []."
)


class FactExtractor:
    """Extract memory-worthy facts from a conversation turn via an engine."""

    def __init__(
        self,
        engine: Any,
        model: str,
        *,
        temperature: float = 0.0,
        max_tokens: int = 512,
        max_facts_per_turn: int = 10,
        max_fact_chars: int = 200,
        system_prompt: Optional[str] = None,
    ) -> None:
        self._engine = engine
        self._model = model
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._max_facts_per_turn = max_facts_per_turn
        self._max_fact_chars = max_fact_chars
        self._system_prompt = system_prompt or _DEFAULT_SYSTEM_PROMPT

    def extract(self, user_text: str, assistant_text: str = "") -> List[str]:
        """Return durable facts from the exchange. Never raises."""
        content = self._generate_raw(
            self._system_prompt,
            self._format_exchange(user_text, assistant_text),
        )
        if not content:
            return []
        return self._parse(content)

    def extract_updates(
        self,
        user_text: str,
        assistant_text: str = "",
        *,
        existing_facts: Sequence[str] = (),
    ) -> Tuple[List[str], List[str]]:
        """Return ``(facts_to_add, existing_facts_to_supersede)``. Never raises."""
        existing = [
            f.strip()
            for f in existing_facts
            if isinstance(f, str) and f.strip()
        ]
        if not existing:
            return self.extract(user_text, assistant_text), []

        exchange = self._format_exchange(user_text, assistant_text)
        if not exchange:
            return [], []

        existing_block = "\n".join(f"- {fact}" for fact in existing)
        prompt_user = (
            f"Existing facts:\n{existing_block}\n\n"
            f"New exchange:\n{exchange}"
        )
        content = self._generate_raw(self._update_prompt(), prompt_user)
        if not content:
            return [], []
        return self._parse_updates(content, existing)

    def _update_prompt(self) -> str:
        if self._system_prompt != _DEFAULT_SYSTEM_PROMPT:
            return self._system_prompt
        return _UPDATE_SYSTEM_PROMPT

    @staticmethod
    def _format_exchange(user_text: str, assistant_text: str = "") -> str:
        user_text = (user_text or "").strip()
        if not user_text:
            return ""
        exchange = f"User: {user_text}"
        if assistant_text and assistant_text.strip():
            exchange += f"\nAssistant: {assistant_text.strip()}"
        return exchange

    def _generate_raw(self, system_prompt: str, user_prompt: str) -> str:
        if not user_prompt:
            return ""
        messages = [
            Message(role=Role.SYSTEM, content=system_prompt),
            Message(role=Role.USER, content=user_prompt),
        ]
        try:
            result = self._engine.generate(
                messages,
                model=self._model,
                temperature=self._temperature,
                max_tokens=self._max_tokens,
            )
        except BrokenPipeError:
            # The classic failure mode: the model call's transport died.
            # Extraction is best-effort, so swallow it.
            logger.debug("Memory extraction aborted: broken pipe", exc_info=True)
            return ""
        except Exception:  # noqa: BLE001 — extraction must never crash the worker
            logger.debug("Memory extraction failed", exc_info=True)
            return ""

        if isinstance(result, dict):
            return result.get("content", "") or ""
        return str(result)

    # -- parsing ------------------------------------------------------------

    def _parse_updates(
        self, content: str, existing: Sequence[str]
    ) -> Tuple[List[str], List[str]]:
        """Parse an ``{"add": [...], "supersede": [...]}`` object, or array fallback."""
        match = re.search(r"\{.*\}", content, re.DOTALL)
        if match:
            try:
                parsed = json.loads(match.group(0))
                if isinstance(parsed, dict):
                    raw_add = parsed.get("add") or []
                    raw_sup = parsed.get("supersede") or []
                    add_list = (
                        self._filter_fact_items([str(x) for x in raw_add])
                        if isinstance(raw_add, list)
                        else []
                    )
                    existing_by_lower = {f.lower(): f for f in existing}
                    superseded: List[str] = []
                    seen_sup: set[str] = set()
                    if isinstance(raw_sup, list):
                        for item in raw_sup:
                            key = str(item).strip().lower()
                            canonical = existing_by_lower.get(key)
                            if canonical and key not in seen_sup:
                                seen_sup.add(key)
                                superseded.append(canonical)
                    return add_list, superseded
            except (json.JSONDecodeError, ValueError):
                pass
        return self._parse(content), []

    def _parse(self, content: str) -> List[str]:
        """Parse model output into a clean, deduped, capped list of facts."""
        if not content or not content.strip():
            return []
        return self._filter_fact_items(self._coerce_to_list(content))

    def _filter_fact_items(self, raw: List[str]) -> List[str]:
        facts: List[str] = []
        seen: set[str] = set()
        for item in raw:
            fact = self._clean_fact(item)
            if not fact:
                continue
            key = fact.lower()
            if key in seen:
                continue
            seen.add(key)
            facts.append(fact)
            if len(facts) >= self._max_facts_per_turn:
                break
        return facts

    def _coerce_to_list(self, content: str) -> List[str]:
        """Best-effort conversion of model output to a list of strings."""
        # 1. Try to locate and parse a JSON array anywhere in the output
        #    (models often wrap it in prose or code fences).
        match = re.search(r"\[.*\]", content, re.DOTALL)
        if match:
            try:
                parsed = json.loads(match.group(0))
                if isinstance(parsed, list):
                    return [str(x) for x in parsed]
            except (json.JSONDecodeError, ValueError):
                pass

        # 2. Fall back to line-based parsing (markdown bullets / numbered).
        #    Deliberately permissive: small local models routinely answer with
        #    one bare fact per line, and rejecting those would quietly stop
        #    memory capture. Injected text can trivially add list markers, so
        #    filtering here buys no defence — provenance tagging and the
        #    injection scanner in MemoryService are the real gate.
        items: List[str] = []
        for line in content.splitlines():
            line = line.strip()
            if not line:
                continue
            line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line)
            items.append(line)
        return items

    def _clean_fact(self, item: str) -> str:
        fact = str(item).strip().strip("\"'").strip()
        # Drop obvious non-facts the model sometimes emits.
        if not fact or fact.lower() in ("[]", "none", "n/a", "null"):
            return ""
        if len(fact) > self._max_fact_chars:
            fact = fact[: self._max_fact_chars].rstrip()
        return fact


__all__ = ["FactExtractor"]
