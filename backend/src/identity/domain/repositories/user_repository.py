"""
UserRepository Domain Interface for Identity Context.

Extends generic Repository interface for User aggregate root persistence operations.
"""

from __future__ import annotations

from abc import abstractmethod

from shared.kernel.repository import Repository
from shared.kernel.value_objects import UserId

from identity.domain.entities.user import User
from identity.domain.value_objects.email import Email


class EmailAlreadyRegisteredError(Exception):
    """Raised by ``save`` when another user already has the email address."""


class UserRepository(Repository[User, UserId]):
    """Domain Repository Interface for User Aggregate Root."""

    @abstractmethod
    async def get_by_email(self, email: Email) -> User | None:
        """Find User aggregate by unique email address.

        Args:
            email: Email value object.

        Returns:
            User aggregate root instance if found, or None.
        """
        ...

    @abstractmethod
    async def any_exists(self) -> bool:
        """Whether any user is registered at all."""
        ...

    @abstractmethod
    async def lock_first_signup(self) -> None:
        """Make concurrent callers wait until the current transaction ends."""
        ...
