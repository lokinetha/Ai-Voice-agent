"""
RecoverInterruptedProcessing Command and CommandHandler.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.kernel.cqrs import Command, CommandHandler
from shared.kernel.result import Result
from shared.kernel.unit_of_work import UnitOfWork

from knowledge.domain.repositories.knowledge_base_repository import (
    KnowledgeBaseRepository,
)

INTERRUPTED_REASON = "Processing was interrupted. Delete the file and upload it again."


@dataclass(frozen=True)
class RecoverInterruptedProcessingCommand(Command):
    """Command issued at startup, before any document can be in process."""


class RecoverInterruptedProcessingHandler(
    CommandHandler[RecoverInterruptedProcessingCommand, None]
):
    """Handler ending the work that a stopped process left unfinished.

    PENDING documents stay as they are: they were registered without a file.
    """

    def __init__(self, kb_repository: KnowledgeBaseRepository, unit_of_work: UnitOfWork) -> None:
        self._kb_repo = kb_repository
        self._uow = unit_of_work

    async def handle(self, command: RecoverInterruptedProcessingCommand) -> Result[None]:
        """Execute the recovery."""
        async with self._uow:
            await self._kb_repo.fail_interrupted_processing(INTERRUPTED_REASON)
            await self._uow.commit()
        return Result.ok(None)
