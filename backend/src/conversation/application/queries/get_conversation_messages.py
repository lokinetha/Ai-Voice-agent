"""
GetConversationMessages Query and QueryHandler.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.kernel.cqrs import Query, QueryHandler
from shared.kernel.result import Error, Result
from shared.kernel.value_objects import ConversationId

from conversation.application.dto.conversation_dto import MessageDTO
from conversation.application.mappers.conversation_mapper import (
    ConversationMapper,
)
from conversation.domain.repositories.conversation_repository import (
    ConversationRepository,
)


@dataclass(frozen=True)
class GetConversationMessagesQuery(Query):
    """Query requesting one page of a Conversation's Messages, in order."""

    conversation_id: str
    after_sequence: int | None = None
    limit: int = 100


class GetConversationMessagesHandler(QueryHandler[GetConversationMessagesQuery, tuple[MessageDTO, ...]]):
    """Handler executing GetConversationMessagesQuery."""

    def __init__(self, conv_repository: ConversationRepository) -> None:
        self._conv_repo = conv_repository

    async def handle(self, query: GetConversationMessagesQuery) -> Result[tuple[MessageDTO, ...]]:
        """Execute GetConversationMessagesQuery."""
        if not query.conversation_id:
            return Result.fail(Error("VALIDATION_ERROR", "Conversation ID cannot be empty"))

        conversation_id = ConversationId(query.conversation_id)
        messages = await self._conv_repo.list_messages(
            conversation_id, after_sequence=query.after_sequence, limit=query.limit
        )
        # An empty first page is either a new conversation or a missing one.
        is_first_page = query.after_sequence is None
        if (
            is_first_page
            and not messages
            and await self._conv_repo.get_by_id(conversation_id) is None
        ):
            return Result.fail(Error("NOT_FOUND", f"Conversation '{query.conversation_id}' not found"))

        return Result.ok(tuple(ConversationMapper.to_message_dto(m) for m in messages))
