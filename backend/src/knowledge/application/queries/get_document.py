"""
GetDocument Query and QueryHandler.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.kernel.cqrs import Query, QueryHandler
from shared.kernel.result import Error, Result
from shared.kernel.value_objects import DocumentId, KnowledgeBaseId

from knowledge.application.dto.knowledge_dto import DocumentDTO
from knowledge.application.mappers.knowledge_mapper import KnowledgeMapper
from knowledge.domain.repositories.knowledge_base_repository import (
    KnowledgeBaseRepository,
)


@dataclass(frozen=True)
class GetDocumentQuery(Query):
    """Query requesting one Document, optionally with the text extracted from it."""

    kb_id: str
    document_id: str
    include_chunks: bool = False


class GetDocumentHandler(QueryHandler[GetDocumentQuery, DocumentDTO]):
    """Handler executing GetDocumentQuery."""

    def __init__(self, kb_repository: KnowledgeBaseRepository) -> None:
        self._kb_repo = kb_repository

    async def handle(self, query: GetDocumentQuery) -> Result[DocumentDTO]:
        """Execute GetDocumentQuery."""
        document = None
        kb = await self._kb_repo.get_by_id(KnowledgeBaseId(query.kb_id))
        if kb is not None:
            document = kb.get_document(DocumentId(query.document_id))
        if document is None:
            return Result.fail(Error("NOT_FOUND", f"Document '{query.document_id}' not found"))

        chunks = await self._kb_repo.get_chunks(document.id) if query.include_chunks else ()
        return Result.ok(KnowledgeMapper.to_document_dto(document, chunks))
