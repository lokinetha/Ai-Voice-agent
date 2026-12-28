"""
Removal of personal data. Numbers and e-mail addresses are recognised by their shape.

Names have no shape. The language model lists them, and ``remove_names`` takes them out.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

_EMAIL_PROVIDERS = "gmail|yahoo|hotmail|outlook|rediffmail|icloud|proton"
_DIGIT_WORDS = (
    "zero|oh|one|two|three|four|five|six|seven|eight|nine|double|triple|"
    "సున్నా|ఒకటి|రెండు|మూడు|నాలుగు|ఐదు|ఆరు|ఏడు|ఎనిమిది|తొమ్మిది"
)

# Every repetition is bounded and starts at a boundary, so the time grows linearly with the
# length of the text whatever it contains.
_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,4}")
_SPOKEN_EMAIL = re.compile(
    rf"(?<![\w.+-])[\w.+-]{{1,64}}\s{{1,3}}at\s{{1,3}}(?:{_EMAIL_PROVIDERS})\b"
    r"(?:\s{0,3}(?:\.|\bdot\b)\s{0,3}(?:com|co|in|me)\b){0,2}",
    re.IGNORECASE,
)
# Groups of digits as people write them: "+91 98480-22338", "(040) 2345 6789", "9 8 4 8 0...".
# The end must not cut the time in "2025-10-12 10:30", which would leave "[phone number]:30".
_LONG_NUMBER = re.compile(r"(?<!\w)(?:\+\s?)?\(?\d(?:[ \-.()]{0,2}\d){9,30}(?!\w|:\d)")
_DICTATED_NUMBER = re.compile(r"(?<!\d)\d(?:\s?,\s?\d(?!\d)){7,18}")
_SPOKEN_NUMBER = re.compile(
    rf"\b(?:{_DIGIT_WORDS})(?:[\s,.-]{{1,3}}(?:{_DIGIT_WORDS})){{6,18}}(?!\w)", re.IGNORECASE
)

_SHORTEST_CARD_NUMBER = 13

_PLACEHOLDER = re.compile(r",?\s*\[(?:customer|phone number|card number|email address)\]")

# Words that models list as names, and names that would take ordinary words with them.
_NOT_NAMES = frozenset(
    "agent caller customer daughter father husband madam mother mr mrs ms none sir son unknown wife "
    "may will "
    "అమ్మ గారు నాన్న మేడం మేడమ్ సర్ సార్".split()
)


def redact(text: str) -> str:
    """Replace e-mail addresses, phone numbers and card numbers by placeholders."""
    # Line by line: a single search holds the interpreter lock, which would delay live calls.
    return "\n".join(map(_redact_line, text.split("\n")))


def _redact_line(line: str) -> str:
    line = _EMAIL.sub("[email address]", line)
    line = _SPOKEN_EMAIL.sub("[email address]", line)
    for pattern in (_LONG_NUMBER, _DICTATED_NUMBER, _SPOKEN_NUMBER):
        line = pattern.sub(_number_placeholder, line)
    return line


def _number_placeholder(match: re.Match[str]) -> str:
    groups = re.findall(r"\d+", match[0])
    if len(groups) > 1 and all(len(group) > 2 and group.endswith("00") for group in groups):
        return match[0]  # prices, as in "10000-15000"
    is_card = len("".join(groups)) >= _SHORTEST_CARD_NUMBER and "+" not in match[0]
    return "[card number]" if is_card else "[phone number]"


def remove_names(text: str, names: Iterable[str]) -> str:
    """Replace customers' names, as listed by a language model, by a placeholder."""
    for name in sorted(set(names), key=len, reverse=True):
        name = name.strip(".,;:()[]\"'")
        # A name is capitalised or in Telugu.
        if len(name) < 2 or name[0].islower() or name.casefold() in _NOT_NAMES:
            continue
        # Telugu attaches endings to a name ("రవికి"), English does not.
        end = r"(?!\w)" if name.isascii() else ""
        text = re.sub(rf"(?<!\w){re.escape(name)}{end}", "[customer]", text)
    return re.sub(r"\[customer\](?: \[customer\])+", "[customer]", text)


def without_placeholders(sentence: str) -> str:
    """Make a sentence speakable: "Thank you, [customer]." becomes "Thank you."."""
    return _PLACEHOLDER.sub("", sentence).lstrip(" ,")
