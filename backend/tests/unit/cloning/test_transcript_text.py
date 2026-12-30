"""Unit tests for decoding transcripts and recognising their language."""

from __future__ import annotations

import pytest
from cloning.domain.transcript_text import decode_text, is_mostly_telugu

TEXT = "Agent: నమస్కారం\nCustomer: Hello"


@pytest.mark.parametrize(
    "content",
    [
        TEXT.encode(),
        TEXT.encode("utf-8-sig"),
        TEXT.encode("utf-16"),
        b"\xfe\xff" + TEXT.encode("utf-16-be"),
        TEXT.replace("\n", "\r\n").encode(),
        TEXT.replace("\n", "\r").encode(),
        f"  \n{TEXT}\n\n".encode(),
    ],
)
def test_common_encodings_give_the_same_text(content):
    assert decode_text(content) == TEXT


def test_windows_encoding():
    assert decode_text("It’s €5 – café".encode("cp1252")) == "It’s €5 – café"


@pytest.mark.parametrize(
    "content",
    [b"\x00\x01\x02", b"MZ\x90\x00\x03", b"PK\x03\x04\x14", b"\x81\x8d", b"\xff\xfea", b"a\x00b\x00"],
)
def test_binary_content_is_refused(content):
    with pytest.raises(ValueError):
        decode_text(content)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Agent: నమస్కారం\nCustomer: appointment కావాలి, cleaning cost ఎంత?", True),
        ("Good morning. నమస్కారం. How can I help you with your booking today, sir?", False),
        ("Hello", False),
        ("123", False),
        ("", False),
    ],
)
def test_language(text, expected):
    assert is_mostly_telugu(text) is expected
