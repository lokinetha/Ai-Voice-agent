"""
ConversationContextPort Interface for Agent Runtime.

Abstract port for loading Conversation history and appending generated agent messages.
Enforces rule: Conversation is the single source of truth for conversational messages.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from agent_runtime.application.dto.agent_runtime_dto import ConversationTurnDTO


class ConversationContextError(Exception):
    """A message could not be recorded, e.g. the conversation is missing or has ended."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ConversationContextPort(ABC):
    """Abstract port interfacing Agent Runtime with Conversation context."""

    @abstractmethod
    async def get_conversation_history(
        self, conversation_id: str, limit: int | None = None
    ) -> list[ConversationTurnDTO]:
        """Fetch past message turns for conversation history context.

        Args:
            conversation_id: Target Conversation ID.
            limit: Return only this many of the most recent turns.

        Returns:
            List of ConversationTurnDTO objects, oldest first.
        """
        ...

    @abstractmethod
    async def append_message(
        self, conversation_id: str, role: str, content: str
    ) -> str:
        """Record generated turn into target Conversation aggregate.

        Args:
            conversation_id: Target Conversation ID.
            role: Speaker role ("CUSTOMER", "AGENT", etc.).
            content: Text message content.

        Returns:
            Generated message ID string.

        Raises:
            ConversationContextError: If the message was not recorded.
        """
        ...
