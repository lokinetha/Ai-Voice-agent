"""
VectorKnowledgeRetrievalAdapter implementing KnowledgeRetrievalPort.
"""

from __future__ import annotations

from knowledge.domain.value_objects.retrieval_policy import (
    DEFAULT_SIMILARITY_THRESHOLD,
)
from processing.application.document_storage import vector_collection
from processing.domain.ports.embedding_port import EmbeddingPort
from processing.domain.ports.vector_store_port import VectorStorePort
from processing.infrastructure.embedding_settings import (
    configured_embedding_strategy,
)

from agent_runtime.application.ports.knowledge_retrieval_port import (
    KnowledgeRetrievalPort,
)


class VectorKnowledgeRetrievalAdapter(KnowledgeRetrievalPort):
    """Finds passages for a live conversation in all knowledge bases of the workspace."""

    def __init__(self, embedding_port: EmbeddingPort, vector_store_port: VectorStorePort) -> None:
        self._embedding = embedding_port
        self._vector_store = vector_store_port

    async def retrieve_knowledge(
        self, workspace_id: str, query: str, top_k: int = 3
    ) -> list[str]:
        """Return the passages most relevant to what the customer said, best first."""
        collection = vector_collection(workspace_id)
        # Embedding a query costs a network round trip, which delays the agent's answer.
        if not query.strip() or not await self._vector_store.has_vectors(collection):
            return []

        hits = await self._vector_store.search(
            collection,
            await self._embedding.embed_query(query, configured_embedding_strategy()),
            top_k=top_k,
            score_threshold=DEFAULT_SIMILARITY_THRESHOLD,
        )
        return [hit.payload["text"] for hit in hits]
