"""
AddMessage Command and CommandHandler.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from shared.kernel.cqrs import Command, CommandHandler
from shared.kernel.result import Error, Result
from shared.kernel.unit_of_work import UnitOfWork
from shared.kernel.value_objects import EntityId, MessageId

from conversation.application.commands._update import update_conversation
from conversation.application.dto.conversation_dto import ConversationDTO
from conversation.application.mappers.conversation_mapper import (
    ConversationMapper,
)
from conversation.domain.entities.conversation import Conversation
from conversation.domain.entities.message import Message
from conversation.domain.repositories.conversation_repository import (
    ConversationRepository,
)
from conversation.domain.value_objects.participant_role import (
    ParticipantRole,
    RoleCategory,
)


@dataclass(frozen=True)
class AddMessageCommand(Command):
    """Command requesting Message append to a Conversation.

    Without ``participant_id`` the message is attributed to the participant with ``role``.
    """

    conversation_id: str
    role: str
    content: str
    participant_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class AddMessageHandler(CommandHandler[AddMessageCommand, ConversationDTO]):
    """Handler executing AddMessageCommand."""

    def __init__(
        self,
        conv_repository: ConversationRepository,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._conv_repo = conv_repository
        self._uow = unit_of_work

    async def handle(self, command: AddMessageCommand) -> Result[ConversationDTO]:
        """Append the message; the returned DTO carries just this message."""
        try:
            role = ParticipantRole(RoleCategory(command.role.upper()))
            participant_id = (
                None if command.participant_id is None else EntityId(command.participant_id)
            )
        except ValueError as err:
            return Result.fail(Error("VALIDATION_ERROR", str(err)))
        if not command.content.strip():
            return Result.fail(Error("VALIDATION_ERROR", "Message content cannot be empty"))

        added: list[Message] = []

        def append(conv: Conversation) -> Result[None]:
            speaker_id = participant_id
            if speaker_id is None:
                participant = conv.find_participant_by_role(role)
                if participant is None:
                    return Result.fail(
                        Error("INVARIANT_VIOLATION", f"Conversation has no {role.value} participant")
                    )
                speaker_id = participant.id
            message = Message(
                id=MessageId(),
                participant_id=speaker_id,
                role=role,
                content=command.content,
                sequence_number=conv.message_count,
                metadata=command.metadata,
            )
            added.append(message)
            return conv.add_message(message)

        result = await update_conversation(
            self._conv_repo, self._uow, command.conversation_id, append
        )
        if result.is_failure:
            return result
        return Result.ok(
            replace(result.value, messages=(ConversationMapper.to_message_dto(added[0]),))
        )
