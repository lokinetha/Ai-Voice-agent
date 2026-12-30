"""
PauseConversation Command and CommandHandler.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.kernel.cqrs import Command, CommandHandler
from shared.kernel.result import Result
from shared.kernel.unit_of_work import UnitOfWork

from conversation.application.commands._update import update_conversation
from conversation.application.dto.conversation_dto import ConversationDTO
from conversation.domain.repositories.conversation_repository import (
    ConversationRepository,
)


@dataclass(frozen=True)
class PauseConversationCommand(Command):
    """Command requesting Conversation pause."""

    conversation_id: str
    reason: str = ""


class PauseConversationHandler(CommandHandler[PauseConversationCommand, ConversationDTO]):
    """Handler executing PauseConversationCommand."""

    def __init__(
        self,
        conv_repository: ConversationRepository,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._conv_repo = conv_repository
        self._uow = unit_of_work

    async def handle(self, command: PauseConversationCommand) -> Result[ConversationDTO]:
        """Execute conversation pause."""
        return await update_conversation(
            self._conv_repo,
            self._uow,
            command.conversation_id,
            lambda conv: conv.pause(command.reason),
        )
