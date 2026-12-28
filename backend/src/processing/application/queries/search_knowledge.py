"""
SearchKnowledge Query and QueryHandler.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.kernel.cqrs import Query, QueryHandler
from shared.kernel.result import Error, Result

from processing.application.document_storage import vector_collection
from processing.application.dto.processing_dto import KnowledgePassageDTO
from processing.domain.errors import EmbeddingProviderError, VectorStoreError
from processing.domain.ports.embedding_port import EmbeddingPort
from processing.domain.ports.knowledge_catalog_port import KnowledgeCatalogPort
from processing.domain.ports.vector_store_port import VectorStorePort
from processing.domain.value_objects.embedding_strategy import EmbeddingStrategy


@dataclass(frozen=True)
class SearchKnowledgeQuery(Query):
    """Query requesting the passages of a knowledge base that answer a question."""

    kb_id: str
    text: str
    top_k: int | None = None


class SearchKnowledgeHandler(QueryHandler[SearchKnowledgeQuery, tuple[KnowledgePassageDTO, ...]]):
    """Handler executing SearchKnowledgeQuery with the knowledge base's retrieval policy."""

    def __init__(
        self,
        knowledge_catalog_port: KnowledgeCatalogPort,
        embedding_port: EmbeddingPort,
        vector_store_port: VectorStorePort,
        embedding_strategy: EmbeddingStrategy,
    ) -> None:
        self._catalog = knowledge_catalog_port
        self._embedding = embedding_port
        self._vector_store = vector_store_port
        self._embedding_strategy = embedding_strategy

    async def handle(self, query: SearchKnowledgeQuery) -> Result[tuple[KnowledgePassageDTO, ...]]:
        """Execute SearchKnowledgeQuery."""
        if not query.text.strip():
            return Result.fail(Error("VALIDATION_ERROR", "The query cannot be empty"))

        kb = await self._catalog.get_knowledge_base(query.kb_id)
        if kb is None:
            return Result.fail(Error("NOT_FOUND", f"KnowledgeBase '{query.kb_id}' not found"))

        collection = vector_collection(kb.workspace_id)
        try:
            if not await self._vector_store.has_vectors(collection):
                return Result.ok(())
            hits = await self._vector_store.search(
                collection,
                await self._embedding.embed_query(query.text, self._embedding_strategy),
                top_k=query.top_k or kb.top_k,
                score_threshold=kb.similarity_threshold,
                filters={"kb_id": kb.kb_id},
            )
        except EmbeddingProviderError as err:
            return Result.fail(Error("LLM_PROVIDER_ERROR", str(err)))
        except VectorStoreError as err:
            return Result.fail(Error("VECTOR_STORE_UNAVAILABLE", str(err)))

        return Result.ok(
            tuple(
                KnowledgePassageDTO(
                    text=hit.payload["text"],
                    score=hit.score,
                    document_id=hit.payload["document_id"],
                    file_name=hit.payload["file_name"],
                )
                for hit in hits
            )
        )
