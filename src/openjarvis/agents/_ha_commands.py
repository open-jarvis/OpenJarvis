"""Deterministic Home Assistant commands for the orchestrator agent.

The mixin understands on/off/temperature requests in Hebrew and English,
resolves one exact entity from live Home Assistant data, performs the write
through the policy-enforced tool path, and reports success only after reading
the device state back. Every outcome is explicit: verified, waiting for human
approval, denied by policy, timed out, unavailable, mismatched or unverified.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Optional

from openjarvis.agents._stubs import AgentContext, AgentResult
from openjarvis.core.types import ToolCall, ToolResult, extract_current_turn
from openjarvis.smart_home.intents import (
    _ALL_WORDS,
    _DOMAIN_NOUNS,
    _OFF_HE,
    _ON_HE,
    _SET_HE,
    HomeCommand,
    alias_words,
    detect_language,
    device_mentions,
    domain_hint,
    is_device_action_question,
    other_device_mentions,
    parse_home_command,
    resolve_alias,
    strip_greeting,
)
from openjarvis.smart_home.policy import (
    AC_MAX_TEMP_C,
    AC_MIN_TEMP_C,
    _as_celsius,
    _payload_attributes,
    expected_ha_states,
    expected_ha_temperature,
)

_DEICTIC = re.compile(
    r"(?<![א-ת])(?:אותו|אותה|אותם|אותן|זה|זאת)(?![א-ת])"
    r"|\b(?:it|them|that|this\s+one)\b",
    re.IGNORECASE,
)
_SEARCH_FIELDS = ["entity_id", "friendly_name", "domain", "state", "area"]
# "Turn everything off" verifies each device after a settle delay, so it gets
# its own time budget (the whole message budget is 60 s).
_OFF_ALL_BUDGET_SECONDS = 45.0
_UNAVAILABLE_STATES = frozenset({"unavailable", "unknown"})
# (Hebrew, English) names for the "couldn't check" part of a house-wide shutdown.
_DOMAIN_LABELS = {
    "light": ("אורות", "lights"),
    "switch": ("מפסקים", "switches"),
    "climate": ("מזגנים", "air conditioners"),
    "media_player": ("טלוויזיה/מדיה", "TV/media players"),
    "fan": ("מאווררים", "fans"),
}
_COMMAND_WORDS = frozenset(
    {
        "הדלק",
        "תדליק",
        "תדליקי",
        "להדליק",
        "הפעל",
        "תפעיל",
        "תפעילי",
        "להפעיל",
        "כבה",
        "תכבה",
        "תכבי",
        "כבי",
        "לכבות",
        "turn",
        "switch",
        "power",
        "on",
        "off",
        "me",
        "מתחת",
        "לי",
    }
) | frozenset(_ON_HE + _OFF_HE)
# Words that can sit next to a device noun without naming a device ("turn off the
# light now, thanks", "אפשר לכבות את האור?"). Whatever else is left over is a
# qualifier (a room, a name) that has to match a real entity.
_FILLER_WORDS = (
    frozenset(
        (
            "can could would will shall should you your me my mine our us we it its "
            "this that these those here there now then just also too again already "
            "still thanks thank thx ok okay hey hi hello yo jarvis and or to at in on "
            "of for from by near with up down off out one ones right home house set "
            "change make adjust raise lower put turn degrees degree celsius "
            "temperature temp immediately quickly asap kindly go ahead want need like "
            "let lets is are be do does shut enable disable power switch over room "
            "rooms favor favour solid mind bulb bulbs lighting lamps fans tvs acs "
            "switches sockets plugs televisions conditioning conditioner aircon "
            "device devices appliance appliances pls plz real quick kids kid "
            "children child every each once soon possible as "
            "אפשר תוכל תוכלי תוכלו יכול יכולה אתה אתם אני אנחנו לי לנו שלי שלנו שלך "
            "זה זאת זו הזה הזאת הזו אותו אותה אותם אותן כאן פה שם תודה נא גם כבר רק "
            "בית ביתי מעלות מעלה צלזיוס טמפרטורה טמפ אחד אחת קצת מעט רוויס עשה תעשה "
            "תעשי עשי טובה יכולים יכולות אתן חדר חדרים ההוא ההיא נורות מנורות "
            "מאווררים שקעים מתגים מפסקים תאורות מכשיר מכשירים יאללה מיד שעה "
            "ילדים ילד"
        ).split()
    )
    | frozenset(_SET_HE + _ON_HE + _OFF_HE)
)
# "One but not the other": the router acts on exactly one device, so a message
# that excludes or contrasts devices is never guessed at.
_CONTRAST = re.compile(
    r"\b(?:not|but|except|besides|instead\s+of|rather\s+than|other\s+than|"
    r"apart\s+from|aside\s+from|excluding|leave|keep|without)\b"
    r"|(?<![א-ת])(?:אבל|ולא|חוץ\s+מ|חוץ\s+ל|מלבד|פרט\s+ל|במקום|בניגוד\s+ל|בלי|ללא|"
    r"תשאיר|תשאירו|תשאירי|השאר)",
    re.IGNORECASE,
)
# Words that name a *kind* of other device generically; they say nothing about
# which device was meant, so they are not grounds for refusing.
_GENERIC_OTHER = frozenset(
    {"device", "devices", "appliance", "appliances", "מכשיר", "מכשירים"}
)


def _device_tokens(text: str) -> list[str]:
    """Content words that could name a device (command words removed)."""
    from openjarvis.smart_home.policy import (
        homeassistant_name_forms,
        homeassistant_target_tokens,
    )

    return [
        token
        for token in homeassistant_target_tokens(text)
        if not homeassistant_name_forms(token) & _COMMAND_WORDS
    ]


def _room_words(text: str, room: str) -> set[str]:
    """Words of the phrase that named ``room`` ("living room", "במטבח")."""
    from openjarvis.smart_home.policy import infer_homeassistant_room

    words = re.findall(r"[א-תa-z0-9_]+", text.lower())
    covered: set[int] = set()
    for size in (1, 2, 3):
        for start in range(len(words) - size + 1):
            span = range(start, start + size)
            if covered.intersection(span):
                continue
            if infer_homeassistant_room(" ".join(words[start : start + size])) == room:
                covered.update(span)
    return {words[index] for index in covered}


def _generic_words(text: str, room: str) -> set[str]:
    """Words that describe a kind of device or a room, not *which* device."""
    from openjarvis.smart_home.policy import homeassistant_name_forms

    generic: set[str] = set(homeassistant_name_forms(room)) if room else set()
    for nouns, *_rest in _DOMAIN_NOUNS:
        for noun in nouns:
            for word in noun.split():
                generic |= homeassistant_name_forms(word)
    for word in _room_words(text, room) if room else ():
        generic |= homeassistant_name_forms(word)
    return generic


def _qualifiers(tokens: list[str], generic: set[str]) -> list[str]:
    """Words that say *which* device ("bathroom", "דורון", "speaker")."""
    from openjarvis.smart_home.policy import homeassistant_name_forms

    skip = generic | _FILLER_WORDS
    return [token for token in tokens if not homeassistant_name_forms(token) & skip]


def _has_all(entity: dict, words: list[str]) -> bool:
    """Whether the entity's name/area carries EVERY word, not just one of them."""
    from openjarvis.smart_home.policy import homeassistant_match_score

    return all(homeassistant_match_score(entity, [word]) > 0 for word in words)


def _missing(entities: list[dict], words: list[str]) -> list[str]:
    """The words no entity carries (all of them when each is carried by some)."""
    from openjarvis.smart_home.policy import homeassistant_match_score

    lost = [
        word
        for word in words
        if not any(homeassistant_match_score(e, [word]) > 0 for e in entities)
    ]
    return lost or words


def _alias_leftover(cmd: HomeCommand, alias: tuple[str, str, str]) -> list[str]:
    """Words left in the command after a known household name took its share."""
    from openjarvis.smart_home.policy import (
        homeassistant_name_forms,
        infer_homeassistant_room,
    )

    room = infer_homeassistant_room(cmd.context_text)
    generic = _generic_words(cmd.context_text, room)
    for word in alias_words(alias[0]):
        generic |= homeassistant_name_forms(word)
    return [
        word
        for word in _qualifiers(_device_tokens(cmd.text), generic)
        if not (cmd.kind == "set_temperature" and word.isdigit())
    ]


def _specific_others(text: str) -> list[str]:
    """Named devices the router cannot control (a camera, a speaker, a lock)."""
    return sorted(
        word
        for word in (item.split(":", 1)[1] for item in other_device_mentions(text))
        if word not in _GENERIC_OTHER
    )


def _names_several_devices(text: str) -> bool:
    """More than one device, one explicitly excluded, or "everything" plus one."""
    mentions = device_mentions(text)
    return (
        bool(_CONTRAST.search(text))
        or len(mentions) > 1
        or bool(mentions and _ALL_WORDS.search(text))
    )


def _orch() -> Any:
    # Retry/settle knobs live next to the agent so they can be tuned in one place.
    import openjarvis.agents.orchestrator as orchestrator

    return orchestrator


def _pick(lang: str, he: str, en: str) -> str:
    return he if lang == "he" else en


def _minutes_left(expires_at: str) -> int:
    try:
        expiry = datetime.fromisoformat(expires_at)
    except (TypeError, ValueError):
        return 15
    remaining = (expiry - datetime.now(timezone.utc)).total_seconds()
    return max(1, int(remaining // 60) + (1 if remaining % 60 else 0))


def _parse_payload(content: Any) -> dict:
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except (json.JSONDecodeError, TypeError, ValueError):
            return {}
    return content if isinstance(content, dict) else {}


def _payload_value(payload: dict, *keys: str) -> str:
    """First non-empty ``keys`` value at the top level or under ``data``."""
    data = payload.get("data")
    for source in (payload, data if isinstance(data, dict) else {}):
        for key in keys:
            value = source.get(key)
            if value not in (None, ""):
                return str(value).strip()
    return ""


class HomeCommandMixin:
    """Host class provides ``_tools``, ``_executor`` and ``_check_tool_allowed``."""

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    def _try_home_command(
        self,
        input_text: str,
        context: Optional[AgentContext] = None,
    ) -> Optional[AgentResult]:
        """Handle a device command before any model call; ``None`` if not one."""
        text = strip_greeting(extract_current_turn(input_text))
        cmd = parse_home_command(text)
        if cmd is None:
            if is_device_action_question(text):
                # "Should I turn off the garage light?" is not a command, but a
                # model with write tools might still act on it.
                return self._ha_reply(
                    _pick(
                        detect_language(text),
                        "זו שאלה ולא פקודה, ולכן לא ביצעתי שום פעולה. אם תרצה "
                        "שאבצע, כתוב זאת כפקודה ישירה.",
                        "That's a question, not a command, so I did nothing. If "
                        "you want me to act, send it as a direct command.",
                    ),
                    "no_action",
                )
            return None
        lang = cmd.lang

        # Negation, time/condition expressions and mixed on/off never write,
        # whether or not a device noun was recognised ("אל תכבה את התנור",
        # "turn off everything at 10pm"): the model must not see them either.
        if cmd.kind == "deferred":
            return self._ha_reply(
                _pick(
                    lang,
                    "אני מבצע רק פקודות מיידיות — בלי תזמון, תזכורות או תנאים. "
                    "לא ביצעתי שום פעולה.",
                    "I only run immediate commands — no scheduling, reminders or "
                    "conditions. I did not do anything.",
                ),
                "no_action",
            )
        if cmd.kind == "negated":
            return self._ha_reply(
                _pick(
                    lang,
                    "בסדר, לא ביצעתי שום פעולה.",
                    "Okay, I did not do anything.",
                ),
                "no_action",
            )
        if cmd.kind == "ambiguous":
            return self._ha_reply(
                _pick(
                    lang,
                    "לא הבנתי אם להדליק או לכבות. מה לעשות?",
                    "I couldn't tell whether to turn it on or off. Which one?",
                ),
                "clarify",
            )

        alias = resolve_alias(text)
        hint = domain_hint(text)
        has_target = bool(cmd.entity_id or alias or hint)

        if cmd.kind in {"on", "off", "set_temperature"} and _names_several_devices(
            text
        ):
            # "the kitchen light, not the garage light" / "the TV and the AC":
            # resolving only the first name could switch the wrong device.
            return self._ha_reply(
                _pick(
                    lang,
                    "ציינת יותר ממכשיר אחד, או הוצאת מכשיר מהפקודה, ולכן לא "
                    "ביצעתי שום פעולה. שלח פקודה אחת לכל מכשיר.",
                    "That names more than one device, or leaves one out, so I "
                    "did nothing. Send one command for one device.",
                ),
                "clarify",
            )
        if cmd.kind in {"on", "off", "set_temperature"} and not (
            alias or cmd.entity_id
        ):
            # "turn off the camera in the living room": a device the router does
            # not control must not turn into "the living-room light".
            others = _specific_others(text)
            if others:
                return self._ha_not_found_named(lang, others)
        if cmd.kind in {"on", "off"} and not has_target and _DEICTIC.search(text):
            # "turn it off": resolve "it" from the device the conversation named.
            subject = self._ha_prior_subject(context)
            if subject:
                cmd = replace(cmd, subject=subject)
                alias = resolve_alias(cmd.context_text)
                hint = domain_hint(cmd.context_text)
                has_target = True
            else:
                return self._ha_reply(
                    _pick(
                        lang,
                        "לאיזה מכשיר התכוונת? ציין את השם.",
                        "Which device do you mean? Please name it.",
                    ),
                    "clarify",
                )
        if cmd.kind == "off_all":
            return self._ha_turn_off_everything(cmd, context)
        if cmd.kind == "set_temperature":
            return self._ha_set_temperature(cmd, alias, context)
        return self._ha_switch(cmd, alias, hint, context)

    # ------------------------------------------------------------------
    # Shared plumbing
    # ------------------------------------------------------------------

    @staticmethod
    def _ha_prior_subject(context: Optional[AgentContext]) -> str:
        """The one controllable device the latest device message named, else ``""``.

        The search stops at the most recent message that names *any* device,
        known or not: after a message about a camera or a lock, "it" must not
        skip back to an older light. System messages and injected memory blocks
        are not part of the conversation and never supply a referent.
        """
        conversation = getattr(context, "conversation", None)
        messages = list(getattr(conversation, "messages", []) or [])
        for message in reversed(messages[-6:]):
            role = getattr(message, "role", "")
            metadata = getattr(message, "metadata", None)
            if getattr(role, "value", role) == "system" or (
                isinstance(metadata, dict) and metadata.get("memory_context")
            ):
                continue
            content = str(getattr(message, "content", "") or "")
            mentions = device_mentions(content)
            others = other_device_mentions(content)
            if not mentions and not others:
                continue
            if len(mentions) == 1 and not others:
                return content
            # Several devices (a status listing) or one the router cannot
            # switch (a camera, a lock): "it" has no referent to act on.
            return ""
        return ""

    def _ha_not_found_named(
        self,
        lang: str,
        words: list[str],
        results: Optional[list[ToolResult]] = None,
    ) -> AgentResult:
        """Nothing was written: say which words matched no device."""
        named = " ".join(words)
        return self._ha_reply(
            _pick(
                lang,
                f"לא מצאתי מכשיר שמתאים ל-'{named}', ולא ביצעתי שום פעולה. "
                "ציין את שם המכשיר בדיוק.",
                f"I couldn't find a device matching '{named}', so I did nothing. "
                "Please give the exact device name.",
            ),
            "not_found",
            results,
        )

    @staticmethod
    def _ha_reply(
        content: str,
        outcome: str,
        results: Optional[list[ToolResult]] = None,
        **metadata: Any,
    ) -> AgentResult:
        return AgentResult(
            content=content,
            tool_results=list(results or []),
            turns=1,
            metadata={
                "home_assistant_action": True,
                "ha_outcome": outcome,
                **metadata,
            },
        )

    def _ha_tool(self, name: str) -> Any:
        for tool in self._tools:
            if getattr(getattr(tool, "spec", None), "name", "") == name:
                return tool
        return None

    def _ha_call(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Optional[AgentContext],
        call_id: str,
    ) -> ToolResult:
        meta = context.metadata if context is not None else {}
        call = ToolCall(
            id=call_id,
            name=name,
            arguments=json.dumps(arguments, ensure_ascii=False),
            requester_id=meta.get("requester_id", ""),
            chat_id=meta.get("chat_id", ""),
            correlation_id=meta.get("correlation_id", ""),
            owner_id=meta.get("owner_id", ""),
        )
        denial = self._check_tool_allowed(call)
        if denial is not None:
            return denial
        return self._executor.execute(call)

    def _ha_search(
        self,
        domain: str,
        query: str = "",
        area: str = "",
        limit: int = 100,
    ) -> tuple[list[dict], list[ToolResult], bool]:
        from openjarvis.smart_home.policy import parse_homeassistant_search_entities

        tool = self._ha_tool("ha_search")
        if tool is None:
            return [], [], True
        result = self._executor.execute(
            ToolCall(
                id=f"ha_search_{domain}",
                name="ha_search",
                arguments=json.dumps(
                    {
                        "query": query,
                        "domain_filter": domain,
                        "area_filter": area or None,
                        "exact_match": False,
                        "limit": limit,
                        "result_fields": _SEARCH_FIELDS,
                    },
                    ensure_ascii=False,
                ),
            )
        )
        if not result.success:
            return [], [result], True
        return parse_homeassistant_search_entities(result.content), [result], False

    # ------------------------------------------------------------------
    # Target resolution
    # ------------------------------------------------------------------

    def _ha_candidates(
        self,
        cmd: HomeCommand,
        hint: Optional[tuple[tuple[str, ...], str, str]],
        alias: Optional[tuple[str, str, str]] = None,
    ) -> tuple[list[dict], list[ToolResult], bool, bool, list[str]]:
        """Live entities matching the request.

        Returns ``(entities, results, failed, basis, unmatched)``. ``unmatched``
        holds the words the user used to name a device ("bathroom") when live
        entities exist but none of them carries that name.
        """
        from openjarvis.smart_home.policy import (
            _HA_CONTROL_DOMAINS,
            filter_homeassistant_appliances,
            homeassistant_drop_sub_settings,
            homeassistant_entity_in_room,
            homeassistant_match_score,
            homeassistant_name_forms,
            infer_homeassistant_room,
        )

        room = infer_homeassistant_room(cmd.context_text)
        tokens = _device_tokens(cmd.context_text)
        results: list[ToolResult] = []
        failed = False

        if hint is not None:
            domains, label_he, _label_en = hint
            entities: list[dict] = []
            for domain in domains:
                found, res, bad = self._ha_search(domain, label_he, room)
                results += res
                failed = failed or bad
                if not found and not bad:
                    found, res, bad = self._ha_search(domain, "", room)
                    results += res
                    failed = failed or bad
                entities += found
            entities = filter_homeassistant_appliances(entities)
            if room:
                entities = [
                    e for e in entities if homeassistant_entity_in_room(e, room)
                ]
            generic = _generic_words(cmd.context_text, room)
            if alias is None:
                # A known household name already picked its exact entity (and is
                # gated in _ha_resolve). For on/off, EVERY word the user used to say
                # *which* device must be carried by the entity; set-temperature
                # keeps the earlier lenient narrowing.
                if cmd.kind in {"on", "off"}:
                    words = _qualifiers(_device_tokens(cmd.text), generic)
                    if words and entities:
                        fits = [e for e in entities if _has_all(e, words)]
                        if not fits:
                            # Never fall back to "whichever light is on" when no
                            # entity carries the name the user gave.
                            return [], results, failed, True, _missing(entities, words)
                        entities = homeassistant_drop_sub_settings(fits)
                else:
                    extra = [
                        t for t in tokens if not homeassistant_name_forms(t) & generic
                    ]
                    if extra and len(entities) > 1:
                        scored = [
                            (homeassistant_match_score(e, extra), e) for e in entities
                        ]
                        best = max(score for score, _ in scored)
                        if best > 0:
                            entities = homeassistant_drop_sub_settings(
                                [e for score, e in scored if score == best]
                            )
            return entities, results, failed, True, []

        if not tokens or self._ha_tool("ha_search") is None:
            return [], results, failed, False, []
        # Without a device noun, EVERY word that names the device must be carried
        # by the entity ("the speaker in the living room" is not the living-room
        # strip just because the room word matches).
        words = _qualifiers(tokens, _generic_words(cmd.context_text, room))
        if not words:
            return [], results, failed, False, []
        queries: set[str] = set()
        for token in words:
            queries |= homeassistant_name_forms(token)
        seen: dict[str, dict] = {}
        for query in sorted(queries):
            for domain in _HA_CONTROL_DOMAINS:
                found, res, bad = self._ha_search(domain, query, "", 50)
                results += res
                failed = failed or bad
                for item in found:
                    seen.setdefault(str(item.get("entity_id") or ""), item)
        entities = filter_homeassistant_appliances([e for k, e in seen.items() if k])
        fits = [e for e in entities if _has_all(e, words)]
        if not fits:
            return [], results, failed, False, _missing(entities, words)
        scored = [(homeassistant_match_score(e, tokens), e) for e in fits]
        best = max(score for score, _ in scored)
        top = homeassistant_drop_sub_settings(
            [e for score, e in scored if score == best]
        )
        return top, results, failed, True, []

    def _ha_resolve(
        self,
        cmd: HomeCommand,
        alias: Optional[tuple[str, str, str]],
        hint: Optional[tuple[tuple[str, ...], str, str]],
    ) -> tuple[Optional[dict], Optional[AgentResult]]:
        """One entity to act on, or a ready reply (clarification/not found)."""
        from openjarvis.smart_home.policy import is_active_homeassistant_state

        lang = cmd.lang
        want_on = cmd.kind == "on"
        direction = cmd.kind in {"on", "off"}
        if cmd.entity_id:
            return {"entity_id": cmd.entity_id, "friendly_name": cmd.entity_id}, None

        entities, results, failed, basis, unmatched = self._ha_candidates(
            cmd, hint, alias
        )
        label = _pick(lang, hint[1], hint[2]) if hint else ""

        if alias is not None:
            # A known household name picks one exact entity among the matches, but
            # only when it accounts for what the user said ("the garage light for
            # the kids" has an extra word the router cannot place).
            leftover = _alias_leftover(cmd, alias)
            if leftover:
                return None, self._ha_not_found_named(lang, leftover, results)
            alias_id, name_he, name_en = alias
            matched = [e for e in entities if e.get("entity_id") == alias_id]
            entities = matched or [
                {
                    "entity_id": alias_id,
                    "friendly_name": _pick(lang, name_he, name_en),
                }
            ]
        elif unmatched and not failed:
            # The user named a device ("the bathroom light") that no live entity
            # carries; say so instead of switching some other light.
            return None, self._ha_not_found_named(lang, unmatched, results)
        elif not entities:
            if not basis and self._ha_tool("ha_search") is None:
                # No Home Assistant search available: nothing to resolve against.
                # A device the router cannot control is never handed to the model.
                other = _specific_others(cmd.text)
                if other:
                    return None, self._ha_not_found_named(lang, other)
                return None, None
            if failed:
                return None, self._ha_reply(
                    _pick(
                        lang,
                        "לא הצלחתי לאמת את מצב המכשירים כרגע.",
                        "I couldn't check the devices right now.",
                    ),
                    "unavailable",
                    results,
                )
            if not basis and not _device_tokens(cmd.context_text):
                return None, self._ha_reply(
                    _pick(
                        lang,
                        "איזה מכשיר? ציין את השם (למשל: האור בסלון).",
                        "Which device? Please name it "
                        "(for example: the living room light).",
                    ),
                    "clarify",
                    results,
                )
            # Never hand an unresolved device command to the model: it could
            # claim success without any verified device change.
            return None, self._ha_reply(
                _pick(
                    lang,
                    f"לא נמצא {label or 'מכשיר'} מתאים, ולא ביצעתי שום פעולה. "
                    "ציין את שם המכשיר בדיוק.",
                    f"I couldn't find a matching {label or 'device'}, so I did "
                    "nothing. Please give the exact device name.",
                ),
                "not_found",
                results,
            )

        def state_of(item: dict) -> str:
            return str(item.get("state") or "").strip().lower()

        def known_state(item: dict) -> bool:
            return "state" in item and item.get("state") is not None

        if direction:
            usable = [
                e
                for e in entities
                if state_of(e) not in _UNAVAILABLE_STATES
                and (
                    not known_state(e)
                    or is_active_homeassistant_state(e.get("state")) != want_on
                )
            ]
        else:
            usable = [e for e in entities if state_of(e) not in _UNAVAILABLE_STATES]

        if not usable:
            first = entities[0]
            name = str(first.get("friendly_name") or first.get("entity_id") or label)
            if state_of(first) in _UNAVAILABLE_STATES:
                return None, self._ha_reply(
                    _pick(
                        lang,
                        f"{name} אינו זמין כרגע ב-Home Assistant.",
                        f"{name} is unavailable in Home Assistant right now.",
                    ),
                    "unavailable",
                    results,
                )
            return None, self._ha_reply(
                _pick(
                    lang,
                    f"{name} כבר {'דלוק' if want_on else 'כבוי'}.",
                    f"{name} is already {'on' if want_on else 'off'}.",
                ),
                "already",
                results,
            )

        if len(usable) > 1:
            names = [str(e.get("friendly_name") or e.get("entity_id")) for e in usable]
            listed = "، ".join(n for n in names[:8] if n)
            return None, self._ha_reply(
                _pick(
                    lang,
                    f"מצאתי כמה מכשירים תואמים: {listed}. ציין את השם המדויק.",
                    f"I found several matching devices: {listed}. "
                    "Please give the exact name.",
                ),
                "ambiguous",
                results,
            )

        return usable[0], None

    # ------------------------------------------------------------------
    # Write + verified readback
    # ------------------------------------------------------------------

    def _ha_write_and_verify(
        self,
        entity: dict,
        *,
        service: str,
        data: Optional[dict],
        phrases: dict[str, tuple[str, str]],
        context: Optional[AgentContext],
        lang: str,
    ) -> AgentResult:
        """Write once, then confirm the real device state before claiming success.

        ``phrases`` carries ``label`` (for the approval prompt) and ``try``
        (for a failed attempt), each as a (Hebrew, English) pair.
        """
        entity_id = str(entity["entity_id"]).strip()
        name = str(entity.get("friendly_name") or entity_id)
        domain = entity_id.split(".", 1)[0]
        label = _pick(lang, *phrases["label"])
        arguments: dict[str, Any] = {
            "domain": domain,
            "service": service,
            "entity_id": entity_id,
            "wait": True,
        }
        if data:
            arguments["data"] = data

        if self._ha_tool("ha_call_write_tool") is None:
            return self._ha_reply(
                _pick(
                    lang,
                    f"לא הצלחתי לבצע את הפעולה על {name} כרגע.",
                    f"I couldn't perform the action on {name} right now.",
                ),
                "unavailable",
            )

        write = self._ha_call(
            "ha_call_write_tool",
            {"name": "ha_call_service", "arguments": arguments},
            context,
            f"ha_action_{service}_{entity_id}",
        )
        if write.metadata.get("approval_pending"):
            action_id = write.metadata.get("action_id", "")
            minutes = _minutes_left(write.metadata.get("expires_at", ""))
            return self._ha_reply(
                _pick(
                    lang,
                    f"הפעולה ({label}) על {name} דורשת אישור ממך. "
                    f"אשר עם /approve {action_id} או דחה עם /deny {action_id} "
                    f"(תקף ל-{minutes} דקות).",
                    f"{label.capitalize()} {name} needs your approval. "
                    f"Approve with /approve {action_id} or reject with "
                    f"/deny {action_id} (valid for {minutes} min).",
                ),
                "pending_approval",
                [write],
                action_id=action_id,
            )
        if not write.success:
            return self._ha_failure(write, name, lang)

        returned = _payload_value(
            _parse_payload(write.content), "entity_id", "verified_entity_id"
        )
        if returned and returned != entity_id:
            return self._ha_reply(
                _pick(
                    lang,
                    "לא אומת שהפעולה בוצעה על הישות המבוקשת.",
                    "I couldn't confirm the action ran on the requested device.",
                ),
                "mismatch",
                [write],
            )

        if self._ha_tool("ha_call_read_tool") is None:
            return self._ha_unverified(name, lang, [write])

        orch = _orch()
        service_data = arguments.get("data") or {}
        expected = expected_ha_states(entity_id, service, service_data)
        expected_temp = expected_ha_temperature(service, service_data)
        results: list[ToolResult] = [write]
        state = ""
        temperature: Optional[float] = None
        for _attempt in range(orch._HA_VERIFY_READS):
            orch.time.sleep(orch._HA_SETTLE_SECONDS)
            read = self._ha_call(
                "ha_call_read_tool",
                {"name": "ha_get_state", "arguments": {"entity_id": entity_id}},
                context,
                f"ha_read_{service}_{entity_id}",
            )
            results.append(read)
            if not read.success:
                return self._ha_unverified(name, lang, results)
            payload = _parse_payload(read.content)
            if _payload_value(payload, "entity_id", "verified_entity_id") != entity_id:
                return self._ha_reply(
                    _pick(
                        lang,
                        "לא אומת שהמצב שייך לישות המבוקשת.",
                        "I couldn't confirm the state belongs to the requested device.",
                    ),
                    "mismatch",
                    results,
                )
            state = _payload_value(payload, "state", "verified_state").lower()
            temperature = _as_celsius(_payload_attributes(payload).get("temperature"))
            if state in _UNAVAILABLE_STATES:
                break
            state_ok = not expected or state in expected
            temp_ok = expected_temp is None or (
                temperature is not None and abs(temperature - expected_temp) < 0.05
            )
            if state and state_ok and temp_ok:
                return self._ha_verified(
                    entity_id, service, expected_temp, name, lang, results
                )

        if not state:
            return self._ha_unverified(name, lang, results)
        if state in _UNAVAILABLE_STATES:
            return self._ha_reply(
                _pick(
                    lang,
                    f"{name} אינו זמין כרגע ולכן לא ניתן לאמת את הפעולה.",
                    f"{name} is unavailable, so I can't confirm the action.",
                ),
                "unavailable",
                results,
            )
        if expected_temp is not None and (not expected or state in expected):
            shown = "?" if temperature is None else f"{temperature:g}"
            return self._ha_reply(
                _pick(
                    lang,
                    f"שלחתי את הבקשה אל {name}, אך הטמפרטורה המוגדרת היא "
                    f"{shown}°C ולא {expected_temp:g}°C. הפעולה לא אומתה.",
                    f"I sent the request to {name}, but its target is {shown}°C, "
                    f"not {expected_temp:g}°C. The action is not confirmed.",
                ),
                "mismatch",
                results,
            )
        tried = _pick(lang, *phrases["try"])
        return self._ha_reply(
            _pick(
                lang,
                f"ניסיתי {tried} {name}, אך לאחר בדיקה חוזרת "
                f"המכשיר עדיין במצב {state}. הפעולה לא הצליחה.",
                f"I tried to {tried} {name}, but on re-check it is still "
                f"'{state}'. The action did not succeed.",
            ),
            "mismatch",
            results,
        )

    def _ha_failure(self, write: ToolResult, name: str, lang: str) -> AgentResult:
        content = str(write.content or "").lower()
        if "timed out" in content or "timeout" in content:
            return self._ha_reply(
                _pick(
                    lang,
                    f"הפעולה על {name} לא הסתיימה בזמן ולא אומתה. בדוק את המכשיר.",
                    f"The action on {name} timed out and is not confirmed. "
                    "Please check the device.",
                ),
                "timeout",
                [write],
            )
        if "נדחתה" in str(write.content) or "governance" in content:
            reason = str(write.content).split(":", 1)[-1].strip()
            shown = reason if re.search(r"[א-ת]", reason) else ""
            return self._ha_reply(
                _pick(
                    lang,
                    f"הפעולה על {name} נדחתה על־ידי מדיניות הבטיחות. {shown}".strip(),
                    f"The action on {name} was blocked by the safety policy.",
                ),
                "denied",
                [write],
            )
        return self._ha_reply(
            _pick(
                lang,
                f"לא הצלחתי לבצע את הפעולה על {name}.",
                f"I couldn't perform the action on {name}.",
            ),
            "failed",
            [write],
        )

    def _ha_unverified(
        self, name: str, lang: str, results: list[ToolResult]
    ) -> AgentResult:
        return self._ha_reply(
            _pick(
                lang,
                "לא הצלחתי לאמת שהפעולה בוצעה.",
                f"I sent the request to {name} but couldn't confirm it worked.",
            ),
            "unverified",
            results,
        )

    def _ha_verified(
        self,
        entity_id: str,
        service: str,
        temperature: Optional[float],
        name: str,
        lang: str,
        results: list[ToolResult],
    ) -> AgentResult:
        if service == "set_temperature" and temperature is not None:
            text = _pick(
                lang,
                f"קבעתי את {name} על {temperature:g}°C.",
                f"Set {name} to {temperature:g}°C.",
            )
        elif service == "turn_on":
            domain = entity_id.split(".", 1)[0]
            verb = (
                "הפעלתי" if domain in {"climate", "media_player", "fan"} else "הדלקתי"
            )
            text = _pick(lang, f"{verb} את {name}.", f"Turned on {name}.")
        else:
            text = _pick(lang, f"כיביתי את {name}.", f"Turned off {name}.")
        return self._ha_reply(text, "verified", results, entity_id=entity_id)

    # ------------------------------------------------------------------
    # Command handlers
    # ------------------------------------------------------------------

    def _ha_switch(
        self,
        cmd: HomeCommand,
        alias: Optional[tuple[str, str, str]],
        hint: Optional[tuple[tuple[str, ...], str, str]],
        context: Optional[AgentContext],
    ) -> Optional[AgentResult]:
        entity, early = self._ha_resolve(cmd, alias, hint)
        if early is not None:
            return early
        if entity is None:
            return None
        want_on = cmd.kind == "on"
        phrases = (
            {"label": ("הדלקה", "turning on"), "try": ("להדליק את", "turn on")}
            if want_on
            else {"label": ("כיבוי", "turning off"), "try": ("לכבות את", "turn off")}
        )
        return self._ha_write_and_verify(
            entity,
            service="turn_on" if want_on else "turn_off",
            data=None,
            phrases=phrases,
            context=context,
            lang=cmd.lang,
        )

    def _ha_set_temperature(
        self,
        cmd: HomeCommand,
        alias: Optional[tuple[str, str, str]],
        context: Optional[AgentContext],
    ) -> AgentResult:
        lang = cmd.lang
        low, high = f"{AC_MIN_TEMP_C:g}", f"{AC_MAX_TEMP_C:g}"
        if cmd.temperature is None:
            return self._ha_reply(
                _pick(
                    lang,
                    f"לאיזו טמפרטורה לקבוע את המזגן? (טווח מותר {low}–{high}°C)",
                    f"What temperature should I set? (allowed {low}–{high}°C)",
                ),
                "clarify",
            )
        if not AC_MIN_TEMP_C <= cmd.temperature <= AC_MAX_TEMP_C:
            return self._ha_reply(
                _pick(
                    lang,
                    f"{cmd.temperature:g}°C מחוץ לטווח המותר ({low}–{high}°C). "
                    "לא שיניתי את המזגן.",
                    f"{cmd.temperature:g}°C is outside the allowed range "
                    f"({low}–{high}°C). I did not change the AC.",
                ),
                "out_of_range",
            )
        hint = (("climate",), "מזגן", "air conditioner")
        entity, early = self._ha_resolve(
            HomeCommand("set_temperature", cmd.text, lang, cmd.entity_id),
            alias,
            hint,
        )
        if early is not None:
            return early
        if entity is None:
            return self._ha_reply(
                _pick(lang, "לא נמצא מזגן מתאים.", "I couldn't find a matching AC."),
                "not_found",
            )
        shown = f"{cmd.temperature:g}"
        return self._ha_write_and_verify(
            entity,
            service="set_temperature",
            data={"temperature": cmd.temperature},
            phrases={
                "label": (f"שינוי טמפרטורה ל-{shown}°C", f"setting to {shown}°C"),
                "try": (f"לקבוע ל-{shown}°C את", f"set to {shown}°C"),
            },
            context=context,
            lang=lang,
        )

    def _ha_turn_off_everything(
        self,
        cmd: HomeCommand,
        context: Optional[AgentContext],
    ) -> AgentResult:
        from openjarvis.smart_home.policy import (
            filter_homeassistant_appliances,
            is_active_homeassistant_state,
        )

        lang = cmd.lang
        if self._ha_tool("ha_search") is None:
            return self._ha_reply(
                _pick(
                    lang,
                    "לא הצלחתי לאתר מכשירים לכיבוי כרגע.",
                    "I couldn't look up devices to turn off right now.",
                ),
                "unavailable",
            )
        entities: list[dict] = []
        failed = False
        failed_domains: list[str] = []
        for domain in ("light", "switch", "climate", "media_player", "fan"):
            found, _res, bad = self._ha_search(domain)
            failed = failed or bad
            if bad:
                failed_domains.append(domain)
            entities += found
        active: list[dict] = []
        seen: set[str] = set()
        for item in filter_homeassistant_appliances(entities):
            entity_id = str(item.get("entity_id") or "").strip()
            if (
                entity_id
                and entity_id not in seen
                and is_active_homeassistant_state(item.get("state"))
            ):
                seen.add(entity_id)
                active.append(item)
        if not active:
            if failed:
                return self._ha_reply(
                    _pick(
                        lang,
                        "לא הצלחתי לאמת את מצב המכשירים כרגע.",
                        "I couldn't check the devices right now.",
                    ),
                    "unavailable",
                )
            return self._ha_reply(
                _pick(
                    lang,
                    "לא נמצא מכשיר פעיל לכיבוי.",
                    "No active device to turn off.",
                ),
                "already",
            )

        done: list[str] = []
        waiting: list[str] = []
        failures: list[str] = []
        skipped: list[str] = []
        first_approval = ""
        results: list[ToolResult] = []
        deadline = time.monotonic() + _OFF_ALL_BUDGET_SECONDS
        for item in active:
            name = str(item.get("friendly_name") or item.get("entity_id"))
            if time.monotonic() >= deadline:
                # Each device is verified with a settle delay; never let a long
                # list run past the message time budget.
                skipped.append(name)
                continue
            outcome = self._ha_write_and_verify(
                item,
                service="turn_off",
                data=None,
                phrases={
                    "label": ("כיבוי", "turning off"),
                    "try": ("לכבות את", "turn off"),
                },
                context=context,
                lang=lang,
            )
            results += outcome.tool_results
            status = outcome.metadata.get("ha_outcome")
            if status == "verified":
                done.append(name)
            elif status == "pending_approval":
                waiting.append(name)
                first_approval = first_approval or str(outcome.metadata["action_id"])
            else:
                failures.append(name)

        if done and not failures and not waiting and not skipped and not failed_domains:
            return self._ha_reply(
                _pick(
                    lang,
                    f"כיביתי את כל המכשירים הפעילים: {'، '.join(done)}.",
                    f"Turned off all active devices: {', '.join(done)}.",
                ),
                "verified",
                results,
            )
        parts_he: list[str] = []
        parts_en: list[str] = []
        if done:
            parts_he.append(f"כיביתי את {'، '.join(done)}")
            parts_en.append(f"Turned off {', '.join(done)}")
        if waiting:
            parts_he.append(
                f"{'، '.join(waiting)} ממתינים לאישור שלך "
                f"(/approve {first_approval} או /pending)"
            )
            parts_en.append(
                f"{', '.join(waiting)} wait for your approval "
                f"(/approve {first_approval} or /pending)"
            )
        if failures:
            parts_he.append(f"לא אומתה הפעולה על {'، '.join(failures)}")
            parts_en.append(f"couldn't confirm {', '.join(failures)}")
        if skipped:
            parts_he.append(
                f"לא הספקתי לטפל ב-{'، '.join(skipped)} (מגבלת זמן) — שלח שוב"
            )
            parts_en.append(
                f"ran out of time before {', '.join(skipped)} — please send it again"
            )
        if failed_domains:
            # Never claim "all devices" for a house that could not be fully read.
            parts_he.append(
                "לא הצלחתי לבדוק: "
                + "، ".join(_DOMAIN_LABELS[d][0] for d in failed_domains)
            )
            parts_en.append(
                "couldn't check: "
                + ", ".join(_DOMAIN_LABELS[d][1] for d in failed_domains)
            )
        if waiting and not failures and not skipped and not failed_domains:
            status = "pending_approval"
        else:
            status = "partial" if done else "failed"
        return self._ha_reply(
            _pick(lang, ", ".join(parts_he) + ".", "; ".join(parts_en) + "."),
            status,
            results,
        )
