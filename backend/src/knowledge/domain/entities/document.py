"""
Document Entity for Knowledge Bounded Context.

Represents a knowledge document file owned by KnowledgeBase aggregate.

A document can have thousands of chunks, so repositories load ``chunk_count`` but not the
chunks themselves; ``chunks`` holds only those added in memory since loading.
"""

from __future__ import annotations

from collections.abc import Sequence

from shared.kernel.entity import Entity
from shared.kernel.result import Result
from shared.kernel.value_objects import DocumentId, EntityId, Timestamp

from knowledge.domain.entities.chunk import Chunk
from knowledge.domain.value_objects.document_metadata import DocumentMetadata
from knowledge.domain.value_objects.document_status import DocumentStatus


class Document(Entity[DocumentId]):
    """Document Entity child of KnowledgeBase aggregate root."""

    def __init__(
        self,
        id: DocumentId,
        file_name: str,
        metadata: DocumentMetadata,
        status: DocumentStatus = DocumentStatus.pending(),
        chunks: Sequence[Chunk] = (),
        created_at: Timestamp | None = None,
        chunk_count: int | None = None,
        error_message: str = "",
    ) -> None:
        super().__init__(id=id, created_at=created_at)

        if not file_name or not isinstance(file_name, str) or not file_name.strip():
            raise ValueError("Document file_name cannot be empty")

        self._file_name = file_name.strip()
        self._metadata = metadata
        self._status = status
        self._chunks: dict[EntityId, Chunk] = {c.id: c for c in chunks}
        self._chunk_count = len(self._chunks) if chunk_count is None else chunk_count
        self._error_message = error_message

    @property
    def file_name(self) -> str:
        return self._file_name

    @property
    def metadata(self) -> DocumentMetadata:
        return self._metadata

    @property
    def status(self) -> DocumentStatus:
        return self._status

    @property
    def chunks(self) -> tuple[Chunk, ...]:
        return tuple(self._chunks.values())

    @property
    def chunk_count(self) -> int:
        return self._chunk_count

    @property
    def error_message(self) -> str:
        """Why the last processing attempt failed; empty unless the status is FAILED."""
        return self._error_message

    def add_chunk(self, chunk: Chunk) -> Result[None]:
        """Add chunk child entity to Document."""
        if chunk.id not in self._chunks:
            self._chunk_count += 1
        self._chunks[chunk.id] = chunk
        return Result.ok(None)

    def mark_processing(self) -> Result[None]:
        """Set document status to PROCESSING."""
        self._status = DocumentStatus.processing()
        self._error_message = ""
        return Result.ok(None)

    def mark_indexed(self, chunks: Sequence[Chunk]) -> Result[None]:
        """Set document status to INDEXED, replacing all previous chunks."""
        self._status = DocumentStatus.indexed()
        self._error_message = ""
        self._chunks = {c.id: c for c in chunks}
        self._chunk_count = len(self._chunks)
        return Result.ok(None)

    def mark_failed(self, reason: str) -> Result[None]:
        """Set document status to FAILED. Chunks of an earlier successful run are kept."""
        self._status = DocumentStatus.failed()
        self._error_message = reason
        return Result.ok(None)
