"""
ConversationAdapter implementing ConversationPort.

Adapts the Conversation bounded context command handlers to record voice-session
turns into the Conversation aggregate root.
"""

from __future__ import annotations

from conversation.application.commands.add_message import AddMessageCommand
from conversation.bootstrap.dependency_injection import ConversationContainer
from sqlalchemy.ext.asyncio import AsyncSession

from voice.domain.ports.conversation_port import (
    ConversationPort,
    ConversationPortError,
)


class ConversationAdapter(ConversationPort):
    """Adapter recording voice turns into target Conversation aggregates."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def append_message_to_conversation(
        self, conversation_id: str, role: str, content: str
    ) -> str:
        """Record the turn for the conversation's participant with the given role."""
        handler = ConversationContainer(self._session).get_add_message_handler()
        result = await handler.handle(
            AddMessageCommand(conversation_id=conversation_id, role=role, content=content)
        )
        if result.is_failure:
            raise ConversationPortError(result.error.code, result.error.message)
        return result.value.messages[-1].id
