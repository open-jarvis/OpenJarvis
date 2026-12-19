"""Hebrew/English command parsing: requests vs questions, negation, ranges."""

from __future__ import annotations

import pytest

from openjarvis.smart_home import intents
from openjarvis.smart_home.intents import (
    domain_hint,
    parse_home_command,
    parse_temperature,
    resolve_alias,
)


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("כבה את האור בסלון", "off"),
        ("תדליק את הלד מתחת למזנון", "on"),
        ("turn off the kitchen light", "off"),
        ("Turn the light on", "on"),
        ("switch on the tv", "on"),
        ("can you turn on the light?", "on"),
        ("אפשר להדליק את האור?", "on"),
        ("אתה יכול להדליק את האור?", "on"),
        ("תעלה את המזגן ל-24", "set_temperature"),
        ("set the AC to 22 degrees", "set_temperature"),
        ("המזגן על 25", "set_temperature"),
        ("כיבוי כללי", "off_all"),
        ("turn off everything", "off_all"),
        ("כבה והדלק", "ambiguous"),
        ("אל תכבה את האור", "negated"),
        ("don't turn off the AC", "negated"),
    ],
)
def test_command_kinds(text, kind) -> None:
    assert parse_home_command(text).kind == kind


@pytest.mark.parametrize(
    "text",
    [
        "is the light on?",
        "מה דולק?",
        "האם המזגן דולק?",
        "מה מצב האור?",
        "what time is it",
        "hello",
        "How are you?",
    ],
)
def test_questions_and_chat_are_not_commands(text) -> None:
    assert parse_home_command(text) is None


def test_language_follows_the_message() -> None:
    assert parse_home_command("תכבה את האור").lang == "he"
    assert parse_home_command("turn off the light").lang == "en"


def test_temperature_is_extracted() -> None:
    assert parse_home_command("תוריד את מזגן סלון ל 17").temperature == 17.0
    assert parse_home_command("set the AC to 23.5").temperature == 23.5
    assert parse_home_command("תעלה את המזגן").temperature is None


def test_explicit_entity_id_is_captured() -> None:
    cmd = parse_home_command("הדלק light.khnyvn_garage_light")
    assert cmd.entity_id == "light.khnyvn_garage_light"


def test_aliases_and_domain_hints() -> None:
    assert resolve_alias("תכבה את האור מעל הדלת")[0] == "switch.mtbkh_channel_1_switch"
    assert resolve_alias("turn on the garage light")[0] == "light.khnyvn_garage_light"
    assert resolve_alias("מזגן סלון ל 24")[0] == "climate.midea_3"
    assert resolve_alias("תדליק לי נר") is None
    assert domain_hint("כבה את הטלוויזיה")[0] == ("media_player",)
    assert domain_hint("כבה את המזגן")[0] == ("climate",)


@pytest.mark.parametrize(
    "text",
    [
        "how do I turn off the light",
        "מי כבה את האור",
        "המזגן בן 20 שנה",
        "would you say I should turn off the AC",
        "should I turn off the light",
        "never turn off the Xbox",
    ],
)
def test_statements_and_questions_never_become_device_actions(text) -> None:
    cmd = parse_home_command(text)
    assert cmd is None or cmd.kind == "negated"


@pytest.mark.parametrize(
    "text",
    [
        "תזכיר לי לכבות את האור",
        "turn off the light in 10 minutes",
        "if it is above 28 turn the AC on",
        "כבה את האור מחר בבוקר",
        "turn off the light after the movie",
    ],
)
def test_scheduled_or_conditional_requests_are_deferred(text) -> None:
    assert parse_home_command(text).kind == "deferred"


@pytest.mark.parametrize(
    "text",
    [
        "כבה את כל האורות",
        "turn off all the lights",
        "turn off all the lights in the living room",
    ],
)
def test_scoped_all_is_not_a_house_wide_shutdown(text) -> None:
    assert parse_home_command(text).kind != "off_all"


def test_explicit_house_wide_shutdown_still_works() -> None:
    assert parse_home_command("כבה את הכל").kind == "off_all"
    assert parse_home_command("please turn off everything").kind == "off_all"


# --- H1: "turn everything off" is only ever a whole-message imperative --------


@pytest.mark.parametrize(
    "text",
    [
        "remind me to turn off everything",
        "מחר תכבה הכל",
        "if I'm not home by 10 turn off everything",
        "היה כיבוי כללי אתמול",
        "turn off everything at 10pm",
        "turn off everything when I leave",
        "אל תכבה הכל",
        "don't turn off everything",
        "כיבוי כללי מחר",
    ],
)
def test_house_wide_shutdown_lookalikes_are_never_off_all(text) -> None:
    cmd = parse_home_command(text)
    assert cmd is not None
    assert cmd.kind in {"deferred", "negated"}


@pytest.mark.parametrize(
    "text",
    [
        "כבה הכל",
        "תכבה הכל",
        "תכבה את הכל",
        "תכבה את כל הבית",
        "כיבוי כללי",
        "כיבוי כללי בבקשה",
        "turn off everything",
        "turn everything off",
        "turn off all devices",
        "please turn off everything",
        "can you turn off everything?",
        "אפשר לכבות הכל?",
    ],
)
def test_whole_message_house_wide_shutdown_is_accepted(text) -> None:
    assert parse_home_command(text).kind == "off_all"


@pytest.mark.parametrize(
    "text",
    [
        "turn off everything in the kitchen",
        "תכבה הכל, אני יוצא",
        "I want you to turn off everything",
    ],
)
def test_longer_sentences_around_everything_are_not_off_all(text) -> None:
    cmd = parse_home_command(text)
    assert cmd is None or cmd.kind != "off_all"


# --- H2: typographic punctuation, invisible marks and more negators ---------


@pytest.mark.parametrize(
    "apostrophe", ["\u2019", "\u2018", "\u00b4", "`", "\u02bc", "\u2032", "'"]
)
def test_smart_punctuation_does_not_hide_a_negation(apostrophe) -> None:
    cmd = parse_home_command(f"Don{apostrophe}t turn off the garage light")
    assert cmd.kind == "negated"


@pytest.mark.parametrize(
    "text",
    [
        "\u200fDon\u2019t turn off the light",
        "Don\u2019t\u200b turn off the light",
        "Do\u200bn't turn off the light",
        "don't\u00a0turn off the light",
        "\uff24\uff4f\uff4e\u2019t turn off the light",
        "אל\u200f תכבה את האור",
        "  DON’T   TURN   OFF  THE  LIGHT  ",
    ],
)
def test_invisible_marks_and_width_variants_do_not_hide_a_negation(text) -> None:
    assert parse_home_command(text).kind == "negated"


def test_normalize_text_folds_typography_and_invisible_marks() -> None:
    assert intents.normalize_text("  Don\u2019t\u200f  TURN\u00a0off\n") == (
        "don't turn off"
    )
    assert intents.normalize_text("ל\u05be20 דקות") == "ל-20 דקות"
    assert intents.normalize_text(None) == ""


@pytest.mark.parametrize(
    "text",
    [
        "not to turn off the light",
        "please, not to turn off the garage light",
        "no need to turn off the light",
        "never turn off the garage light",
        "do not turn off the light",
        "you shouldn't turn off the light",
        "please do not, under any circumstances, turn off the garage light",
        "אין צורך לכבות את האור",
        "לא צריך לכבות את האור",
        "אל תכבה את האור",
        "אל תכבה את התנור",
        "אסור לכבות את האור",
    ],
)
def test_negators_in_both_languages(text) -> None:
    assert parse_home_command(text).kind == "negated"


# --- M1: any time/duration/schedule/condition is deferred, never a write ----


@pytest.mark.parametrize(
    "text",
    [
        "תכבה את האור במוסך עוד 5 דקות",
        "תכבה את האור במוסך עוד חמש דקות",
        "turn off the garage light in five minutes",
        "turn off the garage light in 5 min",
        "turn off the garage light in 5 mins",
        "turn off the garage light in an hour",
        "turn off the garage light in a few minutes",
        "turn off the garage light in half an hour",
        "turn off the garage light at 22:00",
        "turn off the garage light at 10pm",
        "turn off the garage light at 10 pm",
        "turn off the garage light at 10",
        "turn off the garage light tonight",
        "turn off the garage light tomorrow",
        "turn off the garage light later",
        "turn off the garage light after 5 minutes",
        "turn on the garage light for 20 minutes",
        "turn on the garage light for 2 hours",
        "turn on the garage light for an hour",
        "תכבה את האור במוסך עוד שעה",
        "תכבה את האור במוסך בעוד 10 דקות",
        "תכבה את האור במוסך ב-10 דקות",
        "תכבה את האור במוסך ב־22:00",
        "תכבה את האור במוסך בשעה 10",
        "תכבה את האור במוסך ב-10 בלילה",
        "תכבה את האור במוסך אחרי 5 דקות",
        "תדליק את האור במוסך הערב",
        "תדליק את האור במוסך הלילה",
        "תדליק את האור במוסך למשך שעה",
        "תדליק את האור במוסך ל-20 דקות",
        "תפעיל את המזגן ל-20 דקות",
        "turn on the AC for 20 minutes",
        "set the AC to 24 for 20 minutes",
        "turn off the AC at 10",
    ],
)
def test_any_time_duration_or_schedule_expression_is_deferred(text) -> None:
    assert parse_home_command(text).kind == "deferred"


def test_a_duration_is_never_a_temperature() -> None:
    assert parse_temperature("תפעיל את המזגן ל-20 דקות") is None
    assert parse_temperature("run the AC for 30 minutes") is None
    assert parse_temperature("turn on the AC at 10pm") is None
    assert parse_temperature("turn on the AC at 22:30") is None
    assert parse_temperature("set the AC to 24 for 20 minutes") == 24.0
    assert parse_temperature("תעלה את המזגן ל-24 למשך 20 דקות") == 24.0
    cmd = parse_home_command("תפעיל את המזגן ל-20 דקות")
    assert cmd.kind == "deferred"
    assert cmd.temperature is None


@pytest.mark.parametrize(
    ("text", "degrees"),
    [
        ("set the AC to 24", 24.0),
        ("תעשה את המזגן 23 מעלות", 23.0),
        ("set the AC to 22 degrees", 22.0),
        ("make the AC 23", 23.0),
        ("turn on the AC at 24", 24.0),
        ("תשים את המזגן ב-24", 24.0),
        ("תפעיל את המזגן על 25", 25.0),
        ("can you turn the AC down to 22?", 22.0),
    ],
)
def test_plain_temperature_commands_keep_working(text, degrees) -> None:
    cmd = parse_home_command(text)
    assert (cmd.kind, cmd.temperature) == ("set_temperature", degrees)


def test_a_negated_temperature_request_without_a_verb_is_not_executed() -> None:
    assert parse_home_command("אל תעשה את המזגן 23 מעלות").kind == "negated"


@pytest.mark.parametrize(
    "text",
    [
        "Should I turn off the garage light? please advise",
        "should I turn off the garage light",
        "do I need to turn off the garage light",
        "is it ok to turn off the garage light",
        "how do I turn off the light, please?",
        "can I turn off the light",
        "אפשר לדעת איך לכבות את האור?",
        "אפשר לדעת איך לכבות את האור",
        "איך לכבות את האור",
        "האם לכבות את האור",
        "למה לכבות את האור",
        "מתי לכבות את האור",
    ],
)
def test_questions_never_become_commands_even_with_please(text) -> None:
    assert parse_home_command(text) is None


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("can you turn on the light?", "on"),
        ("could you please turn off the TV", "off"),
        ("please turn off the light", "off"),
        ("turn off the light please?", "off"),
        ("אפשר להדליק את האור?", "on"),
        ("אתה יכול להדליק את האור?", "on"),
        ("תוכל לכבות את האור?", "off"),
        ("בבקשה תכבה את הטלוויזיה", "off"),
        ("אפשר להוריד את המזגן ל-22?", "set_temperature"),
    ],
)
def test_polite_requests_with_a_device_verb_are_commands(text, kind) -> None:
    assert parse_home_command(text).kind == kind


@pytest.mark.parametrize(
    "text",
    [
        "turn off the garage light",
        "תכבה את האור במוסך",
        "turn on the light now",
        "hey jarvis turn off the light",
        "turn off the light if you can",
        "תכבה את האור אם אפשר",
        "קר מדי תכבה את המזגן",
        "good morning, turn off the light",
        "בוקר טוב תדליק את האור",
    ],
)
def test_ordinary_commands_are_not_mistaken_for_deferred_or_negated(text) -> None:
    assert parse_home_command(text).kind in {"on", "off"}


# --- M3: router needs to know about actions it must not leave to the model ---


@pytest.mark.parametrize(
    "text",
    [
        "Should I turn off the garage light? please advise",
        "how do I turn off the light",
        "אפשר לדעת איך לכבות את האור?",
        "should I turn off everything?",
        "is it ok to turn off the AC?",
        "האם לכבות את הטלוויזיה?",
        "turn off the light?",
    ],
)
def test_questions_about_acting_on_a_device_are_recognised(text) -> None:
    assert intents.is_device_action_question(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "is the light on?",
        "מי כבה את האור",
        "האם האור כבה?",
        "did you turn off the garage light?",
        "what time is it",
        "how do I turn on dark mode in Chrome?",
        "how long should the AC run?",
        "hello",
        "turn off the garage light",
        "can you turn on the light?",
    ],
)
def test_state_history_and_chat_questions_are_not_intercepted(text) -> None:
    assert intents.is_device_action_question(text) is False


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("אל תפתח את הדלת", "negated"),
        ("don't open the garage door", "negated"),
        ("never lock the front door", "negated"),
        ("close the garage door tomorrow", "deferred"),
        ("תסגור את התריסים מחר", "deferred"),
    ],
)
def test_open_close_with_negation_or_time_is_held_back(text, kind) -> None:
    assert parse_home_command(text).kind == kind


@pytest.mark.parametrize(
    "text",
    [
        "open the garage door",
        "the store is open tomorrow",
        "העסק סגור מחר",
        "תפתח את הדלת",
        "is the door locked?",
    ],
)
def test_other_open_close_text_is_not_a_device_command_here(text) -> None:
    assert parse_home_command(text) is None


# --- M2: what the router knows about the devices a message names ------------


def test_device_mentions_count_explicit_entity_ids() -> None:
    mentions = intents.device_mentions("turned off light.khnyvn_garage_light")
    assert mentions == {"light.khnyvn_garage_light"}
    assert len(intents.device_mentions("turn off the TV and the AC")) == 2


def test_other_device_mentions_cover_devices_the_router_cannot_switch() -> None:
    camera = intents.other_device_mentions("the front door camera is recording")
    assert {"other:camera", "other:door"} <= camera
    assert "other:lock.front_door" in intents.other_device_mentions(
        "lock.front_door is locked"
    )
    assert intents.other_device_mentions("המצלמה בכניסה פועלת") == {"other:מצלמה"}


def test_words_inside_a_known_household_name_are_not_other_devices() -> None:
    assert intents.other_device_mentions("האור מעל הדלת דולק") == set()
    assert intents.other_device_mentions("turn off the garage light") == set()


# --- Review round 2 -----------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "he said turn off the garage light",
        "she told me to turn off the light",
        "mom told me to turn off the light",
        "הוא אמר לכבות את האור",
        "אמר שתכבה את האור",
    ],
)
def test_reported_speech_is_never_a_command(text) -> None:
    assert parse_home_command(text).kind == "negated"


def test_island_alias_needs_the_island_phrase() -> None:
    assert resolve_alias("אי אפשר לכבות את התאורה") is None
    assert parse_home_command("אי אפשר לכבות את התאורה").kind == "negated"
    island = "switch.mtbkh_channel_2_switch"
    assert resolve_alias("תכבה את התאורה מעל האי")[0] == island
    assert resolve_alias("תדליק את תאורת האי")[0] == island


@pytest.mark.parametrize(
    "text", ["the switch is off", "my switch is on", "the switch on the wall is broken"]
)
def test_switch_as_a_noun_is_not_a_command(text) -> None:
    assert parse_home_command(text) is None


def test_switch_as_a_verb_names_no_device() -> None:
    assert domain_hint("switch it off") is None
    assert domain_hint("switch it on") is None
    assert parse_home_command("switch it off").kind == "off"
    assert intents.device_mentions("switch off the garage light") == {
        "light.khnyvn_garage_light"
    }
    assert intents.device_mentions("switch off the TV") == {"kind:media_player"}
    assert domain_hint("turn off the light switch") is not None
    assert domain_hint("turn off the switch")[0] == ("switch",)


@pytest.mark.parametrize(
    "text",
    [
        "hey jarvis should I turn off the AC",
        "jarvis can I turn off the light",
        "hey jarvis, should I turn off the Xbox",
        "so should I turn off the AC",
        "ג'רוויס האם לכבות את המזגן",
    ],
)
def test_a_greeting_or_name_does_not_hide_a_question(text) -> None:
    assert parse_home_command(text) is None
    assert intents.is_device_action_question(text) is True


def test_a_greeting_before_a_command_is_ignored() -> None:
    assert parse_home_command("hey jarvis turn off the AC").kind == "off"
    assert intents.strip_greeting("Hey Jarvis, turn off the AC") == "turn off the ac"


@pytest.mark.parametrize(
    "text",
    [
        "שלא תכבה את האור במוסך",
        "make sure the living room AC doesn't turn off",
        "I can't turn off the AC",
        "the TV won't turn on",
        "you cannot turn off the light",
        "I couldn't turn off the light",
        "תכבה את האור במוסך לא עכשיו",
        "turn off the light, never mind",
        "turn off the light, forget it",
        "אַל תכבה את האור במוסך",
    ],
)
def test_negation_gaps_are_closed(text) -> None:
    assert parse_home_command(text).kind == "negated"


def test_normalize_text_strips_niqqud_and_cantillation() -> None:
    assert intents.normalize_text("אַל תַּכְבֶּה") == "אל תכבה"
    assert intents.normalize_text("ג\u05f3רוויס") == "ג'רוויס"


@pytest.mark.parametrize(
    "text",
    [
        "turn off the garage light at ten",
        "תכבה את האור במוסך בעשר",
        "תדליק את האור במוסך לשעה",
        "set the AC to 24 at 10",
        "set the AC to 24 at ten",
        "תעלה את המזגן ל-24 בשעה 10",
    ],
)
def test_spelled_and_bare_times_are_deferred(text) -> None:
    assert parse_home_command(text).kind == "deferred"


@pytest.mark.parametrize(
    "text", ["האור כבה", "המזגן כבה", "האורות כבו", "האור במוסך כבה"]
)
def test_hebrew_past_tense_is_a_statement_not_a_command(text) -> None:
    assert parse_home_command(text) is None


@pytest.mark.parametrize(
    "text", ["כבה את האור", "בבקשה כבה את האור", "כבו את האורות", "כבה", "תכבה אור"]
)
def test_hebrew_imperative_off_still_works(text) -> None:
    assert parse_home_command(text).kind == "off"


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("good night, turn off everything", "off_all"),
        ("ג'רוויס, כבה הכל", "off_all"),
        ("תדליק את מנורת הלילה", "on"),
        ("turn off every light", "off"),
        ("turn off the light at once", "off"),
        ("turn off the light as soon as possible", "off"),
        ("turn off the light every night", "deferred"),
        ("תדליק את האור הלילה", "deferred"),
        ("turn off the light as soon as I get home", "deferred"),
    ],
)
def test_over_blocking_and_false_deferrals_are_fixed(text, kind) -> None:
    assert parse_home_command(text).kind == kind


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("תכבו את האור", "off"),
        ("תדליקו את האור", "on"),
        ("אל תדליקו את האור", "negated"),
        ("אל תכבו את האור", "negated"),
    ],
)
def test_plural_imperatives_are_commands(text, kind) -> None:
    assert parse_home_command(text).kind == kind


@pytest.mark.parametrize(
    "text",
    [
        "should I turn off the Xbox?",
        "what if I turn off the AC",
        "should I turn it off?",
    ],
)
def test_proposals_and_hypotheticals_are_intercepted_whatever_the_object(text) -> None:
    assert parse_home_command(text) is None
    assert intents.is_device_action_question(text) is True


def test_how_to_questions_still_need_a_household_target() -> None:
    chrome = "how do I turn on dark mode in Chrome?"
    assert intents.is_device_action_question(chrome) is False
    assert intents.is_device_action_question("how do I turn off the light?") is True
