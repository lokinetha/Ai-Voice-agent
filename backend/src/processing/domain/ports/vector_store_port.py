"""
VectorStorePort Interface for Processing Bounded Context.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class VectorHit:
    """A stored vector found by similarity search."""

    id: str
    score: float
    payload: dict[str, Any]


class VectorStorePort(ABC):
    """Abstract port for indexing and searching vector embeddings.

    Every payload contains ``document_id`` and ``chunk_ref``; together they identify a vector, so
    storing the same chunk again replaces it. ``filters`` match payload values by equality.
    """

    @abstractmethod
    async def ensure_collection(self, collection_name: str, dimension: int) -> None:
        """Create the collection if needed and check that it takes vectors of this size.

        Raises:
            VectorStoreError: If the collection holds vectors of another size.
        """
        ...

    @abstractmethod
    async def store_vectors(
        self,
        collection_name: str,
        vectors: list[list[float]],
        payloads: list[dict[str, Any]],
    ) -> list[str]:
        """Index vectors into target collection, creating it on first use.

        Args:
            collection_name: Target vector store collection name.
            vectors: List of embedding vector float arrays.
            payloads: List of associated metadata dictionaries.

        Returns:
            List of vector reference IDs, in input order.

        Raises:
            VectorStoreError: If the vectors could not be stored.
        """
        ...

    @abstractmethod
    async def has_vectors(self, collection_name: str) -> bool:
        """Tell whether a collection exists and contains anything to search."""
        ...

    @abstractmethod
    async def search(
        self,
        collection_name: str,
        vector: list[float],
        top_k: int,
        score_threshold: float | None = None,
        filters: dict[str, Any] | None = None,
    ) -> list[VectorHit]:
        """Find the vectors most similar to ``vector`` by cosine similarity, best first.

        Args:
            collection_name: Collection to search; a missing one yields no hits.
            vector: Query embedding.
            top_k: Maximum number of hits.
            score_threshold: Minimum cosine similarity.
            filters: Payload values the hits must have.
        """
        ...

    @abstractmethod
    async def delete(self, collection_name: str, filters: dict[str, Any]) -> None:
        """Delete all vectors whose payload matches ``filters``.

        Args:
            collection_name: Collection to delete from; a missing one is not an error.
            filters: Payload values to match; must not be empty.
        """
        ...
