"""
DocumentMetadata Value Object for Knowledge Bounded Context.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from shared.kernel.value_object import ValueObject

from knowledge.domain.value_objects.document_file_type import DocumentFileType


@dataclass(frozen=True)
class DocumentMetadata(ValueObject):
    """DocumentMetadata Value Object storing file properties and tags."""

    file_type: str
    size_bytes: int
    source_url: str | None = None
    mime_type: str = "application/octet-stream"
    tags: dict[str, Any] = field(default_factory=dict)

    def _validate(self) -> None:
        if not self.file_type or not isinstance(self.file_type, str):
            raise ValueError("file_type cannot be empty")
        if self.size_bytes < 0:
            raise ValueError("size_bytes cannot be negative")

    @classmethod
    def create(
        cls,
        file_type: str,
        size_bytes: int,
        source_url: str | None = None,
        mime_type: str | None = None,
        tags: dict[str, Any] | None = None,
    ) -> DocumentMetadata:
        """Factory method; without ``mime_type`` it is derived from the file type."""
        file_type = file_type.strip().lower().lstrip(".")
        if mime_type is None:
            is_known = file_type in DocumentFileType
            mime_type = (
                DocumentFileType(file_type).mime_type if is_known else "application/octet-stream"
            )
        return cls(
            file_type=file_type,
            size_bytes=size_bytes,
            source_url=source_url,
            mime_type=mime_type,
            tags=dict(tags) if tags else {},
        )
