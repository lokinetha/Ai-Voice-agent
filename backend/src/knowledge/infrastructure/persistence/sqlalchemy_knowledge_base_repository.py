"""
SQLAlchemy 2.x Repository Implementation for KnowledgeBase Aggregate Root.
"""

from __future__ import annotations

from shared.kernel.specification import Specification
from shared.kernel.value_objects import (
    DocumentId,
    EntityId,
    KnowledgeBaseId,
    Timestamp,
    WorkspaceId,
)
from sqlalchemy import delete as sql_delete
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from knowledge.domain.entities.chunk import Chunk
from knowledge.domain.entities.document import Document
from knowledge.domain.entities.knowledge_base import KnowledgeBase
from knowledge.domain.repositories.knowledge_base_repository import (
    KnowledgeBaseRepository,
)
from knowledge.domain.value_objects.document_metadata import DocumentMetadata
from knowledge.domain.value_objects.document_status import (
    DocumentStatus,
    DocumentStatusType,
)
from knowledge.domain.value_objects.kb_status import (
    KBStatusType,
    KnowledgeBaseStatus,
)
from knowledge.domain.value_objects.retrieval_policy import RetrievalPolicy
from knowledge.infrastructure.persistence.models import (
    ChunkModel,
    DocumentModel,
    KnowledgeBaseModel,
)


class SqlAlchemyKnowledgeBaseRepository(KnowledgeBaseRepository):
    """SQLAlchemy implementation of KnowledgeBaseRepository."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_id(self, id: KnowledgeBaseId) -> KnowledgeBase | None:
        """Retrieve KnowledgeBase aggregate by ID."""
        model = await self._session.scalar(
            select(KnowledgeBaseModel).where(KnowledgeBaseModel.id == id.value)
        )
        return None if model is None else self._to_aggregate(model)

    async def get_for_update(self, kb_id: KnowledgeBaseId) -> KnowledgeBase | None:
        """Load the current KnowledgeBase and lock it until the transaction ends."""
        model = await self._session.scalar(
            select(KnowledgeBaseModel)
            .where(KnowledgeBaseModel.id == kb_id.value)
            .with_for_update()
            # The session may hold a copy read before another request changed the documents.
            .execution_options(populate_existing=True)
        )
        return None if model is None else self._to_aggregate(model)

    async def fail_interrupted_processing(self, reason: str) -> None:
        """Mark documents left in PROCESSING as FAILED and unfinished reindexing as DEGRADED."""
        await self._session.execute(
            update(DocumentModel)
            .where(DocumentModel.status == DocumentStatusType.PROCESSING.value)
            .values(status=DocumentStatusType.FAILED.value, error_message=reason)
        )
        await self._session.execute(
            update(KnowledgeBaseModel)
            .where(KnowledgeBaseModel.status == KBStatusType.INDEXING.value)
            .values(status=KBStatusType.DEGRADED.value)
        )

    async def find_by_document(self, document_id: DocumentId) -> KnowledgeBase | None:
        """Find the KnowledgeBase that contains a document."""
        model = await self._session.scalar(
            select(KnowledgeBaseModel)
            .join(DocumentModel, DocumentModel.kb_id == KnowledgeBaseModel.id)
            .where(DocumentModel.id == document_id.value)
        )
        return None if model is None else self._to_aggregate(model)

    async def get_chunks(self, document_id: DocumentId) -> list[Chunk]:
        """Load the persisted chunks of a document in reading order."""
        models = await self._session.scalars(
            select(ChunkModel)
            .where(ChunkModel.document_id == document_id.value)
            .order_by(ChunkModel.sequence_index)
        )
        return [
            Chunk(
                id=EntityId(c.id),
                text_content=c.text_content,
                sequence_index=c.sequence_index,
                token_count=c.token_count,
                embedding_id=c.embedding_id,
                created_at=Timestamp(c.created_at),
            )
            for c in models
        ]

    async def get_by_workspace_and_name(
        self, workspace_id: WorkspaceId, name: str
    ) -> KnowledgeBase | None:
        """Find KnowledgeBase by workspace ID and name string."""
        model = await self._session.scalar(
            select(KnowledgeBaseModel).where(
                KnowledgeBaseModel.workspace_id == workspace_id.value,
                KnowledgeBaseModel.name == name.strip(),
            )
        )
        return None if model is None else self._to_aggregate(model)

    async def find_by_workspace(
        self, workspace_id: WorkspaceId
    ) -> list[KnowledgeBase]:
        """Find all KnowledgeBases belonging to target WorkspaceId, oldest first."""
        models = await self._session.scalars(
            select(KnowledgeBaseModel)
            .where(KnowledgeBaseModel.workspace_id == workspace_id.value)
            .order_by(KnowledgeBaseModel.created_at)
        )
        return [self._to_aggregate(m) for m in models]

    async def save(self, aggregate: KnowledgeBase) -> None:
        """Persist or update KnowledgeBase aggregate root and all document child entities."""
        model = await self._session.scalar(
            select(KnowledgeBaseModel).where(KnowledgeBaseModel.id == aggregate.id.value)
        )
        if model is None:
            model = KnowledgeBaseModel(
                id=aggregate.id.value,
                workspace_id=aggregate.workspace_id.value,
                created_at=aggregate.created_at.value,
                documents=[],
            )
            self._session.add(model)

        model.name = aggregate.name
        model.description = aggregate.description
        model.status = aggregate.status.value.value
        model.top_k = aggregate.retrieval_policy.top_k
        model.similarity_threshold = aggregate.retrieval_policy.similarity_threshold
        model.strategy = aggregate.retrieval_policy.strategy
        model.reranking_enabled = aggregate.retrieval_policy.reranking_enabled
        model.version = aggregate.version
        await self._save_documents(model, aggregate)

    async def _save_documents(self, model: KnowledgeBaseModel, aggregate: KnowledgeBase) -> None:
        """Bring the stored documents in line with the aggregate."""
        stored = {d.id: d for d in model.documents}
        current = {d.id.value: d for d in aggregate.documents}

        for document_id in stored.keys() - current.keys():
            model.documents.remove(stored[document_id])

        for document_id, document in current.items():
            row = stored.get(document_id)
            if row is None:
                row = DocumentModel(id=document_id, created_at=document.created_at.value)
                model.documents.append(row)
            row.file_name = document.file_name
            row.status = document.status.value.value
            row.error_message = document.error_message
            row.chunk_count = document.chunk_count
            row.file_type = document.metadata.file_type
            row.size_bytes = document.metadata.size_bytes
            row.source_url = document.metadata.source_url
            row.mime_type = document.metadata.mime_type
            row.tags_json = document.metadata.tags

        # Chunks are only present on documents that were (re)indexed since loading.
        reindexed = [d for d in aggregate.documents if d.chunks]
        if not reindexed:
            return
        await self._session.flush()
        for document in reindexed:
            await self._session.execute(
                sql_delete(ChunkModel).where(ChunkModel.document_id == document.id.value)
            )
            self._session.add_all(
                ChunkModel(
                    id=c.id.value,
                    document_id=document.id.value,
                    text_content=c.text_content,
                    sequence_index=c.sequence_index,
                    token_count=c.token_count,
                    embedding_id=c.embedding_id,
                    created_at=c.created_at.value,
                )
                for c in document.chunks
            )

    async def delete(self, aggregate: KnowledgeBase) -> None:
        """Delete KnowledgeBase aggregate from persistence."""
        await self._session.execute(
            sql_delete(KnowledgeBaseModel).where(KnowledgeBaseModel.id == aggregate.id.value)
        )

    async def find(self, spec: Specification[KnowledgeBase]) -> list[KnowledgeBase]:
        """Find KnowledgeBase aggregates satisfying specification filter."""
        models = await self._session.scalars(select(KnowledgeBaseModel))
        aggregates = [self._to_aggregate(m) for m in models]
        return [a for a in aggregates if spec.is_satisfied_by(a)]

    async def count(self, spec: Specification[KnowledgeBase]) -> int:
        """Count KnowledgeBase aggregates satisfying specification filter."""
        return len(await self.find(spec))

    @staticmethod
    def _to_aggregate(model: KnowledgeBaseModel) -> KnowledgeBase:
        """Map ORM KnowledgeBaseModel to domain KnowledgeBase aggregate root."""
        documents = [
            Document(
                id=DocumentId(d.id),
                file_name=d.file_name,
                metadata=DocumentMetadata(
                    file_type=d.file_type,
                    size_bytes=d.size_bytes,
                    source_url=d.source_url,
                    mime_type=d.mime_type,
                    tags=d.tags_json,
                ),
                status=DocumentStatus(DocumentStatusType(d.status)),
                created_at=Timestamp(d.created_at),
                chunk_count=d.chunk_count,
                error_message=d.error_message,
            )
            for d in model.documents
        ]
        return KnowledgeBase(
            id=KnowledgeBaseId(model.id),
            workspace_id=WorkspaceId(model.workspace_id),
            name=model.name,
            description=model.description,
            status=KnowledgeBaseStatus(KBStatusType(model.status)),
            retrieval_policy=RetrievalPolicy(
                top_k=model.top_k,
                similarity_threshold=model.similarity_threshold,
                strategy=model.strategy,
                reranking_enabled=model.reranking_enabled,
            ),
            documents=documents,
            created_at=Timestamp(model.created_at),
            version=model.version,
        )
