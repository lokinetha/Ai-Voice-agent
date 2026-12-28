"""
UserRole Value Object for Identity Context.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from shared.kernel.value_object import ValueObject


class RoleType(StrEnum):
    """Enumeration of system role authorization levels."""

    SUPER_ADMIN = "SUPER_ADMIN"
    ORG_ADMIN = "ORG_ADMIN"
    ADMIN = "ADMIN"
    OWNER = "OWNER"
    MEMBER = "MEMBER"
    WORKSPACE_MANAGER = "WORKSPACE_MANAGER"
    AGENT_DEVELOPER = "AGENT_DEVELOPER"
    ANALYST = "ANALYST"
    READ_ONLY = "READ_ONLY"


_LOWEST_TO_HIGHEST = (
    RoleType.READ_ONLY,
    RoleType.ANALYST,
    RoleType.MEMBER,
    RoleType.AGENT_DEVELOPER,
    RoleType.WORKSPACE_MANAGER,
    RoleType.ADMIN,
    RoleType.ORG_ADMIN,
    RoleType.OWNER,
    RoleType.SUPER_ADMIN,
)


@dataclass(frozen=True)
class UserRole(ValueObject):
    """UserRole Value Object encapsulating system authorization role."""

    value: RoleType

    def _validate(self) -> None:
        if not isinstance(self.value, RoleType):
            if isinstance(self.value, str):
                try:
                    object.__setattr__(self, "value", RoleType(self.value.upper()))
                except ValueError as err:
                    raise ValueError(f"Invalid UserRole string: {self.value}") from err
            else:
                raise ValueError(f"UserRole value must be a RoleType enum, got: {type(self.value)}")

    def can_grant(self, role: UserRole) -> bool:
        """Whether a holder of this role may give ``role`` to someone else.

        SUPER_ADMIN spans organizations, so no one inside an organization can hand it out.
        """
        if role.value is RoleType.SUPER_ADMIN:
            return False
        return _LOWEST_TO_HIGHEST.index(role.value) <= _LOWEST_TO_HIGHEST.index(self.value)

    @classmethod
    def org_admin(cls) -> UserRole:
        return cls(value=RoleType.ORG_ADMIN)

    @classmethod
    def admin(cls) -> UserRole:
        return cls(value=RoleType.ADMIN)

    @classmethod
    def owner(cls) -> UserRole:
        return cls(value=RoleType.OWNER)

    @classmethod
    def member(cls) -> UserRole:
        return cls(value=RoleType.MEMBER)

    @classmethod
    def agent_developer(cls) -> UserRole:
        return cls(value=RoleType.AGENT_DEVELOPER)

    @classmethod
    def read_only(cls) -> UserRole:
        return cls(value=RoleType.READ_ONLY)
