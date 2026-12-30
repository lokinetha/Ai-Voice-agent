"""
EndConversation Command and CommandHandler.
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
from conversation.domain.services.conversation_lifecycle_service import (
    ConversationLifecycleService,
)


@dataclass(frozen=True)
class EndConversationCommand(Command):
    """Command requesting Conversation end."""

    conversation_id: str
    reason: str = ""


class EndConversationHandler(CommandHandler[EndConversationCommand, ConversationDTO]):
    """Handler executing EndConversationCommand."""

    def __init__(
        self,
        conv_repository: ConversationRepository,
        lifecycle_service: ConversationLifecycleService,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._conv_repo = conv_repository
        self._lifecycle_service = lifecycle_service
        self._uow = unit_of_work

    async def handle(self, command: EndConversationCommand) -> Result[ConversationDTO]:
        """Execute conversation end."""
        return await update_conversation(
            self._conv_repo,
            self._uow,
            command.conversation_id,
            lambda conv: self._lifecycle_service.end_conversation(conv, command.reason),
        )
