"""
Signup Command and CommandHandler.

Creates an organization, its first workspace and its OWNER in one transaction.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from organization.domain.factories.organization_factory import OrganizationFactory
from organization.domain.repositories.organization_repository import (
    OrganizationRepository,
)
from shared.kernel.cqrs import Command, CommandHandler
from shared.kernel.result import Error, Result
from shared.kernel.unit_of_work import UnitOfWork

from identity.application.commands.authenticate_user import (
    TokenServicePort,
    issue_tokens,
)
from identity.application.dto.user_dto import SignupDTO
from identity.domain.factories.user_factory import UserFactory
from identity.domain.repositories.user_repository import (
    EmailAlreadyRegisteredError,
    UserRepository,
)
from identity.domain.services.authentication_service import PasswordHasherPort
from identity.domain.value_objects.email import Email
from identity.domain.value_objects.password_hash import PasswordHash
from identity.domain.value_objects.signup_policy import SignupPolicy
from identity.domain.value_objects.user_role import UserRole

_CLOSED = Error("FORBIDDEN", "Signup is closed. Ask an administrator to add you")


@dataclass(frozen=True)
class SignupCommand(Command):
    """Command requesting a new organization with its owner."""

    email: str
    password: str
    organization_name: str
    workspace_name: str
    policy: SignupPolicy


class SignupHandler(CommandHandler[SignupCommand, SignupDTO]):
    """Handler executing SignupCommand."""

    def __init__(
        self,
        user_repository: UserRepository,
        organization_repository: OrganizationRepository,
        password_hasher: PasswordHasherPort,
        token_service: TokenServicePort,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._user_repo = user_repository
        self._org_repo = organization_repository
        self._password_hasher = password_hasher
        self._token_service = token_service
        self._uow = unit_of_work

    async def handle(self, command: SignupCommand) -> Result[SignupDTO]:
        """Execute signup.

        Args:
            command: SignupCommand instance.

        Returns:
            Result wrapping SignupDTO on success, or a FORBIDDEN, CONFLICT or
            VALIDATION_ERROR Error on failure.
        """
        try:
            email = Email(command.email)
            organization = OrganizationFactory.create(
                name=command.organization_name,
                billing_email=email,
                default_workspace_name=command.workspace_name,
            )
        except ValueError as e:
            return Result.fail(Error("VALIDATION_ERROR", str(e)))

        # Refuse before hashing, which is deliberately expensive.
        any_user_exists = await self._user_repo.any_exists()
        if not command.policy.allows_signup(any_user_exists=any_user_exists):
            return Result.fail(_CLOSED)
        conflict = Error("CONFLICT", f"User with email '{email.value}' already exists")
        if await self._user_repo.get_by_email(email) is not None:
            return Result.fail(conflict)

        password_hash = await asyncio.to_thread(self._password_hasher.hash, command.password)
        user = UserFactory.create(
            email=email,
            password_hash=PasswordHash.create(password_hash),
            tenant_id=organization.tenant_id,
            role=UserRole.owner(),
        )

        try:
            async with self._uow:
                if command.policy is SignupPolicy.FIRST_USER:
                    # Someone else may have become the first user while we were hashing.
                    await self._user_repo.lock_first_signup()
                    if await self._user_repo.any_exists():
                        await self._uow.rollback()
                        return Result.fail(_CLOSED)
                await self._org_repo.save(organization)
                await self._user_repo.save(user)
                await self._uow.commit()
        except EmailAlreadyRegisteredError:
            return Result.fail(conflict)

        workspace = organization.workspaces[0]
        return Result.ok(
            SignupDTO(
                tokens=issue_tokens(self._token_service, user),
                workspace_id=str(workspace.id.value),
                workspace_name=workspace.name,
            )
        )
