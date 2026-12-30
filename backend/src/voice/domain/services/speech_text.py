"""
Preparing agent text for speech: script detection, cleaning and sentence splitting.
"""

from __future__ import annotations

import re

_TELUGU = re.compile(r"[\u0c00-\u0c7f]")
_LATIN = re.compile(r"[A-Za-z]")

_LINK = re.compile(r"!?\[([^\]]*)\]\([^)\s]*(?:\s+\"[^\"]*\")?\)")
_URL = re.compile(r"(?:https?://|www\.)([^\s/?#<>()\[\]]+)[^\s<>()\[\]]*", re.IGNORECASE)
_TAG = re.compile(r"</?[A-Za-z][^<>]*>")
_LINE_PREFIX = re.compile(r"^[ \t]*(?:#{1,6}[ \t]+|>+[ \t]?|[-*+•][ \t]+|```.*$|[-*_=]{3,}[ \t]*$)", re.MULTILINE)
_EMPHASIS = re.compile(r"[*`]+|~~|(?<!\w)_+|_+(?!\w)")
# Joiners are removed only next to an emoji: Telugu text uses them inside words.
_EMOJI = re.compile(
    "[\U0001f000-\U0001faff\u2600-\u27bf\u2b00-\u2bff\u2300-\u23ff\ufe0f\u20e3\U000e0020-\U000e007f]"
    "(?:\u200d?[\U0001f000-\U0001faff\u2600-\u27bf\u2b00-\u2bff\u2300-\u23ff\ufe0f\u20e3\U000e0020-\U000e007f])*"
)
_SEPARATOR = re.compile(r"\s*[|\u2190-\u21ff]+\s*")
_LINE_END = re.compile(r"[ \t]*([^\s.!?।॥…,;:])?[ \t]*\n\s*")


def is_telugu_text(text: str) -> bool:
    """Return whether the text contains Telugu script."""
    return _TELUGU.search(text) is not None


def speech_language(text: str, default: str) -> str:
    """Return the language of the voice that can pronounce ``text``.

    The script decides, because a voice cannot read a script it was not trained on. Any Telugu
    selects the Telugu voice, which also pronounces the English words mixed into Telugu speech.
    """
    if is_telugu_text(text):
        return "te-IN"
    if _LATIN.search(text):
        return "en-IN"
    return default


def clean_for_speech(text: str) -> str:
    """Remove what must not be read aloud (markdown, emoji, tags); URLs keep only their host."""
    text = _LINK.sub(r"\1", text)
    text = _URL.sub(r"\1", text)
    text = _TAG.sub(" ", text)
    text = _LINE_PREFIX.sub("", text)
    text = _EMPHASIS.sub("", text)
    text = _EMOJI.sub(" ", text)
    text = _SEPARATOR.sub(", ", text)
    # A line break is a pause; without punctuation the voice would run the lines together.
    text = _LINE_END.sub(lambda m: f"{m[1]}. " if m[1] else " ", text.strip())
    text = re.sub(r"\s+", " ", text).strip(" ,")
    return text if any(char.isalnum() for char in text) else ""


class SentenceSplitter:
    """Cuts streamed text into sentences, so each one can be spoken as soon as it is complete.

    Joining everything returned by ``push`` and ``flush`` gives the original text.
    """

    # Text without punctuation is cut here at the latest, so speech never waits for all of it.
    MAX_LENGTH = 220

    _BOUNDARY = re.compile(r"[।॥]+[\"')\]”’]*\s*|[.!?…]+[\"')\]”’*_]*\s+|\s*\n\s*")
    _NOT_AN_END = re.compile(
        r"(?:(?:^|[\s(])(?:mr|mrs|ms|dr|prof|st|vs|rs|approx|e\.g|i\.e|[a-z]|రూ|డా)|^\s*\d{1,2})$",
        re.IGNORECASE,
    )
    _PAUSE = re.compile(r"[,;:—–]\s+|\s+")

    def __init__(self) -> None:
        self._buffer = ""

    def push(self, delta: str) -> list[str]:
        """Add text and return the sentences it completed."""
        self._buffer += delta
        sentences = []
        while (end := self._find_end()) is not None:
            sentences.append(self._buffer[:end])
            self._buffer = self._buffer[end:]
        return sentences

    def flush(self) -> list[str]:
        """Return the unfinished rest."""
        rest, self._buffer = self._buffer, ""
        return [rest] if rest else []

    def _find_end(self) -> int | None:
        for match in self._BOUNDARY.finditer(self._buffer):
            before = self._buffer[: match.start()]
            if match[0].startswith(".") and self._NOT_AN_END.search(before):
                continue
            if any(char.isalnum() for char in before):
                return match.end()
        if len(self._buffer) > self.MAX_LENGTH:
            pauses = list(self._PAUSE.finditer(self._buffer, self.MAX_LENGTH // 3, self.MAX_LENGTH))
            if pauses:
                strong = [pause for pause in pauses if not pause[0].isspace()]
                return (strong or pauses)[-1].end()
            return self.MAX_LENGTH
        return None
