"""
EmbeddingPort Interface for Processing Bounded Context.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from processing.domain.value_objects.embedding_strategy import EmbeddingStrategy


class EmbeddingPort(ABC):
    """Abstract port for generating dense embedding vectors.

    Vectors are only comparable when produced with the same strategy, so indexing and querying
    must use one shared ``EmbeddingStrategy``.
    """

    @abstractmethod
    async def generate_embeddings(
        self, texts: list[str], strategy: EmbeddingStrategy
    ) -> list[list[float]]:
        """Generate embedding vectors for text passages that will be searched.

        Args:
            texts: List of chunk text strings.
            strategy: EmbeddingStrategy parameters.

        Returns:
            List of float vector arrays.

        Raises:
            EmbeddingProviderError: If the embeddings could not be generated.
        """
        ...

    @abstractmethod
    async def embed_query(self, text: str, strategy: EmbeddingStrategy) -> list[float]:
        """Generate the embedding of a search query.

        Args:
            text: Question or search phrase.
            strategy: EmbeddingStrategy parameters used when indexing.

        Returns:
            Query vector.

        Raises:
            EmbeddingProviderError: If the embedding could not be generated.
        """
        ...
