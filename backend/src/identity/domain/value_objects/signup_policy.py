"""
SignupPolicy for Identity Bounded Context.
"""

from __future__ import annotations

from enum import StrEnum


class SignupPolicy(StrEnum):
    """Who may create a new organization through public signup."""

    FIRST_USER = "first-user"
    OPEN = "open"
    CLOSED = "closed"

    def allows_signup(self, *, any_user_exists: bool) -> bool:
        """Whether a stranger may create an organization right now."""
        if self is SignupPolicy.FIRST_USER:
            return not any_user_exists
        return self is SignupPolicy.OPEN
