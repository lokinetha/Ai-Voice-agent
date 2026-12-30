"""
Authentication and tenant-isolation implementations behind ``shared.presentation.http``.
"""

from __future__ import annotations

from identity.infrastructure.persistence.sqlalchemy_user_repository import UserModel
from identity.infrastructure.security.jwt_service import JwtService
from shared.presentation.http import CurrentUser, Resource, http_error
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession


class Authenticator:
    """Turns an access token into the current user, or ``None`` if it is not valid."""

    def __init__(self, jwt_service: JwtService) -> None:
        self._jwt = jwt_service

    async def __call__(self, token: str, session: AsyncSession) -> CurrentUser | None:
        try:
            payload = self._jwt.decode_token(token)
        except (ValueError, UnicodeError):
            return None
        if not isinstance(payload, dict) or payload.get("type") != "access":
            return None
        # Re-read the user so deletions and role changes take effect immediately.
        user = await session.scalar(select(UserModel).where(UserModel.id == str(payload.get("sub"))))
        if user is None or user.org_id != payload.get("tenant_id"):
            return None
        return CurrentUser(user_id=user.id, tenant_id=user.org_id, email=user.email, role=user.role)


class SqlAccessControl:
    """Checks that workspaces and workspace-owned resources belong to the caller's tenant.

    PostgreSQL text cannot contain NUL, so an id with one cannot exist.
    """

    def __init__(self, user: CurrentUser, session: AsyncSession) -> None:
        self._user = user
        self._session = session

    @property
    def user(self) -> CurrentUser:
        return self._user

    async def require_workspace(self, workspace_id: str) -> str:
        found = None if "\x00" in workspace_id else await self._session.scalar(
            text(
                "SELECT w.id FROM workspaces w JOIN organizations o ON o.id = w.org_id "
                "WHERE w.id = :workspace_id AND o.tenant_id = :tenant_id"
            ),
            {"workspace_id": workspace_id, "tenant_id": self._user.tenant_id},
        )
        if found is None:
            raise http_error("NOT_FOUND", f"Workspace '{workspace_id}' not found")
        return found

    async def require(self, resource: Resource, resource_id: str) -> str:
        # The table name comes from the Resource enum, never from user input.
        workspace_id = None if "\x00" in resource_id else await self._session.scalar(
            text(
                f"SELECT r.workspace_id FROM {resource.value} r "
                "JOIN workspaces w ON w.id = r.workspace_id "
                "JOIN organizations o ON o.id = w.org_id "
                "WHERE r.id = :resource_id AND o.tenant_id = :tenant_id"
            ),
            {"resource_id": resource_id, "tenant_id": self._user.tenant_id},
        )
        if workspace_id is None:
            label = resource.name.replace("_", " ").capitalize()
            raise http_error("NOT_FOUND", f"{label} '{resource_id}' not found")
        return workspace_id
