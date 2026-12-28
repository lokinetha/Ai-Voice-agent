"""
Lookup and creation of the conversation that voice turns belong to.
"""

from __future__ import annotations

from conversation.application.commands.start_conversation import (
    StartConversationCommand,
    StartConversationHandler,
)
from conversation.application.queries.get_conversation import (
    GetConversationHandler,
    GetConversationQuery,
)
from shared.config.settings import settings
from shared.kernel.result import Error, Result

from voice.application.services.languages import AUTO


class VoiceConversations:
    """Application service connecting voice turns with the Conversation context."""

    def __init__(
        self,
        start_conversation: StartConversationHandler,
        get_conversation: GetConversationHandler,
    ) -> None:
        self._start = start_conversation
        self._get = get_conversation

    async def start(self, workspace_id: str, agent_id: str, language: str) -> Result[str]:
        """Start a voice conversation and return its ID."""
        result = await self._start.handle(
            StartConversationCommand(
                workspace_id=workspace_id,
                agent_id=agent_id,
                channel="VOICE",
                participant_name="Caller",
                language=settings.default_language if language == AUTO else language,
            )
        )
        return Result.fail(result.error) if result.is_failure else Result.ok(result.value.id)

    async def require_open(
        self, workspace_id: str, agent_id: str, conversation_id: str
    ) -> Result[None]:
        """Verify that the agent can continue this conversation."""
        result = await self._get.handle(
            GetConversationQuery(conversation_id, include_messages=False)
        )
        if result.is_failure:
            return Result.fail(result.error)
        conversation = result.value
        if (conversation.workspace_id, conversation.agent_id) != (workspace_id, agent_id):
            return Result.fail(Error("NOT_FOUND", f"Conversation '{conversation_id}' not found"))
        if conversation.status == "ENDED":
            return Result.fail(Error("INVALID_STATE", "The conversation has already ended"))
        return Result.ok(None)
