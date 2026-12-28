"""
KnowledgeBaseRepository Domain Interface for Knowledge Bounded Context.

Extends generic Repository interface for KnowledgeBase aggregate root persistence operations.
"""

from __future__ import annotations

from abc import abstractmethod

from shared.kernel.repository import Repository
from shared.kernel.value_objects import DocumentId, KnowledgeBaseId, WorkspaceId

from knowledge.domain.entities.chunk import Chunk
from knowledge.domain.entities.knowledge_base import KnowledgeBase


class KnowledgeBaseRepository(Repository[KnowledgeBase, KnowledgeBaseId]):
    """Domain Repository Interface for KnowledgeBase Aggregate Root."""

    @abstractmethod
    async def get_for_update(self, kb_id: KnowledgeBaseId) -> KnowledgeBase | None:
        """Load the current KnowledgeBase and lock it until the transaction ends.

        Every change to an existing KnowledgeBase starts here. Documents are processed in
        parallel and all belong to one aggregate, so unlocked changes would overwrite each other.
        """
        ...

    @abstractmethod
    async def fail_interrupted_processing(self, reason: str) -> None:
        """Mark documents left in PROCESSING as FAILED and unfinished reindexing as DEGRADED.

        Only correct while nothing is being processed.
        """
        ...

    @abstractmethod
    async def find_by_document(self, document_id: DocumentId) -> KnowledgeBase | None:
        """Find the KnowledgeBase that contains a document."""
        ...

    @abstractmethod
    async def get_chunks(self, document_id: DocumentId) -> list[Chunk]:
        """Load the persisted chunks of a document in reading order."""
        ...

    @abstractmethod
    async def get_by_workspace_and_name(
        self, workspace_id: WorkspaceId, name: str
    ) -> KnowledgeBase | None:
        """Find KnowledgeBase by workspace ID and name string.

        Args:
            workspace_id: WorkspaceId value object.
            name: KnowledgeBase name string.

        Returns:
            KnowledgeBase aggregate root if found, or None.
        """
        ...

    @abstractmethod
    async def find_by_workspace(
        self, workspace_id: WorkspaceId
    ) -> list[KnowledgeBase]:
        """Find all KnowledgeBases belonging to target WorkspaceId.

        Args:
            workspace_id: WorkspaceId value object.

        Returns:
            List of matching KnowledgeBase aggregate roots.
        """
        ...
