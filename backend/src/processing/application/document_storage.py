"""
Where the processing context keeps a document's file and vectors.

Locations are always derived from the registered document. They are never accepted from a client,
which could otherwise name another tenant's file.
"""

from __future__ import annotations

from processing.domain.ports.knowledge_catalog_port import CatalogDocument


def file_location(document: CatalogDocument) -> tuple[str, str]:
    """Return the object storage bucket and key of the uploaded file."""
    return f"workspace-{document.workspace_id}", f"{document.kb_id}/{document.document_id}"


def vector_collection(workspace_id: str) -> str:
    """Return the vector store collection of a workspace."""
    return f"workspace-{workspace_id}"
