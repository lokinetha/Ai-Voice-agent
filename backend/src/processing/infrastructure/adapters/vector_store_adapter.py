"""
VectorStoreAdapter implementing VectorStorePort in memory.
"""

from __future__ import annotations

import math
from typing import Any

from processing.domain.errors import VectorStoreError
from processing.domain.ports.vector_store_port import VectorHit, VectorStorePort
from processing.infrastructure.adapters.vector_identity import vector_id


class VectorStoreAdapter(VectorStorePort):
    """In-memory double for tests and development; deployments use QdrantVectorStoreAdapter.

    Search is an exact scan with real cosine similarity, so results rank as they would in
    Qdrant. Everything is lost when the process ends.
    """

    def __init__(self) -> None:
        self._collections: dict[str, dict[str, tuple[list[float], dict[str, Any]]]] = {}

    async def ensure_collection(self, collection_name: str, dimension: int) -> None:
        """Check the size of the stored vectors; collections need no creation here."""
        for vector, _ in self._collections.get(collection_name, {}).values():
            if len(vector) != dimension:
                raise VectorStoreError(
                    f"This workspace was indexed with {len(vector)}-dimensional embeddings, but "
                    f"EMBEDDING_DIMENSION is {dimension}. Restore the setting."
                )

    async def store_vectors(
        self,
        collection_name: str,
        vectors: list[list[float]],
        payloads: list[dict[str, Any]],
    ) -> list[str]:
        """Keep vectors for the lifetime of this instance."""
        collection = self._collections.setdefault(collection_name, {})
        ids = [vector_id(payload) for payload in payloads]
        for id_, vector, payload in zip(ids, vectors, payloads, strict=True):
            collection[id_] = (vector, payload)
        return ids

    async def has_vectors(self, collection_name: str) -> bool:
        """Tell whether anything is stored in the collection."""
        return bool(self._collections.get(collection_name))

    async def search(
        self,
        collection_name: str,
        vector: list[float],
        top_k: int,
        score_threshold: float | None = None,
        filters: dict[str, Any] | None = None,
    ) -> list[VectorHit]:
        """Compare the query with every stored vector."""
        hits = [
            VectorHit(id=id_, score=_cosine_similarity(vector, stored), payload=payload)
            for id_, (stored, payload) in self._collections.get(collection_name, {}).items()
            if _matches(payload, filters or {})
        ]
        if score_threshold is not None:
            hits = [hit for hit in hits if hit.score >= score_threshold]
        return sorted(hits, key=lambda hit: hit.score, reverse=True)[:top_k]

    async def delete(self, collection_name: str, filters: dict[str, Any]) -> None:
        """Forget all vectors whose payload matches."""
        if not filters:
            raise ValueError("Refusing to delete a whole collection")
        collection = self._collections.get(collection_name, {})
        for id_ in [i for i, (_, payload) in collection.items() if _matches(payload, filters)]:
            del collection[id_]


def _matches(payload: dict[str, Any], filters: dict[str, Any]) -> bool:
    return all(payload.get(key) == value for key, value in filters.items())


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    norms = math.hypot(*a) * math.hypot(*b)
    return math.sumprod(a, b) / norms if norms else 0.0
