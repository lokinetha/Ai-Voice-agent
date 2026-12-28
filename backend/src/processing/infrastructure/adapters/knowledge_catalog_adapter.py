"""
KnowledgeCatalogAdapter implementing KnowledgeCatalogPort on the Knowledge context's repository.
"""

from __future__ import annotations

from collections.abc import Sequence

from knowledge.domain.entities.chunk import Chunk
from knowledge.domain.entities.document import Document
from knowledge.domain.entities.knowledge_base import KnowledgeBase
from knowledge.domain.repositories.knowledge_base_repository import (
    KnowledgeBaseRepository,
)
from processing.domain.ports.knowledge_catalog_port import (
    CatalogDocument,
    CatalogKnowledgeBase,
    IndexedChunk,
    KnowledgeCatalogPort,
)
from shared.kernel.value_objects import DocumentId, EntityId, KnowledgeBaseId


class KnowledgeCatalogAdapter(KnowledgeCatalogPort):
    """Reads and updates documents through the KnowledgeBase aggregate."""

    def __init__(self, kb_repository: KnowledgeBaseRepository) -> None:
        self._kb_repo = kb_repository

    async def get_knowledge_base(self, kb_id: str) -> CatalogKnowledgeBase | None:
        """Look up a knowledge base."""
        kb = await self._kb_repo.get_by_id(KnowledgeBaseId(kb_id))
        if kb is None:
            return None
        return CatalogKnowledgeBase(
            kb_id=kb.id.value,
            workspace_id=kb.workspace_id.value,
            top_k=kb.retrieval_policy.top_k,
            similarity_threshold=kb.retrieval_policy.similarity_threshold,
            document_ids=tuple(d.id.value for d in kb.documents),
        )

    async def get_document(self, document_id: str) -> CatalogDocument | None:
        """Look up a document."""
        id_ = DocumentId(document_id)
        kb = await self._kb_repo.find_by_document(id_)
        document = kb.get_document(id_) if kb else None
        if kb is None or document is None:
            return None
        return CatalogDocument(
            document_id=document.id.value,
            kb_id=kb.id.value,
            workspace_id=kb.workspace_id.value,
            file_name=document.file_name,
            file_type=document.metadata.file_type,
            chunk_count=document.chunk_count,
        )

    async def mark_processing(self, document: CatalogDocument) -> bool:
        """Record that processing started."""
        locked = await self._lock(document)
        if locked is None:
            return False
        kb, stored = locked
        stored.mark_processing()
        await self._kb_repo.save(kb)
        return True

    async def mark_indexed(self, document: CatalogDocument, chunks: Sequence[IndexedChunk]) -> bool:
        """Record success and the resulting chunks."""
        locked = await self._lock(document)
        if locked is None:
            return False
        kb, stored = locked
        stored.mark_indexed(
            [
                Chunk(
                    id=EntityId(),
                    text_content=chunk.text,
                    sequence_index=index,
                    # Whitespace-separated words; real token counts depend on the model.
                    token_count=len(chunk.text.split()),
                    embedding_id=chunk.vector_id,
                )
                for index, chunk in enumerate(chunks)
            ]
        )
        await self._kb_repo.save(kb)
        return True

    async def mark_failed(self, document: CatalogDocument, reason: str) -> bool:
        """Record failure and its reason."""
        locked = await self._lock(document)
        if locked is None:
            return False
        kb, stored = locked
        stored.mark_failed(reason)
        await self._kb_repo.save(kb)
        return True

    async def finish_reindex(self, kb_id: str) -> None:
        """Record that all documents of a knowledge base were processed again."""
        kb = await self._kb_repo.get_for_update(KnowledgeBaseId(kb_id))
        if kb is not None:
            kb.complete_reindex()
            await self._kb_repo.save(kb)

    async def _lock(self, document: CatalogDocument) -> tuple[KnowledgeBase, Document] | None:
        """Load a document for changing it, or None if it no longer exists."""
        kb = await self._kb_repo.get_for_update(KnowledgeBaseId(document.kb_id))
        stored = kb.get_document(DocumentId(document.document_id)) if kb else None
        return (kb, stored) if kb and stored else None
