"""
Domain errors raised by Processing ports.

Their messages are shown to users as the reason a document failed, so they must be useful and
must never contain credentials or internal paths.
"""

from __future__ import annotations


class ProcessingError(Exception):
    """A processing step failed for a known reason."""


class ObjectNotFoundError(ProcessingError):
    """The requested object does not exist in object storage."""


class DocumentParsingError(ProcessingError):
    """No text could be extracted from a document."""


class EmbeddingProviderError(ProcessingError):
    """The embedding service failed."""


class VectorStoreError(ProcessingError):
    """The vector store failed."""
