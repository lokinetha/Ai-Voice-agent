"""
Checks of requested languages against the languages this installation supports.
"""

from __future__ import annotations

from shared.config.settings import settings

AUTO = "auto"


def supported_language(language: str | None) -> str | None:
    """Return the supported locale for a code such as 'te-IN', 'te' or 'TE-in', else ``None``.

    An empty code and 'auto' ask for automatic detection and return 'auto'.
    """
    code = (language or AUTO).strip().lower()
    if code == AUTO:
        return AUTO
    for locale in settings.supported_languages:
        if code == locale.lower():
            return locale
    for locale in settings.supported_languages:
        if code.split("-")[0] == locale.lower().split("-")[0]:
            return locale
    return None
