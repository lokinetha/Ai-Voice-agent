"""
EmbeddingAdapter implementing EmbeddingPort without a model.
"""

from __future__ import annotations

import hashlib
import math

from processing.domain.ports.embedding_port import EmbeddingPort
from processing.domain.value_objects.embedding_strategy import EmbeddingStrategy

_PUNCTUATION = ".,!?;:\"'()[]।॥…"


class EmbeddingAdapter(EmbeddingPort):
    """Deterministic double for tests and offline development (EMBEDDING_PROVIDER=fake).

    Hashes words into vector positions, so texts are similar when they share words. It knows
    nothing about meaning; deployments use GeminiEmbeddingAdapter.
    """

    async def generate_embeddings(
        self, texts: list[str], strategy: EmbeddingStrategy
    ) -> list[list[float]]:
        """Embed passages by the words they contain."""
        return [_hash_words(text, strategy.dimension) for text in texts]

    async def embed_query(self, text: str, strategy: EmbeddingStrategy) -> list[float]:
        """Embed a query the same way as a passage."""
        return _hash_words(text, strategy.dimension)


def _hash_words(text: str, dimension: int) -> list[float]:
    vector = [0.0] * dimension
    for word in text.lower().split():
        digest = hashlib.sha256(word.strip(_PUNCTUATION).encode()).digest()
        vector[int.from_bytes(digest[:8]) % dimension] += 1.0
    norm = math.hypot(*vector)
    return [value / norm for value in vector] if norm else vector
