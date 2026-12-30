"""
SqlConversationContextAdapter implementing ConversationContextPort on the Conversation context.
"""

from __future__ import annotations

from conversation.application.commands.add_message import AddMessageCommand
from conversation.bootstrap.dependency_injection import ConversationContainer
from conversation.domain.value_objects.participant_role import RoleCategory
from conversation.infrastructure.persistence.models import MessageModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent_runtime.application.dto.agent_runtime_dto import ConversationTurnDTO
from agent_runtime.application.ports.conversation_context_port import (
    ConversationContextError,
    ConversationContextPort,
)


class SqlConversationContextAdapter(ConversationContextPort):
    """Reads recent turns from, and records agent replies into, stored conversations."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_conversation_history(
        self, conversation_id: str, limit: int | None = None
    ) -> list[ConversationTurnDTO]:
        """Return the latest customer and agent messages, oldest first."""
        result = await self._session.execute(
            select(MessageModel.id, MessageModel.role, MessageModel.content)
            .where(
                MessageModel.conversation_id == conversation_id,
                MessageModel.role.in_([RoleCategory.CUSTOMER, RoleCategory.AGENT]),
            )
            .order_by(MessageModel.sequence_number.desc())
            .limit(limit)
        )
        return [
            ConversationTurnDTO(message_id=row.id, role=row.role, content=row.content)
            for row in reversed(result.all())
        ]

    async def append_message(self, conversation_id: str, role: str, content: str) -> str:
        """Record a message for the conversation's participant with the given role."""
        handler = ConversationContainer(self._session).get_add_message_handler()
        result = await handler.handle(
            AddMessageCommand(conversation_id=conversation_id, role=role, content=content)
        )
        if result.is_failure:
            raise ConversationContextError(result.error.code, result.error.message)
        return result.value.messages[-1].id
