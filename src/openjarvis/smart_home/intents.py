"""Deterministic Hebrew/English parsing of Home Assistant command requests.

Pure functions only: no I/O and no model calls. The parser decides *what the
user asked for* (on/off/temperature, negation, question vs. request); target
resolution against live Home Assistant data happens in the agent.

The router runs before the model and issues Home Assistant writes, so every
rule errs towards *not* acting. A message becomes a command only when it is a
plain imperative; questions, negation ("don't", "אל"), time/duration/condition
expressions ("in 5 minutes", "מחר", "if ...") and statements never do.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Optional

_HE = r"א-ת"
_APOSTROPHES = str.maketrans(
    dict.fromkeys("\u2018\u2019\u201b\u00b4`\u02bc\u2032\uff07\u05f3", "'")
)
_DASHES = str.maketrans(
    dict.fromkeys("\u05be\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-")
)


def normalize_text(text: object) -> str:
    """Canonical lower-cased form that every regex in this module runs on.

    Phone keyboards send typographic punctuation (``don’t`` with U+2019) and
    chat clients may add invisible bidi/zero-width marks; neither may change
    what a command means. Apostrophes and dashes become ASCII, NFKC folds
    compatibility forms (full-width letters, no-break spaces), format
    characters are dropped, Hebrew niqqud/cantillation marks are removed and
    whitespace is collapsed.
    """
    value = str(text or "").translate(_APOSTROPHES).translate(_DASHES)
    value = unicodedata.normalize("NFKC", value)
    chars: list[str] = []
    for char in value:
        category = unicodedata.category(char)
        if category == "Cf" or (category == "Mn" and "\u0591" <= char <= "\u05c7"):
            continue
        chars.append(" " if category in {"Cc", "Zs", "Zl", "Zp"} else char)
    return re.sub(r"\s+", " ", "".join(chars)).strip().lower()


_ENTITY_RE = re.compile(
    r"\b(?:light|switch|climate|fan|media_player|cover|scene|lock|"
    r"alarm_control_panel)\.[a-z0-9_]+\b",
    re.IGNORECASE,
)
_ON_HE = (
    "הדלק",
    "תדליק",
    "תדליקי",
    "להדליק",
    "הפעל",
    "תפעיל",
    "תפעילי",
    "להפעיל",
    # plural / feminine imperatives
    "תדליקו",
    "הדליקו",
    "הדליקי",
    "תפעילו",
    "הפעילו",
    "הפעילי",
)
_OFF_HE = ("כבה", "תכבה", "תכבי", "כבי", "לכבות", "כבו", "תכבו")
_SET_HE = (
    "תעלה",
    "תעלי",
    "העלה",
    "תוריד",
    "תורידי",
    "הורד",
    "קבע",
    "תשנה",
    "תכוון",
    "הגדר",
    "תשים",
    "שים",
    "תגדיר",
    # Infinitives, so "אפשר להוריד את המזגן ל-22?" still reads as a request.
    "להעלות",
    "להוריד",
    "לקבוע",
    "לשנות",
    "להגדיר",
    "לשים",
    "לכוון",
)
_SET_EN = r"set|change|make|adjust|raise|lower|put|turn\s+(?:it\s+)?(?:up|down)"
def _alternation(words: tuple[str, ...]) -> str:
    return "|".join(re.escape(word) for word in sorted(words, key=len, reverse=True))


_PLEASE = rf"(?:\bplease\b|(?<![{_HE}])בבקשה(?![{_HE}]))"
_EN_DEVICE_VERB = r"(?:turn|switch|set|make|put|shut|power|raise|lower|change|adjust)\b"
_HE_DEVICE_VERB = rf"[וש]?(?:{_alternation(_ON_HE + _OFF_HE + _SET_HE)})(?![{_HE}])"
_DEVICE_VERB = rf"(?:{_EN_DEVICE_VERB}|{_HE_DEVICE_VERB})"
_REQUEST_FRAME = (
    r"(?:(?:can|could|would|will)\s+you(?:\s+please)?"
    r"|do\s+me\s+a\s+(?:favou?r|solid)(?:\s+and)?"
    rf"|(?:תוכל|תוכלי|תוכלו|אפשר|תעשה\s+לי\s+טובה|תעשי\s+לי\s+טובה)(?![{_HE}])"
    rf"|(?:אתה|את|אתם|אתן)\s+יכול(?:ה|ים|ות)?(?![{_HE}]))"
)
# A polite frame only makes a request when a device verb follows it directly:
# "can you turn on the light?" / "אפשר להדליק את האור?" are commands, while
# "אפשר לדעת איך לכבות את האור?" and "should I turn it off? please advise" are not.
_POLITE_FRAME = re.compile(
    rf"^\s*(?:{_PLEASE}[,\s]+)?{_REQUEST_FRAME}[,\s]+(?:{_PLEASE}[,\s]+)?{_DEVICE_VERB}",
    re.IGNORECASE,
)
_STARTS_WITH_VERB = re.compile(
    rf"^\s*(?:{_PLEASE}[,\s]+)?{_DEVICE_VERB}",
    re.IGNORECASE,
)
_PLEASE_EDGE = re.compile(rf"^\s*{_PLEASE}|{_PLEASE}[\s.!?]*$", re.IGNORECASE)
_ENDS_WITH_QUESTION = re.compile(r"\?[\s!.?]*$")
_QUESTION_START = re.compile(
    rf"^\s*(?:האם|מה|איך|למה|מדוע|מתי|איפה|היכן|כמה|איזה|איזו|מי|מיהו|מהו|מהי"
    rf"|אפשר\s+(?:לדעת|לשאול|להסביר))(?![{_HE}])"
    r"|^\s*(?:is|are|was|were|am|does|do(?!\s+not\b)|did|has|have|had|what|why|how|"
    r"when|where|which|who|whom|whose|would|could|should|can|may|might|will|shall)\b",
    re.IGNORECASE,
)
# Questions about state, history or identity are ordinary chat; only questions
# about *doing* something ("should I turn it off?") are answered by the router.
_INFO_QUESTION = re.compile(
    rf"^\s*(?:מה|למה|מדוע|מי|מיהו|מהו|מהי|איפה|היכן|כמה|איזה|איזו)(?![{_HE}])"
    r"|^\s*(?:what|why|who|whom|whose|which|where|did|was|were|has|have|had|"
    r"how\s+(?:long|much|many|often|come|far|old))\b",
    re.IGNORECASE,
)
# A leading greeting or the assistant's name is not part of the sentence:
# "hey jarvis should I turn off the AC" is still a question.
_GREETING = re.compile(
    r"^\s*(?:(?:hey|hi|hello|okay|ok|yo|jarvis|good\s+(?:night|morning|evening)|"
    r"היי|שלום|אהלן|ג'רוויס|ג'ארוויס|גרוויס|בוקר\s+טוב|ערב\s+טוב|לילה\s+טוב)"
    rf"(?![{_HE}a-z])[\s,.!:;-]*)+",
    re.IGNORECASE,
)
# Proposals and hypotheticals ("should I turn off the Xbox?", "what if I turn
# off the AC") are never commands, whatever the object is.
_DECISION_QUESTION = re.compile(
    r"^\s*(?:should|shall|may|can|could|do|am)\s+(?:i|we)\b"
    r"|^\s*what\s+(?:if|would\s+happen|happens\s+if)\b"
    r"|^\s*is\s+it\s+(?:ok|okay|fine|safe|possible|better|worth)\b"
    rf"|^\s*(?:האם|כדאי|מה\s+אם|מה\s+יקרה\s+אם)(?![{_HE}])",
    re.IGNORECASE,
)
# The same openers when they sit shortly before the verb ("so should I turn off").
_OPENER_BEFORE_VERB = re.compile(
    r"\b(?<!\bhow\s)(?:should|shall|may|might|can|could|do|does|am)\s+(?:i|we)\b"
    r"|\bis\s+it\s+(?:ok|okay|fine|safe|possible|better|worth)\b|\bwhat\s+if\b"
    rf"|(?<![{_HE}])(?:האם|כדאי)(?![{_HE}])",
    re.IGNORECASE,
)
# "לא צריך" is covered by "לא" ("שלא" too); "אין צורך" and the English forms
# (incl. n't contractions: "the TV won't turn on") need their own.
_NEGATORS = re.compile(
    rf"(?<![{_HE}])ש?(?:אל|לא|בלי|אסור|ללא)(?![{_HE}])"
    rf"|(?<![{_HE}])אי\s+אפשר(?![{_HE}])"
    rf"|(?<![{_HE}])אין\s+(?:צורך|לכבות|להדליק|להפעיל)(?![{_HE}])"
    r"|\b(?:don'?t|doesn'?t|didn'?t|isn'?t|aren'?t|wasn'?t|weren'?t|hasn'?t|"
    r"haven'?t|hadn'?t|wouldn'?t|couldn'?t|shouldn'?t|mustn'?t|needn'?t|can'?t|"
    r"won'?t|cannot|(?:do|does|did|is|are|was|were|has|have|had|would|could|"
    r"should|must|need|can|will)\s+not|never|no\s+need|not\s+to|without|stop)\b",
    re.IGNORECASE,
)
# A negation can also come AFTER the request: "תכבה את האור לא עכשיו".
_TRAILING_NEGATION = re.compile(
    rf"(?<![{_HE}])לא\s+(?:עכשיו|כרגע|היום|בינתיים)(?![{_HE}])"
    rf"|(?<![{_HE}])(?:עזוב|תעזוב|עזבי|שכח|תשכח)(?![{_HE}])"
    r"|\b(?:never\s*mind|forget\s+(?:it|that)|cancel\s+that|on\s+second\s+thought|"
    r"not\s+(?:now|yet|today|right\s+now))\b",
    re.IGNORECASE,
)
# Reported speech is somebody else's request, not the user's.
_REPORTED = re.compile(
    r"\b(?:he|she|they|someone|somebody|everyone|mom|dad|mum)\s+"
    r"(?:said|says|told|tells|asked|asks|wants?|wanted)\b"
    r"|\b(?:told|tells|asked|asks)\s+me\s+to\b"
    rf"|(?<![{_HE}])(?:אמר|אמרה|אמרו|ביקש|ביקשה|ביקשו|סיפר|סיפרה)(?![{_HE}])",
    re.IGNORECASE,
)
# "Turn everything off" is only ever accepted as the *whole message* (optionally
# wrapped in a polite frame/suffix). Anything longer ("remind me to turn off
# everything", "מחר תכבה הכל", "היה כיבוי כללי אתמול") is not an immediate request.
_ALL_HE = r"(?:הכל|כל\s+(?:ה)?(?:מכשירים|מכשיר|בית))"
_OFF_ALL_BODY = (
    r"(?:(?:תעשה|תעשי|בצע|בצעי|תבצע|תבצעי)\s+)?כיבוי\s+כללי"
    rf"|(?:ת?כב(?:ה|י|ו)|לכבות)\s+(?:את\s+)?{_ALL_HE}(?:\s+בבית)?"
    r"|(?:turn|switch|shut|power)\s+(?:off|down)\s+(?:all|everything)"
    r"(?:\s+(?:the\s+)?(?:devices|appliances))?"
    r"(?:\s+(?:in|around)\s+(?:the\s+)?(?:house|home))?"
    r"|(?:turn|switch|shut|power)\s+(?:everything|all(?:\s+(?:the\s+)?"
    r"(?:devices|appliances))?)\s+(?:off|down)"
)
_OFF_ALL_COMMAND = re.compile(
    rf"^\s*(?:{_PLEASE}[,\s]+)?(?:{_REQUEST_FRAME}[,\s]+(?:{_PLEASE}[,\s]+)?)?"
    rf"(?:{_OFF_ALL_BODY})"
    rf"(?:[,\s]+(?:{_PLEASE}|now|right\s+now|עכשיו|תודה|thanks|thank\s+you))*"
    r"[\s.!?,]*$",
    re.IGNORECASE,
)
# The noun phrase alone carries no verb, so it needs its own detector for
# negation/time checks ("היה כיבוי כללי אתמול" must not shut the house down).
_GENERAL_OFF_NOUN = re.compile(rf"(?<![{_HE}])כיבוי\s+כללי(?![{_HE}])")
_ALL_WORDS = re.compile(
    r"\b(?:everything|all\s+(?:the\s+)?(?:devices|appliances))\b"
    rf"|(?<![{_HE}])(?:הכל|כל\s+(?:ה)?(?:מכשירים|בית))(?![{_HE}])",
    re.IGNORECASE,
)
# Open/close/lock verbs are not executed by the router, but "don't open the
# door" or "close the garage tomorrow" must not reach a model with write tools.
# The verb only counts next to a door/gate/window/blind noun ("the store is
# open" and "העסק סגור" are ordinary chat).
_COVER_NOUN_EN = (
    r"(?:doors?|gates?|garage|windows?|blinds?|shutters?|curtains?|locks?|deadbolts?)"
)
_COVER_EN = re.compile(
    r"\b(?:open|close|shut|lock|unlock)\s+(?:(?:the|my|our)\s+)?(?:\w+\s+){0,2}?"
    rf"{_COVER_NOUN_EN}\b",
    re.IGNORECASE,
)
_COVER_VERBS_HE = (
    "פתח",
    "תפתח",
    "פתחי",
    "תפתחי",
    "תפתחו",
    "לפתוח",
    "סגור",
    "תסגור",
    "סגרי",
    "תסגרי",
    "תסגרו",
    "לסגור",
    "נעל",
    "תנעל",
    "נעלי",
    "תנעלי",
    "לנעול",
)
_COVER_HE = re.compile(
    rf"(?<![{_HE}])[וש]?(?:{_alternation(_COVER_VERBS_HE)})(?![{_HE}])"
    rf"(?:\s+[{_HE}]+){{0,2}}?\s+(?:את\s+)?[הולבמ]{{0,2}}"
    r"(?:דלת|דלתות|שער|שערים|חלון|חלונות|תריס|תריסים|וילון|וילונות|מנעול|מנעולים"
    rf"|מוסך)(?![{_HE}])"
)
# Scheduling, reminders, durations and conditions are not immediate commands.
_NUM_EN = (
    r"(?:\d+(?:[.,]\d+)?|an?|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|fifteen|twenty|thirty|forty|fifty|sixty|half(?:\s+an?)?|"
    r"(?:a\s+)?(?:few|couple(?:\s+of)?)|several)"
)
_UNIT_EN = r"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|h|days?|weeks?)"
_DURATION_EN = re.compile(rf"(?<![\w.,:]){_NUM_EN}\s*-?\s*{_UNIT_EN}\b", re.IGNORECASE)
_NUM_HE = (
    r"(?:\d+(?:[.,]\d+)?|אחד|אחת|שני|שתי|שניים|שתיים|שלוש|שלושה|ארבע|ארבעה|חמש|"
    r"חמישה|שש|שישה|שבע|שבעה|שמונה|תשע|תשעה|עשר|עשרה|עשרים|שלושים|ארבעים|חמישים|"
    r"שישים|חצי|רבע|כמה|מספר)"
)
_UNIT_HE = r"(?:דקה|דקות|שעה|שעות|שנייה|שניה|שניות|יום|ימים|שבוע|שבועות|דק['׳]?)"
_DURATION_HE = re.compile(
    rf"(?<![{_HE}\d.,:])(?:[בלמו]-?)?{_NUM_HE}\s*-?\s*{_UNIT_HE}(?![{_HE}])"
    rf"|(?<![{_HE}])(?:[בלמ]-?)?(?:שעתיים|דקתיים|יומיים|שבועיים)(?![{_HE}])"
    rf"|(?<![{_HE}])(?:בעוד|עוד|למשך|במשך)\s+(?:{_UNIT_HE}|רגע|מעט|קצת)(?![{_HE}])"
)
_CLOCK = re.compile(
    r"(?<![\d.,:])\d{1,2}:\d{2}(?!\d)"
    r"|(?<![\d.,:])\d{1,2}\s*(?:am|pm|a\.m\.|p\.m\.)(?![a-z])"
    r"|\bo'?clock\b",
    re.IGNORECASE,
)
_HOURS_EN = r"(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
_HOURS_HE = (
    r"(?:אחת\s+עשרה|שתים\s+עשרה|אחת|שתיים|שתים|שלוש|ארבע|חמש|שש|שבע|שמונה|תשע|עשרה?)"
)
_DEFERRED_EN = re.compile(
    r"\b(?:remind(?:er|ers)?|schedul(?:e|ed|ing)|timer|tomorrow|tonight|later|"
    r"shortly|eventually|afterwards?|before|after|until|till|when|whenever|while|"
    r"unless|daily|nightly|weekly|hourly|always|usually|yesterday|earlier|"
    r"overnight)\b"
    # "at once" and "as soon as possible" mean *now*; "every light" is a scope.
    r"|\bsoon\b(?!\s+as\s+possible)|(?<!\bat\s)\bonce\b"
    r"|\bevery\s+(?:day|night|morning|evening|afternoon|hour|minute|week|weekend|"
    r"month|year|time|other|\d+|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b"
    r"|\bif\b(?!\s+(?:you\s+can|possible))"
    r"|\b(?:next|this)\s+(?:week|month|year|weekend|time|morning|afternoon|evening)\b"
    r"|\bin\s+the\s+(?:morning|evening|afternoon|night)\b"
    r"|\bat\s+(?:night|noon|midnight|dawn|dusk|sunrise|sunset)\b"
    r"|\bon\s+(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day|weekdays|weekends)\b"
    r"|\b(?:in|within)\s+(?:a\s+)?(?:bit|while|moment|few|couple|next)\b"
    r"|\bfor\s+(?:a\s+(?:while|bit)|the\s+(?:night|next|day|rest))\b"
    r"|\bby\s+(?:\d|noon|midnight|tonight|tomorrow|morning|evening)"
    rf"|\b(?:at|by|until|till)\s+{_HOURS_EN}\b(?!\s+of\b)",
    re.IGNORECASE,
)
_DEFERRED_HE = re.compile(
    rf"(?<![{_HE}])ו?(?:תזכיר|תזכירי|תזכרו|תזכורת|להזכיר|תזמן|תזמני|לתזמן|תזמון|"
    r"טיימר|מחר|מחרתיים|שלשום|אתמול|אמש|הערב|הבוקר|הצהריים|הצהרים|בבוקר|"
    r"בצהריים|בצהרים|בערב|בלילה|בלילות|בקרוב|בהמשך|בעוד|אחרי|לפני|למשך|במשך|תמיד|"
    r"ביום|בשבת|בימי|אחר\s+כך|אחרכך|מאוחר\s+יותר|עוד\s+(?:רגע|מעט|קצת)|"
    r"לשעה|לדקה|לשעתיים|"
    r"בשבוע\s+הבא|בחודש\s+הבא|לפנות\s+בוקר|אחר\s+הצהריים|אחרי\s+הצהריים|אחה.?צ|"
    rf"(?:מדי|בכל|כל)\s+(?:יום|בוקר|ערב|לילה|שבוע|שעה|פעם|\d+))(?![{_HE}\d])"
    # "הלילה" is tonight, but "מנורת הלילה" is a night lamp.
    rf"|(?<![{_HE}])(?<!מנורת\s)(?<!תאורת\s)(?<!נורת\s)הלילה(?![{_HE}])"
    rf"|(?<![{_HE}])ב(?:שעה\s+)?{_HOURS_HE}(?![{_HE}])"
    rf"|(?<![{_HE}])כש(?=[{_HE}])|(?<![{_HE}])כאשר(?![{_HE}])"
    rf"|(?<![{_HE}])אם(?![{_HE}])(?!\s+אפשר)"
    rf"|(?<![{_HE}])(?:אלא\s+אם|בתנאי|במקרה\s+ש|כל\s+עוד|ברגע\s+ש"
    r"|עד\s+(?:ש|מחר|הערב|הלילה|הבוקר|\d))"
)
# "at 10" / "ב-10" is a time of day, except as the temperature of a set command
# ("put the AC at 24", "תשים את המזגן ב-24").
_BARE_TIME = re.compile(
    r"\b(?:at|by|until|till)\s+\d{1,2}(?::\d{2})?(?![\d:.])(?!\s*(?:degrees?|°|º))"
    rf"|(?<![{_HE}])(?:ב|בשעה|עד)-?\s*\d{{1,2}}(?::\d{{2}})?(?![\d:.])"
    r"(?!\s*(?:מעלות|מעלה|°|º|צלזיוס))",
    re.IGNORECASE,
)
_TEMP_WITH_PREPOSITION = re.compile(
    rf"(?:(?<![{_HE}])(?:על|ל-?)|\b(?:to|at)\b)\s*\d{{1,2}}(?:[.,]\d)?(?!\d)",
    re.IGNORECASE,
)
# "23 מעלות" / "23 degrees" is a temperature even without "to"/"על".
_TEMP_WITH_UNIT = re.compile(
    r"(?<![\d.,:])\d{1,2}(?:[.,]\d)?\s*(?:°|º|מעלות|מעלה|degrees?|celsius|צלזיוס)",
    re.IGNORECASE,
)
_CLIMATE_NOUN = re.compile(
    rf"(?<![{_HE}a-z])[הבלוש]{{0,2}}(?:מזגן|מזגנים|מיזוג|תרמוסטט)(?![{_HE}])"
    r"|\b(?:ac|a/c|air\s*con(?:ditioner|ditioning)?|thermostat|climate|heater)\b",
    re.IGNORECASE,
)
_TEMPERATURE = re.compile(r"(?<![\d.,])(\d{1,2})(?:[.,](\d))?(?![\d])")


@dataclass(frozen=True)
class HomeCommand:
    """What the user asked for. ``kind`` is one of the values below."""

    kind: str  # on | off | off_all | set_temperature | negated | ambiguous | deferred
    text: str
    lang: str
    entity_id: str = ""
    temperature: Optional[float] = None
    # Earlier message that "it"/"אותו" resolved to. Never part of ``text``, so
    # words from it cannot be mistaken for something the user just said.
    subject: str = ""

    @property
    def context_text(self) -> str:
        """The user's words plus the message a pronoun referred to."""
        return f"{self.text} {self.subject}".strip()


def detect_language(text: str) -> str:
    """Language of the latest user message: ``he`` if it contains Hebrew."""
    return "he" if re.search(rf"[{_HE}]", str(text or "")) else "en"


def _verb_pattern(words: tuple[str, ...]) -> re.Pattern[str]:
    joined = "|".join(re.escape(word) for word in words)
    return re.compile(rf"(?<![{_HE}])[וש]?(?:{joined})(?![{_HE}])")


_ON_HE_RE = _verb_pattern(_ON_HE)
_OFF_HE_RE = _verb_pattern(_OFF_HE)
_SET_HE_RE = _verb_pattern(_SET_HE)
# "switch" and "power" are also nouns ("the switch is off", "the switch on the
# left"): they only count as verbs when no determiner introduces them and no
# auxiliary follows.
_AUX = (
    r"(?:is|are|was|were|isn't|aren't|wasn't|weren't|has|have|had|does|do|doesn't|"
    r"did|didn't|will|would|should|can|could)"
)
_SWITCH_VERB = (
    r"(?<!\bthe\s)(?<!\ba\s)(?<!\bmy\s)(?<!\bour\s)(?<!\bthis\s)(?<!\bthat\s)"
    rf"switch(?!\s+{_AUX}\b)"
)
_POWER_VERB = rf"power(?!\s+{_AUX}\b)"
_ON_EN_RE = re.compile(
    rf"\b(?:turn|{_SWITCH_VERB}|{_POWER_VERB})\s+(?:the\s+|my\s+)?(?:\w+\s+){{0,3}}?on\b"
    rf"|\bturn\s+on\b|\b{_SWITCH_VERB}\s+on\b|\benable\b",
    re.IGNORECASE,
)
_OFF_EN_RE = re.compile(
    rf"\b(?:turn|{_SWITCH_VERB}|{_POWER_VERB}|shut)\s+(?:the\s+|my\s+)?"
    r"(?:\w+\s+){0,3}?off\b"
    r"|\bshut\s+down\b|\bdisable\b",
    re.IGNORECASE,
)


def _blank_en_verbs(text: str) -> str:
    """``text`` with the English on/off verb words blanked out.

    Lets a noun that shares its spelling with a verb ("switch") count as a
    device only when it really is one: "switch it off" names no device.
    """
    chars = list(text)
    for pattern in (_ON_EN_RE, _OFF_EN_RE):
        for match in pattern.finditer(text):
            words = match.group(0).split()
            for start, end in (
                (match.start(), match.start() + len(words[0])),
                (match.end() - len(words[-1]), match.end()),
            ):
                chars[start:end] = " " * (end - start)
    return "".join(chars)
_SET_EN_RE = re.compile(rf"\b(?:{_SET_EN})\b", re.IGNORECASE)


def _first(pattern: re.Pattern[str], text: str) -> Optional[re.Match[str]]:
    return pattern.search(text)


_MAKE_HE = re.compile(
    rf"(?<![{_HE}])[וש]?(?:תעשה|תעשי|עשה|עשי)(?![{_HE}])(?!\s+לי\s+טובה)"
)


def _mask_times(text: str) -> str:
    """``text`` with durations and clock times blanked out (never temperatures)."""
    return _CLOCK.sub(" ", _DURATION_HE.sub(" ", _DURATION_EN.sub(" ", text)))


def parse_temperature(text: str) -> Optional[float]:
    """First plausible temperature number in the text, if any.

    A number followed by a time unit ("20 דקות", "30 minutes") is a duration
    and a clock time ("22:00", "10pm") is a time of day; neither is a
    temperature.
    """
    for match in _TEMPERATURE.finditer(_mask_times(normalize_text(text))):
        whole, frac = match.group(1), match.group(2)
        value = float(f"{whole}.{frac}") if frac else float(whole)
        if value >= 10:
            return value
    return None


def strip_greeting(text: str) -> str:
    """Normalised ``text`` without a leading greeting or the assistant's name."""
    lowered = normalize_text(text)
    return _GREETING.sub("", lowered, count=1) or lowered


def _is_polite_request(text: str) -> bool:
    """"can you turn on the light?" / "turn it off please?" are requests."""
    if _POLITE_FRAME.search(text):
        return True
    return bool(_STARTS_WITH_VERB.search(text) and _PLEASE_EDGE.search(text))


def _is_question(text: str) -> bool:
    asks = bool(_QUESTION_START.search(text) or _ENDS_WITH_QUESTION.search(text))
    return asks and not _is_polite_request(text)


def _is_deferred(text: str, plain_set_temperature: bool) -> bool:
    """Any time, duration, schedule or condition expression."""
    if (
        _DEFERRED_EN.search(text)
        or _DEFERRED_HE.search(text)
        or _DURATION_EN.search(text)
        or _DURATION_HE.search(text)
        or _CLOCK.search(text)
    ):
        return True
    if plain_set_temperature:
        # "set the AC to 24 at 10": a second number is a time, not a temperature.
        return len(_TEMPERATURE.findall(_ENTITY_RE.sub(" ", text))) > 1
    return bool(_BARE_TIME.search(text))


def _is_negated(text: str, verb_start: int) -> bool:
    """A negator in the same sentence, shortly before the verb."""
    window = text[max(0, verb_start - 40) : verb_start]
    return bool(_NEGATORS.search(re.split(r"[.!?;]", window)[-1]))


def _off_he(text: str) -> Optional[re.Match[str]]:
    """Hebrew off-verb. A bare "כבה"/"כבו" is also the past tense ("האור כבה"),
    so it only counts as a command when it opens the sentence or directly
    precedes "את"."""
    for match in _OFF_HE_RE.finditer(text):
        if match.group(0).lstrip("וש") not in {"כבה", "כבו"}:
            return match
        before = re.sub(
            _PLEASE, " ", _GREETING.sub("", text[: match.start()]), flags=re.I
        )
        if not before.strip(" ,.!") or re.match(r"\s*את(?![א-ת])", text[match.end() :]):
            return match
    return None


@dataclass(frozen=True)
class _Signals:
    """Everything the parser notices in one message (``text`` is normalised)."""

    text: str
    lang: str
    entity_id: str
    on: Optional[re.Match[str]]
    off: Optional[re.Match[str]]
    set_verb: Optional[re.Match[str]]
    cover: Optional[re.Match[str]]
    general: Optional[re.Match[str]]
    temperature: Optional[float]
    sets_temperature: bool
    question: bool
    decision: bool
    negated: bool
    deferred: bool
    off_all: bool

    @property
    def has_action(self) -> bool:
        """Whether the message talks about turning/setting/opening a device."""
        return bool(
            self.on or self.off or self.cover or self.general or self.sets_temperature
        )


def _analyse(text: str) -> Optional[_Signals]:
    lowered = normalize_text(text)
    if not lowered:
        return None
    # Greeting/name prefixes ("hey jarvis", "ג'רוויס,") are not part of the sentence.
    core = _GREETING.sub("", lowered, count=1)
    entity = _ENTITY_RE.search(lowered)
    on = _first(_ON_HE_RE, lowered) or _first(_ON_EN_RE, lowered)
    off = _off_he(lowered) or _first(_OFF_EN_RE, lowered)
    cover = _first(_COVER_EN, lowered) or _first(_COVER_HE, lowered)
    general = _first(_GENERAL_OFF_NOUN, lowered)
    climate = _first(_CLIMATE_NOUN, lowered)
    set_verb = None
    if climate is not None:
        set_verb = (
            _first(_SET_HE_RE, lowered)
            or _first(_MAKE_HE, lowered)
            or _first(_SET_EN_RE, lowered)
        )
    masked = _mask_times(lowered)
    sets_temperature = climate is not None and (
        set_verb is not None
        or _TEMP_WITH_PREPOSITION.search(masked) is not None
        or _TEMP_WITH_UNIT.search(masked) is not None
    )
    anchors = [m.start() for m in (on, off, set_verb, cover, general) if m is not None]
    if sets_temperature and not anchors and climate is not None:
        anchors.append(climate.start())
    first = min(anchors) if anchors else 0
    opener = _OPENER_BEFORE_VERB.search(lowered[max(0, first - 30) : first])
    polite = _is_polite_request(core)
    return _Signals(
        text=lowered,
        lang=detect_language(lowered),
        entity_id=entity.group(0) if entity else "",
        on=on,
        off=off,
        set_verb=set_verb,
        cover=cover,
        general=general,
        temperature=parse_temperature(lowered) if climate is not None else None,
        sets_temperature=sets_temperature,
        question=_is_question(core) or (opener is not None and not polite),
        decision=bool(_DECISION_QUESTION.search(core)) or opener is not None,
        negated=(
            any(_is_negated(lowered, start) for start in anchors)
            or _TRAILING_NEGATION.search(lowered) is not None
            or _REPORTED.search(lowered) is not None
        ),
        deferred=_is_deferred(lowered, sets_temperature and off is None),
        off_all=_OFF_ALL_COMMAND.match(core) is not None,
    )


def parse_home_command(text: str) -> Optional[HomeCommand]:
    """Parse a device command; ``None`` when the text is not one.

    Questions ("is the light on?", "מה דולק?", "should I turn it off?") are not
    commands. Polite requests ("can you turn on the light?", "אפשר להדליק את
    האור?") are. A negated request ("don't turn it off", "אין צורך לכבות") yields
    ``kind="negated"`` and a request with any time, duration, schedule or
    condition ("in 5 minutes", "עוד 5 דקות", "tonight", "if ...") yields
    ``kind="deferred"``, so the caller can state that nothing was done instead of
    guessing. "Turn everything off" is ``off_all`` only as a whole-message
    imperative.
    """
    sig = _analyse(text)
    if sig is None or not sig.has_action or sig.question:
        return None
    raw = str(text or "").strip()
    if sig.negated:
        return HomeCommand("negated", raw, sig.lang)
    if sig.deferred:
        return HomeCommand("deferred", raw, sig.lang)
    if sig.off_all:
        return HomeCommand("off_all", raw, sig.lang)
    if sig.sets_temperature and sig.off is None:
        return HomeCommand(
            "set_temperature",
            raw,
            sig.lang,
            entity_id=sig.entity_id,
            temperature=sig.temperature,
        )
    if sig.on and sig.off:
        return HomeCommand("ambiguous", raw, sig.lang)
    verb = sig.on or sig.off
    if verb is None:
        return None
    return HomeCommand(
        "on" if sig.on else "off",
        raw,
        sig.lang,
        entity_id=sig.entity_id,
    )


def is_device_action_question(text: str) -> bool:
    """A question about *doing* something to a household device.

    "Should I turn off the garage light?" and "איך לכבות את האור?" are not
    commands, but a model with write tools might still act on them, so the
    router answers them itself. Questions about state, history or identity
    ("is the light on?", "who turned it off?") are ordinary chat: ``False``.
    """
    sig = _analyse(text)
    if sig is None or not sig.question:
        return False
    if _INFO_QUESTION.search(_GREETING.sub("", sig.text, count=1)) and not sig.decision:
        return False
    if not (sig.on or sig.off or sig.cover or sig.general or sig.set_verb):
        return False
    if sig.decision:
        # "should I turn off the Xbox?" / "what if I turn off the AC": a proposal
        # or a hypothetical is never a command, whatever the object is.
        return True
    return bool(
        sig.entity_id
        or sig.cover
        or sig.general
        or _ALL_WORDS.search(sig.text)
        or resolve_alias(sig.text)
        or domain_hint(sig.text)
    )


# (device noun markers, domains to search, Hebrew label, English label)
_DOMAIN_NOUNS: tuple[tuple[tuple[str, ...], tuple[str, ...], str, str], ...] = (
    (
        ("טלוויזיה", "טלויזיה", "טלוויזיות", "tv", "television"),
        ("media_player",),
        "טלוויזיה",
        "TV",
    ),
    (
        ("מזגן", "מזגנים", "מיזוג", "תרמוסטט", "ac", "air conditioner", "aircon"),
        ("climate",),
        "מזגן",
        "air conditioner",
    ),
    (("מאוורר", "מאורר", "fan"), ("fan",), "מאוורר", "fan"),
    (
        (
            "אור",
            "אורות",
            "תאורה",
            "נורה",
            "מנורה",
            "לד",
            "light",
            "lights",
            "lamp",
            "led",
        ),
        ("light", "switch"),
        "אור",
        "light",
    ),
    (
        ("מפסק", "מתג", "שקע", "switch", "socket", "plug"),
        ("switch",),
        "מפסק",
        "switch",
    ),
)


def _word_pattern(word: str) -> str:
    if re.search(rf"[{_HE}]", word):
        return rf"(?<![{_HE}a-z0-9])[הוולבמשכ]{{0,2}}{re.escape(word)}(?![{_HE}a-z0-9])"
    return rf"(?<![{_HE}a-z0-9]){re.escape(word)}(?![{_HE}a-z0-9])"


def _word_present(text: str, word: str) -> bool:
    return bool(re.search(_word_pattern(word), text))


def domain_hint(text: str) -> Optional[tuple[tuple[str, ...], str, str]]:
    """Domains and labels for the first device noun mentioned in ``text``."""
    lowered = _blank_en_verbs(normalize_text(text))
    for nouns, domains, label_he, label_en in _DOMAIN_NOUNS:
        if any(_word_present(lowered, noun) for noun in nouns):
            return domains, label_he, label_en
    return None


# Known household devices (phrase groups: one phrase from every group must
# appear). Kept here so every route resolves the same names to the same
# exact entity ids.
_ALIASES: tuple[tuple[tuple[tuple[str, ...], ...], str, str, str], ...] = (
    (
        (("מעל הדלת", "ליד הדלת", "אור בדלת"),),
        "switch.mtbkh_channel_1_switch",
        "האור מעל הדלת",
        "the door light",
    ),
    (
        (("פס",), ("מטבח",)),
        "switch.mtbkh_channel_3_switch",
        "פס הלד במטבח",
        "the kitchen LED strip",
    ),
    (
        (
            (
                "מעל האי",
                "מעל אי",
                "תאורת האי",
                "תאורת אי",
                "תאורה באי",
                "אור באי",
                "האור באי",
                "תאורה של האי",
                "האור של האי",
            ),
        ),
        "switch.mtbkh_channel_2_switch",
        "התאורה מעל האי",
        "the island light",
    ),
    (
        (("גוף תאורה עגול",),),
        "switch.slvn_channel_2_switch",
        "גוף התאורה העגול בסלון",
        "the round living-room light",
    ),
    (
        (("פס",), ("סלון",)),
        "switch.slvn_channel_1_switch",
        "פס הלד בסלון",
        "the living-room LED strip",
    ),
    (
        (("מזנון",), ("פס", "לד")),
        "switch.smart_plug_socket",
        "פס לד מזנון",
        "the sideboard LED strip",
    ),
    (
        (("מוסך", "garage"), ("אור", "תאורה", "נורה", "light", "lamp")),
        "light.khnyvn_garage_light",
        "האור במוסך",
        "the garage light",
    ),
    (
        (("מזגן", "ac", "air conditioner"), ("סלון", "living room")),
        "climate.midea_3",
        "מזגן הסלון",
        "the living-room AC",
    ),
    ((("מזגן",), ("דורון",)), "climate.midea_0", "מזגן דורון", "Doron's AC"),
    ((("מזגן",), ("ממד",)), "climate.midea_1", "מזגן הממ״ד", "the safe-room AC"),
    ((("מזגן",), ("אמא",)), "climate.midea_2", "מזגן אמא", "Mom's AC"),
)


def _phrase_pattern(phrase: str) -> str:
    return re.escape(phrase) if " " in phrase else _word_pattern(phrase)


def _phrase_present(text: str, phrase: str) -> bool:
    return phrase in text if " " in phrase else _word_present(text, phrase)


def resolve_all_aliases(text: str) -> list[tuple[str, str, str]]:
    """Every known device phrase in ``text`` (distinct entities, table order)."""
    lowered = normalize_text(text)
    found: list[tuple[str, str, str]] = []
    for groups, entity_id, name_he, name_en in _ALIASES:
        if all(
            any(_phrase_present(lowered, phrase) for phrase in group)
            for group in groups
        ) and entity_id not in {item[0] for item in found}:
            found.append((entity_id, name_he, name_en))
    return found


def resolve_alias(text: str) -> Optional[tuple[str, str, str]]:
    """``(entity_id, hebrew_name, english_name)`` for a known device phrase."""
    found = resolve_all_aliases(text)
    return found[0] if found else None


# Domains the router can switch; other entity ids (lock, cover, ...) are
# devices it knows nothing about.
_CONTROLLED_DOMAINS = frozenset({"light", "switch", "climate", "fan", "media_player"})


def device_mentions(text: str) -> set[str]:
    """Distinct devices/kinds of device a message talks about.

    Known household names and explicit entity ids count once each; a generic
    device noun ("the TV") counts once per kind unless a known name of the same
    domain already covers it. Used to decide whether "it"/"אותו" has a single
    unambiguous referent and whether a command names more than one device.
    """
    lowered = normalize_text(text)
    aliases = resolve_all_aliases(lowered)
    mentions = {entity_id for entity_id, _he, _en in aliases}
    covered = {entity_id.split(".", 1)[0] for entity_id, _he, _en in aliases}
    for found in _ENTITY_RE.findall(lowered):
        domain = found.split(".", 1)[0]
        if domain in _CONTROLLED_DOMAINS:
            mentions.add(found)
            covered.add(domain)
    nouns_text = _blank_en_verbs(lowered)  # "switch off the TV" names no switch
    for nouns, domains, *_rest in _DOMAIN_NOUNS:
        if not any(_word_present(nouns_text, noun) for noun in nouns):
            continue
        if covered & set(domains):
            continue
        mentions.add("kind:" + domains[0])
    return mentions


def alias_words(entity_id: str) -> frozenset[str]:
    """Every word of the phrases that name a known household device."""
    words: set[str] = set()
    for groups, alias_id, _he, _en in _ALIASES:
        if alias_id == entity_id:
            for group in groups:
                for phrase in group:
                    words.update(phrase.split())
    return frozenset(words)


# Devices a household message can be about that the router does not switch.
# "it" after a message about one of these has no referent the router can act on.
_OTHER_DEVICE_NOUNS = (
    "camera",
    "cameras",
    "doorbell",
    "door",
    "doors",
    "gate",
    "garage door",
    "window",
    "windows",
    "lock",
    "locks",
    "blind",
    "blinds",
    "shutter",
    "shutters",
    "curtain",
    "curtains",
    "alarm",
    "siren",
    "sensor",
    "sensors",
    "detector",
    "oven",
    "stove",
    "cooktop",
    "kettle",
    "boiler",
    "dishwasher",
    "washer",
    "washing machine",
    "dryer",
    "fridge",
    "refrigerator",
    "freezer",
    "vacuum",
    "speaker",
    "router",
    "printer",
    "computer",
    "laptop",
    "device",
    "devices",
    "appliance",
    "appliances",
    "מצלמה",
    "מצלמות",
    "פעמון",
    "דלת",
    "דלתות",
    "שער",
    "חלון",
    "חלונות",
    "מנעול",
    "מנעולים",
    "תריס",
    "תריסים",
    "וילון",
    "וילונות",
    "אזעקה",
    "צופר",
    "חיישן",
    "חיישנים",
    "גלאי",
    "תנור",
    "כיריים",
    "קומקום",
    "דוד",
    "בוילר",
    "מדיח",
    "מכונת כביסה",
    "מייבש",
    "מקרר",
    "מקפיא",
    "שואב",
    "רמקול",
    "נתב",
    "מדפסת",
    "מחשב",
    "מכשיר",
    "מכשירים",
)


def other_device_mentions(text: str) -> set[str]:
    """Devices named in ``text`` that the router cannot control.

    A camera, a door lock, the oven, an explicit ``lock.front_door``. Words that
    belong to a known household name ("האור מעל הדלת") do not count.
    """
    lowered = normalize_text(text)
    for groups, _entity_id, _he, _en in _ALIASES:
        if all(
            any(_phrase_present(lowered, phrase) for phrase in group)
            for group in groups
        ):
            for phrase in (p for group in groups for p in group):
                lowered = re.sub(_phrase_pattern(phrase), " ", lowered)
    found = {
        f"other:{noun}" for noun in _OTHER_DEVICE_NOUNS if _word_present(lowered, noun)
    }
    for entity in _ENTITY_RE.findall(lowered):
        if entity.split(".", 1)[0] not in _CONTROLLED_DOMAINS:
            found.add(f"other:{entity}")
    return found
