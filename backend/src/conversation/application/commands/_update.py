"""
Shared transaction script for commands that change an existing Conversation.
"""

from __future__ import annotations

from collections.abc import Callable

from shared.kernel.result import Error, Result
from shared.kernel.unit_of_work import UnitOfWork
from shared.kernel.value_objects import ConversationId

from conversation.application.dto.conversation_dto import ConversationDTO
from conversation.application.mappers.conversation_mapper import (
    ConversationMapper,
)
from conversation.domain.entities.conversation import Conversation
from conversation.domain.repositories.conversation_repository import (
    ConversationRepository,
)


async def update_conversation(
    repository: ConversationRepository,
    unit_of_work: UnitOfWork,
    conversation_id: str,
    change: Callable[[Conversation], Result[None]],
) -> Result[ConversationDTO]:
    """Apply ``change`` while holding the conversation's lock, so concurrent changes queue up."""
    async with unit_of_work:
        conv = await repository.get_for_update(ConversationId(conversation_id))
        if conv is None:
            return Result.fail(Error("NOT_FOUND", f"Conversation '{conversation_id}' not found"))

        result = change(conv)
        if result.is_failure:
            # Release the lock now: the session may outlive this command (live voice).
            await unit_of_work.rollback()
            return Result.fail(result.error)

        await repository.save(conv)
        await unit_of_work.commit()

    return Result.ok(ConversationMapper.to_conversation_dto(conv, include_participants=True))
