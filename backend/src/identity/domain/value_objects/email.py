"""
Email Value Object for Identity Bounded Context.

An email is a login identity here, so it is kept in one canonical spelling.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.kernel.value_objects import Email as SharedEmail


@dataclass(frozen=True)
class Email(SharedEmail):
    """Email address in lower case, so 'Ann@X.com' and 'ann@x.com' are the same account."""

    def __post_init__(self) -> None:
        if isinstance(self.value, str):
            object.__setattr__(self, "value", self.value.strip().lower())
        super().__post_init__()
