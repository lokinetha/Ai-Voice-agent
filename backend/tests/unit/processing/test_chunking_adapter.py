"""Unit tests for ChunkingAdapter."""

from __future__ import annotations

import asyncio
import random
import unicodedata

import pytest
from processing.domain.value_objects.chunking_strategy import ChunkingStrategy
from processing.infrastructure.adapters.chunking_adapter import ChunkingAdapter

TELUGU = (
    "మా కంపెనీ హైదరాబాద్‌లో ఉంది. కొనుగోలు చేసిన ఏడు రోజుల్లో పూర్తి డబ్బు వాపసు ఇస్తాము. "
    "శిక్షణ మూడు నెలలు ఉంటుంది. తరగతులు ఆన్‌లైన్‌లో జరుగుతాయి. "
)


def chunk(text: str, size: int, overlap: int = 0) -> list[str]:
    strategy = ChunkingStrategy(chunk_size=size, chunk_overlap=overlap)
    return asyncio.run(ChunkingAdapter().chunk_text(text, strategy))


def test_short_and_empty_text():
    assert chunk("  Hello world.  ", 100) == ["Hello world."]
    assert chunk(" \n ", 100) == []


def test_prefers_paragraphs_then_sentences_then_words():
    assert chunk("One two three.\n\nFour five six seven", 25) == [
        "One two three.",
        "Four five six seven",
    ]
    assert chunk("Is it so? Yes it is! We agree on that.", 24) == [
        "Is it so? Yes it is!",
        "We agree on that.",
    ]
    assert chunk("alpha beta gamma delta", 11) == ["alpha beta", "gamma delta"]


def test_word_ending_exactly_at_the_limit_is_kept():
    assert chunk("alpha beta gamma", 10) == ["alpha beta", "gamma"]


@pytest.mark.parametrize(
    "text",
    [
        " ".join(f"Rule {i} says that fox{i} may jump{i} twice." for i in range(40)),
        " ".join(f"నియమం {i} ప్రకారం విద్యార్థి{i} ఫీజు{i} చెల్లించాలి." for i in range(40)),
    ],
    ids=["english", "telugu"],
)
@pytest.mark.parametrize(("size", "overlap"), [(100, 0), (100, 20), (60, 30), (500, 50)])
def test_chunks_hold_whole_words_and_lose_nothing(text, size, overlap):
    chunks = chunk(text, size, overlap)
    words = text.split()
    assert all(len(c) <= size for c in chunks)
    position = 0
    for c in chunks:
        part = c.split()
        # An overlapping chunk starts at most `overlap` characters before the previous end.
        start = next(
            i for i in range(position, -1, -1) if words[i : i + len(part)] == part
        )
        assert len(" ".join(words[start:position])) <= overlap
        position = start + len(part)
    assert position == len(words)


def test_overlap_repeats_the_end_of_the_previous_chunk():
    first, second = chunk("one two three four five six seven", 18, 8)[:2]
    assert second.split()[0] in first.split()


def test_telugu_sentences_stay_whole():
    chunks = chunk(TELUGU, 120)
    assert len(chunks) == 2
    assert all(c.endswith(".") for c in chunks)


def test_a_long_word_is_cut_between_visible_characters():
    word = "క్షేత్రస్థాయి" * 20
    pieces = chunk(word, 25)
    assert "".join(pieces) == word
    for piece in pieces:
        assert not unicodedata.category(piece[0]).startswith("M")
        assert piece[-1] != "\u0c4d"


def test_always_terminates_with_any_input():
    generator = random.Random(7)
    alphabet = "ab .\n\u0c15\u0c4d\u0c37\u0c3f\u200c!"
    for _ in range(300):
        text = "".join(generator.choices(alphabet, k=generator.randrange(200)))
        size = generator.randrange(1, 40)
        overlap = generator.randrange(size)
        chunks = chunk(text, size, overlap)
        assert all(0 < len(c) <= size for c in chunks)
        if overlap == 0:
            assert "".join("".join(chunks).split()) == "".join(text.split())


def test_large_text_is_fast():
    assert len(chunk("Some words in a sentence. " * 80_000, 500, 50)) > 4000
