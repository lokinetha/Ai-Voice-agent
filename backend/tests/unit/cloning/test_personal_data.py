"""Unit tests for the removal of personal data from transcripts and blueprints."""

from __future__ import annotations

import time

import pytest
from cloning.domain.personal_data import redact, remove_names, without_placeholders


@pytest.mark.parametrize(
    "number",
    [
        "9848022338",
        "+91 98480 22338",
        "+91-98480-22338",
        "98480-22338",
        "(040) 2345 6789",
        "040.2345.6789",
        "9 8 4 8 0 2 2 3 3 8",
        "9, 8, 4, 8, 0, 2, 2, 3, 3, 8",
        "nine eight four eight zero double two double three eight",
        "Nine, eight, four, eight, zero, two, two",
        "తొమ్మిది ఎనిమిది నాలుగు ఎనిమిది సున్నా రెండు రెండు మూడు",
        "౯౮౪౮౦౨౨౩౩౮",
        "2345 6789 0123",
    ],
)
def test_phone_numbers(number):
    assert redact(f"My number is {number}.") == "My number is [phone number]."
    assert redact(f"నా నంబర్ {number} అండి") == "నా నంబర్ [phone number] అండి"


@pytest.mark.parametrize(
    "number", ["4111111111111111", "4111 1111 1111 1111", "4111-1111-1111-1111 12 26"]
)
def test_card_numbers(number):
    assert redact(f"It is {number}, thanks") == "It is [card number], thanks"


@pytest.mark.parametrize(
    "address",
    ["ravi@example.com", "ravi.k+x@mail.example.co.in", "ravi at gmail dot com", "Ravi99 at gmail.com"],
)
def test_email_addresses(address):
    assert redact(f"Write to {address} please") == "Write to [email address] please"


def test_numbers_used_as_labels():
    assert redact("[12/10/25, 10:30] +91 98480 22338: Hi") == "[12/10/25, 10:30] [phone number]: Hi"
    assert redact("Ph.no.9848022338") == "Ph.no.[phone number]"


@pytest.mark.parametrize(
    "text",
    [
        "A cleaning is 800 rupees, a crown 12,500 and an implant Rs. 1,50,000.",
        "Plans cost 10000-15000 rupees, or 1500 2000 2500 for the small ones.",
        "We open at 9.30 and close at 18.00 on 12-10-2025, 13-10-2025.",
        "2025-10-12 10:30:45 Agent: hello",
        "One or two visits, three at most. Four weeks later we call.",
        "Look at sunrise.com or ask at the desk.",
        "ధర 1,200 రూపాయలు, రెండు రోజులు పడుతుంది",
        "Your order 20251012 is ready",
    ],
)
def test_ordinary_text_is_untouched(text):
    assert redact(text) == text


@pytest.mark.parametrize("unit", ["9", "a", "9 ", "a.", "one ", "a at ", "9,", "@", "a@", "("])
def test_time_does_not_explode(unit):
    started = time.perf_counter()
    redact(unit * (400_000 // len(unit)))
    assert time.perf_counter() - started < 3


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("I am Ravi Kumar, Ravi's brother", "I am [customer], [customer]'s brother"),
        ("RAVI and Ravindra", "RAVI and Ravindra"),
        ("సురేష్ గారు, సురేష్‌కి, రవికి", "[customer] గారు, [customer]‌కి, [customer]కి"),
        ("Yes sir, the customer", "Yes sir, the customer"),
    ],
)
def test_names(text, expected):
    names = ["Ravi", "Kumar", "సురేష్", "రవి", "sir", "Customer", "", "K", "the"]
    assert remove_names(text, names) == expected


@pytest.mark.parametrize(
    ("sentence", "expected"),
    [
        ("Thank you, [customer].", "Thank you."),
        ("[customer], your number [phone number] is noted.", "your number is noted."),
        ("Thank you.", "Thank you."),
    ],
)
def test_placeholders_are_not_spoken(sentence, expected):
    assert without_placeholders(sentence) == expected
