"""
The one embedding configuration shared by indexing and querying.
"""

from __future__ import annotations

from processing.domain.value_objects.embedding_strategy import EmbeddingStrategy
from shared.config.settings import settings


def configured_embedding_strategy() -> EmbeddingStrategy:
    """Return the strategy selected by EMBEDDING_MODEL and EMBEDDING_DIMENSION."""
    return EmbeddingStrategy(
        model_name=settings.embedding_model, dimension=settings.embedding_dimension
    )
