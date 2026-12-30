"""
Reading of transcripts: encodings and the language they are in.
"""

from __future__ import annotations

import codecs
import re
import unicodedata

_TELUGU_LETTER = re.compile(r"[\u0c00-\u0c7f]")
_LATIN_LETTER = re.compile(r"[A-Za-z]")
# Telugu conversations are full of English words, which transcripts often keep in Latin script.
_TELUGU_SHARE = 0.2


def decode_text(content: bytes) -> str:
    """Decode a text file saved by any common editor.

    Raises:
        ValueError: If the content is not text.
    """
    if content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = content.decode("utf-16")
    else:
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("cp1252")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Almost any bytes are valid cp1252, but only text is free of control characters.
    if any(unicodedata.category(char) == "Cc" for char in set(text) - set("\n\t\v\f")):
        raise ValueError("The content is not text")
    return text.strip()


def is_mostly_telugu(text: str) -> bool:
    """Tell a Telugu conversation, with or without English words, from an English one."""
    telugu = len(_TELUGU_LETTER.findall(text))
    latin = len(_LATIN_LETTER.findall(text))
    return telugu > _TELUGU_SHARE * (telugu + latin)
