"""
KnowledgeCatalogPort Interface for Processing Bounded Context.

Gives processing read access to the documents of the Knowledge context and lets it report the
outcome, without depending on the KnowledgeBase aggregate.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class CatalogKnowledgeBase:
    """Read-only view of a knowledge base."""

    kb_id: str
    workspace_id: str
    top_k: int
    similarity_threshold: float
    document_ids: tuple[str, ...]


@dataclass(frozen=True)
class CatalogDocument:
    """Read-only view of a registered document."""

    document_id: str
    kb_id: str
    workspace_id: str
    file_name: str
    file_type: str
    chunk_count: int


@dataclass(frozen=True)
class IndexedChunk:
    """A chunk of text together with the vector that represents it."""

    text: str
    vector_id: str


class KnowledgeCatalogPort(ABC):
    """Abstract port to the document catalog. Writes take part in the caller's transaction."""

    @abstractmethod
    async def get_knowledge_base(self, kb_id: str) -> CatalogKnowledgeBase | None:
        """Look up a knowledge base."""
        ...

    @abstractmethod
    async def get_document(self, document_id: str) -> CatalogDocument | None:
        """Look up a document."""
        ...

    @abstractmethod
    async def mark_processing(self, document: CatalogDocument) -> bool:
        """Record that processing started. False if the document no longer exists."""
        ...

    @abstractmethod
    async def mark_indexed(self, document: CatalogDocument, chunks: Sequence[IndexedChunk]) -> bool:
        """Record success and the resulting chunks. False if the document no longer exists."""
        ...

    @abstractmethod
    async def mark_failed(self, document: CatalogDocument, reason: str) -> bool:
        """Record failure and its reason. False if the document no longer exists."""
        ...

    @abstractmethod
    async def finish_reindex(self, kb_id: str) -> None:
        """Record that all documents of a knowledge base were processed again."""
        ...
