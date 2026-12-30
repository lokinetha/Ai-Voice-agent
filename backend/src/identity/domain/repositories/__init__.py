"""
Identity Domain Repositories package init.
"""

from identity.domain.repositories.user_repository import (
    EmailAlreadyRegisteredError,
    UserRepository,
)

__all__ = ["EmailAlreadyRegisteredError", "UserRepository"]
