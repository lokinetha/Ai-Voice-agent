"""Unit tests for preparing agent text for speech."""

from __future__ import annotations

import random

import pytest
from voice.domain.services.speech_text import (
    SentenceSplitter,
    clean_for_speech,
    is_telugu_text,
    speech_language,
)


@pytest.mark.parametrize(
    ("text", "spoken"),
    [
        ("Plain text stays, as it is.", "Plain text stays, as it is."),
        ("**Bold**, *italic*, __under__ and `code`", "Bold, italic, under and code"),
        ("snake_case and 2 * 3 stay", "snake_case and 2  3 stay".replace("  ", " ")),
        ("# Title\n- first\n- second", "Title. first. second"),
        ("1. One\n2. Two", "1. One. 2. Two"),
        ("Visit https://www.example.com/a/b?c=d now", "Visit www.example.com now"),
        ("[Our shop](https://example.com) is open", "Our shop is open"),
        ("Great! 🎉👍🏽", "Great!"),
        ("Line one\n\nLine two!\nLine three", "Line one. Line two! Line three"),
        ("a<br>b", "a b"),
        ("Plan A | Plan B → Plan C", "Plan A, Plan B, Plan C"),
        ("3 < 5 and 7 > 6", "3 < 5 and 7 > 6"),
        ("వెబ్‌సైట్ చూడండి", "వెబ్‌సైట్ చూడండి"),
        ("ధర **₹999** మాత్రమే।", "ధర ₹999 మాత్రమే।"),
        ("...", ""),
        ("🙂", ""),
        ("", ""),
    ],
)
def test_cleaning(text, spoken):
    assert clean_for_speech(text) == spoken


def test_language_follows_the_script():
    assert is_telugu_text("ok నమస్కారం")
    assert not is_telugu_text("Hello नमस्ते")
    assert speech_language("మీ order", "en-IN") == "te-IN"
    assert speech_language("Hello", "te-IN") == "en-IN"
    assert speech_language("12:30", "te-IN") == "te-IN"


@pytest.mark.parametrize(
    ("text", "sentences"),
    [
        ("Hello Ravi! How are you? Fine.", ["Hello Ravi! ", "How are you? ", "Fine."]),
        ("It costs Rs. 499.50 today. Okay?", ["It costs Rs. 499.50 today. ", "Okay?"]),
        ("Dr. Rao and Mr. K. Reddy agree. Yes.", ["Dr. Rao and Mr. K. Reddy agree. ", "Yes."]),
        ("నమస్కారం। ఎలా ఉన్నారు? బాగున్నాను.", ["నమస్కారం। ", "ఎలా ఉన్నారు? ", "బాగున్నాను."]),
        ("नमस्ते।आप कैसे हैं॥", ["नमस्ते।", "आप कैसे हैं॥"]),
        ("Options:\n1. Tea\n2. Coffee", ["Options:\n", "1. Tea\n", "2. Coffee"]),
        ('He said "Stop!" Then left.', ['He said "Stop!" ', "Then left."]),
        ("Wait... what?", ["Wait... ", "what?"]),
        ("ధర రూ. 999 మాత్రమే. సరేనా?", ["ధర రూ. 999 మాత్రమే. ", "సరేనా?"]),
    ],
)
def test_sentences(text, sentences):
    splitter = SentenceSplitter()
    assert splitter.push(text) + splitter.flush() == sentences


def test_result_does_not_depend_on_how_the_text_arrives():
    text = "Hello Dr. Rao! It is Rs. 4.50. మీ order వచ్చింది। Is that\nall? " * 5
    whole = SentenceSplitter()
    # A danda ends a sentence at once, so the space after it may arrive with the next one.
    expected = [sentence.strip() for sentence in whole.push(text) + whole.flush()]
    chance = random.Random(7)
    for _ in range(50):
        splitter, pieces, position = SentenceSplitter(), [], 0
        while position < len(text):
            step = chance.randint(1, 9)
            pieces += splitter.push(text[position : position + step])
            position += step
        pieces += splitter.flush()
        assert "".join(pieces) == text
        assert [piece.strip() for piece in pieces] == expected


def test_a_sentence_is_available_as_soon_as_it_is_complete():
    splitter = SentenceSplitter()
    assert splitter.push("Sure.") == []  # "Sure.5" is still possible
    assert splitter.push(" Let") == ["Sure. "]


def test_endless_sentences_are_cut_at_a_pause():
    text = "word, " * 100
    splitter = SentenceSplitter()
    pieces = splitter.push(text) + splitter.flush()
    assert "".join(pieces) == text
    assert max(map(len, pieces)) <= SentenceSplitter.MAX_LENGTH
    assert all(piece.endswith(", ") for piece in pieces)
    solid = SentenceSplitter()
    assert "".join(solid.push("x" * 1000) + solid.flush()) == "x" * 1000
