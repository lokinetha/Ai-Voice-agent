"""
RefreshToken Command and CommandHandler.

Orchestrates validation of refresh tokens and issuance of new JWT access/refresh token pairs.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.kernel.cqrs import Command, CommandHandler
from shared.kernel.result import Error, Result
from shared.kernel.value_objects import UserId

from identity.application.commands.authenticate_user import (
    TokenServicePort,
    issue_tokens,
)
from identity.application.dto.user_dto import TokenResponseDTO
from identity.domain.repositories.user_repository import UserRepository


@dataclass(frozen=True)
class RefreshTokenCommand(Command):
    """Command requesting token refresh using a valid refresh token."""

    refresh_token: str


class RefreshTokenHandler(CommandHandler[RefreshTokenCommand, TokenResponseDTO]):
    """Handler executing RefreshTokenCommand."""

    def __init__(
        self,
        user_repository: UserRepository,
        token_service: TokenServicePort,
    ) -> None:
        self._user_repo = user_repository
        self._token_service = token_service

    async def handle(self, command: RefreshTokenCommand) -> Result[TokenResponseDTO]:
        """Execute refresh token verification and issue new tokens.

        Args:
            command: RefreshTokenCommand instance.

        Returns:
            Result wrapping new TokenResponseDTO on success, or Error on failure.
        """
        invalid = Error("UNAUTHORIZED", "Invalid or expired refresh token")
        try:
            claims = self._token_service.verify_refresh_token(command.refresh_token)
        except ValueError:
            return Result.fail(invalid)

        # The user may have been deleted, or changed role, since the token was issued.
        user = await self._user_repo.get_by_id(UserId(claims["sub"]))
        if user is None or str(user.tenant_id.value) != claims["tenant_id"]:
            return Result.fail(invalid)

        return Result.ok(issue_tokens(self._token_service, user))
