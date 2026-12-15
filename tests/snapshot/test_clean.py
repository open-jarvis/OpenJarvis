import pytest

from openjarvis.security.taint import auto_detect_taint
from openjarvis.snapshot.clean import clean_text, sender_label

HOSTILE = [
    "Order 3125551234 has shipped",
    "Call me at +1 (415) 555-0132",
    "Card 4111 1111 1111 1111 declined",
    "SSN 123-45-6789 needed",
    "password: hunter2hunter2 inside",
    "Reply to bob@example.com today",
    "token=abcdefghijklmnop",
    "key sk_abcdefghijklmnopqrstuvwxyz",
]


@pytest.mark.parametrize("text", HOSTILE)
def test_cleaned_text_never_taints(text):
    assert not auto_detect_taint(clean_text(text)).labels


def test_masks_numbers_and_addresses():
    assert clean_text("Order 3125551234 has shipped") == "Order #### has shipped"
    assert (
        clean_text("Reply to bob@example.com today")
        == "Reply to someone at example.com today"
    )


def test_keeps_dates_and_short_numbers():
    assert clean_text("Meeting 2026-12-15 room 42") == "Meeting 2026-12-15 room 42"


def test_cuts_long_text():
    out = clean_text("x" * 300)
    assert len(out) == 100 and out.endswith("…")


def test_sender_label():
    assert sender_label('"Anna Smith" <anna@example.com>') == "Anna Smith"
    assert sender_label("noreply@amazon.com") == "someone at amazon.com"
    assert sender_label("bob@x.org <bob@x.org>") == "someone at x.org"
    assert sender_label("") == "unknown sender"
