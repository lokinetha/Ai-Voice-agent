"""
GetSignupStatus Query and QueryHandler.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.kernel.cqrs import Query, QueryHandler
from shared.kernel.result import Result

from identity.domain.repositories.user_repository import UserRepository
from identity.domain.value_objects.signup_policy import SignupPolicy


@dataclass(frozen=True)
class GetSignupStatusQuery(Query):
    """Query asking whether public signup is currently possible."""

    policy: SignupPolicy


class GetSignupStatusHandler(QueryHandler[GetSignupStatusQuery, bool]):
    """Handler executing GetSignupStatusQuery."""

    def __init__(self, user_repository: UserRepository) -> None:
        self._user_repo = user_repository

    async def handle(self, query: GetSignupStatusQuery) -> Result[bool]:
        """Execute GetSignupStatusQuery."""
        any_user_exists = await self._user_repo.any_exists()
        return Result.ok(query.policy.allows_signup(any_user_exists=any_user_exists))
