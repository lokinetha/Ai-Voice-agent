"""
ProcessKnowledgeBase Command and CommandHandler.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.kernel.cqrs import Command, CommandHandler
from shared.kernel.result import Error, Result
from shared.kernel.unit_of_work import UnitOfWork

from processing.application.commands.process_document import (
    ProcessDocumentCommand,
    ProcessDocumentHandler,
)
from processing.domain.ports.knowledge_catalog_port import KnowledgeCatalogPort


@dataclass(frozen=True)
class ProcessKnowledgeBaseCommand(Command):
    """Command requesting that every document of a knowledge base is processed again."""

    kb_id: str


class ProcessKnowledgeBaseHandler(CommandHandler[ProcessKnowledgeBaseCommand, None]):
    """Handler re-embedding all documents from their stored files."""

    def __init__(
        self,
        knowledge_catalog_port: KnowledgeCatalogPort,
        process_document_handler: ProcessDocumentHandler,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._catalog = knowledge_catalog_port
        self._process_document = process_document_handler
        self._uow = unit_of_work

    async def handle(self, command: ProcessKnowledgeBaseCommand) -> Result[None]:
        """Process documents one after the other, so live conversations keep their quota."""
        kb = await self._catalog.get_knowledge_base(command.kb_id)
        if kb is None:
            return Result.fail(Error("NOT_FOUND", f"KnowledgeBase '{command.kb_id}' not found"))

        for document_id in kb.document_ids:
            await self._process_document.handle(
                ProcessDocumentCommand(workspace_id=kb.workspace_id, document_id=document_id)
            )

        async with self._uow:
            await self._catalog.finish_reindex(kb.kb_id)
            await self._uow.commit()
        return Result.ok(None)
