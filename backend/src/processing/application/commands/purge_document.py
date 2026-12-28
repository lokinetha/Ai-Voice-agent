"""
PurgeDocument Command and CommandHandler.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.kernel.cqrs import Command, CommandHandler
from shared.kernel.result import Error, Result

from processing.application.document_storage import file_location, vector_collection
from processing.domain.errors import VectorStoreError
from processing.domain.ports.knowledge_catalog_port import KnowledgeCatalogPort
from processing.domain.ports.object_storage_port import ObjectStoragePort
from processing.domain.ports.vector_store_port import VectorStorePort


@dataclass(frozen=True)
class PurgeDocumentCommand(Command):
    """Command requesting removal of a document's vectors and file."""

    kb_id: str
    document_id: str


class PurgeDocumentHandler(CommandHandler[PurgeDocumentCommand, None]):
    """Handler removing what processing stored for a document.

    Runs before the document itself is deleted: if it fails, the document is still listed and
    deleting it can be repeated.
    """

    def __init__(
        self,
        knowledge_catalog_port: KnowledgeCatalogPort,
        object_storage_port: ObjectStoragePort,
        vector_store_port: VectorStorePort,
    ) -> None:
        self._catalog = knowledge_catalog_port
        self._storage = object_storage_port
        self._vector_store = vector_store_port

    async def handle(self, command: PurgeDocumentCommand) -> Result[None]:
        """Delete vectors first, so agents stop using the document immediately."""
        document = await self._catalog.get_document(command.document_id)
        if document is None or document.kb_id != command.kb_id:
            return Result.fail(Error("NOT_FOUND", f"Document '{command.document_id}' not found"))

        try:
            await self._vector_store.delete(
                vector_collection(document.workspace_id), {"document_id": document.document_id}
            )
        except VectorStoreError as err:
            return Result.fail(Error("VECTOR_STORE_UNAVAILABLE", str(err)))
        await self._storage.delete_object(*file_location(document))
        return Result.ok(None)
