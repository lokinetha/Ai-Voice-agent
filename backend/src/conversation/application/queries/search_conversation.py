"""
SearchConversation Query and QueryHandler.

Performs metadata-level filtering over conversations (status, agent).
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.kernel.cqrs import Query, QueryHandler
from shared.kernel.result import Error, Result
from shared.kernel.value_objects import AgentId, WorkspaceId

from conversation.application.dto.conversation_dto import ConversationDTO
from conversation.application.mappers.conversation_mapper import (
    ConversationMapper,
)
from conversation.domain.repositories.conversation_repository import (
    ConversationRepository,
)
from conversation.domain.value_objects.conversation_status import (
    ConversationStatus,
    ConversationStatusType,
)


@dataclass(frozen=True)
class SearchConversationQuery(Query):
    """Query filtering a Workspace's Conversations by agent_id and/or status, newest first."""

    workspace_id: str
    agent_id: str | None = None
    status: str | None = None
    limit: int = 50
    offset: int = 0


class SearchConversationHandler(QueryHandler[SearchConversationQuery, tuple[ConversationDTO, ...]]):
    """Handler executing SearchConversationQuery."""

    def __init__(self, conv_repository: ConversationRepository) -> None:
        self._conv_repo = conv_repository

    async def handle(self, query: SearchConversationQuery) -> Result[tuple[ConversationDTO, ...]]:
        """Execute SearchConversationQuery."""
        if not query.agent_id and not query.status:
            return Result.fail(Error("VALIDATION_ERROR", "At least one filter parameter required"))

        status = None
        if query.status:
            try:
                status = ConversationStatus(ConversationStatusType(query.status.upper()))
            except ValueError:
                return Result.fail(Error("VALIDATION_ERROR", f"Invalid status: {query.status}"))

        convs = await self._conv_repo.search(
            WorkspaceId(query.workspace_id),
            agent_id=AgentId(query.agent_id) if query.agent_id else None,
            status=status,
            limit=query.limit,
            offset=query.offset,
        )
        return Result.ok(
            tuple(
                ConversationMapper.to_conversation_dto(c, include_participants=True) for c in convs
            )
        )
