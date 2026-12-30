"""
ConversationRepository Domain Interface for Conversation Bounded Context.
"""

from __future__ import annotations

from abc import abstractmethod

from shared.kernel.repository import Repository
from shared.kernel.value_objects import AgentId, ConversationId, WorkspaceId

from conversation.domain.entities.conversation import Conversation
from conversation.domain.entities.message import Message
from conversation.domain.value_objects.conversation_status import (
    ConversationStatus,
)


class ConversationRepository(Repository[Conversation, ConversationId]):
    """Domain Repository Interface for Conversation Aggregate Root.

    ``get_by_id`` returns the conversation with all its messages. The other methods leave
    ``messages`` empty so their cost does not grow with the length of the conversation.
    """

    @abstractmethod
    async def get_for_update(self, id: ConversationId) -> Conversation | None:
        """Load a Conversation to change it, locked until the transaction ends.

        Args:
            id: ConversationId value object.

        Returns:
            The Conversation without its messages, or None.
        """
        ...

    @abstractmethod
    async def list_messages(
        self, id: ConversationId, after_sequence: int | None = None, limit: int = 100
    ) -> list[Message]:
        """Page through a Conversation's messages in order.

        Args:
            id: ConversationId value object.
            after_sequence: Return only messages with a higher sequence number.
            limit: Maximum number of messages.

        Returns:
            Messages in ascending sequence order.
        """
        ...

    @abstractmethod
    async def search(
        self,
        workspace_id: WorkspaceId,
        agent_id: AgentId | None = None,
        status: ConversationStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Conversation]:
        """Find a Workspace's Conversations, newest first.

        Args:
            workspace_id: Owning WorkspaceId.
            agent_id: Only conversations handled by this Agent.
            status: Only conversations in this status.
            limit: Maximum number of conversations.
            offset: Number of matching conversations to skip.

        Returns:
            Matching Conversations without their messages.
        """
        ...
