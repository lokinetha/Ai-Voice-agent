"""
ProcessDocument Command and CommandHandler.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from shared.kernel.cqrs import Command, CommandHandler
from shared.kernel.result import Error, Result
from shared.kernel.unit_of_work import UnitOfWork
from shared.kernel.value_objects import DocumentId, WorkspaceId

from processing.application.document_storage import file_location, vector_collection
from processing.application.dto.processing_dto import ProcessingJobDTO
from processing.application.mappers.processing_job_mapper import (
    ProcessingJobMapper,
)
from processing.domain.entities.processing_job import ProcessingJob
from processing.domain.errors import ObjectNotFoundError, ProcessingError
from processing.domain.factories.processing_job_factory import (
    ProcessingJobFactory,
)
from processing.domain.ports.chunking_port import ChunkingPort
from processing.domain.ports.document_parser_port import DocumentParserPort
from processing.domain.ports.embedding_port import EmbeddingPort
from processing.domain.ports.knowledge_catalog_port import (
    CatalogDocument,
    IndexedChunk,
    KnowledgeCatalogPort,
)
from processing.domain.ports.object_storage_port import ObjectStoragePort
from processing.domain.ports.vector_store_port import VectorStorePort
from processing.domain.repositories.processing_job_repository import (
    ProcessingJobRepository,
)
from processing.domain.value_objects.chunking_strategy import ChunkingStrategy
from processing.domain.value_objects.embedding_strategy import EmbeddingStrategy
from processing.domain.value_objects.processing_result import ProcessingResult
from processing.domain.value_objects.processing_task_type import TaskCategory

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProcessDocumentCommand(Command):
    """Command requesting that a registered document is made searchable.

    ``content`` is the file of a new upload. Without it, the stored file is processed again.
    """

    workspace_id: str
    document_id: str
    content: bytes | None = None
    chunk_size: int = ChunkingStrategy.chunk_size
    chunk_overlap: int = ChunkingStrategy.chunk_overlap


class ProcessDocumentHandler(CommandHandler[ProcessDocumentCommand, ProcessingJobDTO]):
    """Handler executing the full document processing pipeline via ports.

    A document that cannot be processed is not a failed command: the job and the document end
    as FAILED with the reason, and the job is returned.
    """

    def __init__(
        self,
        job_repository: ProcessingJobRepository,
        knowledge_catalog_port: KnowledgeCatalogPort,
        object_storage_port: ObjectStoragePort,
        parser_port: DocumentParserPort,
        chunking_port: ChunkingPort,
        embedding_port: EmbeddingPort,
        vector_store_port: VectorStorePort,
        embedding_strategy: EmbeddingStrategy,
        unit_of_work: UnitOfWork,
    ) -> None:
        self._repo = job_repository
        self._catalog = knowledge_catalog_port
        self._storage = object_storage_port
        self._parser = parser_port
        self._chunking = chunking_port
        self._embedding = embedding_port
        self._vector_store = vector_store_port
        self._embedding_strategy = embedding_strategy
        self._uow = unit_of_work

    async def handle(self, command: ProcessDocumentCommand) -> Result[ProcessingJobDTO]:
        """Execute end-to-end document processing pipeline."""
        try:
            chunking_strategy = ChunkingStrategy(
                chunk_size=command.chunk_size, chunk_overlap=command.chunk_overlap
            )
        except ValueError as err:
            return Result.fail(Error("VALIDATION_ERROR", str(err)))

        document = await self._catalog.get_document(command.document_id)
        if document is None or document.workspace_id != command.workspace_id:
            return Result.fail(Error("NOT_FOUND", f"Document '{command.document_id}' not found"))

        job = ProcessingJobFactory.create(
            workspace_id=WorkspaceId(document.workspace_id),
            document_id=DocumentId(document.document_id),
            chunking_strategy=chunking_strategy,
            embedding_strategy=self._embedding_strategy,
        )
        job.start()
        async with self._uow:
            await self._repo.save(job)
            await self._catalog.mark_processing(document)
            await self._uow.commit()

        # The transaction is closed: parsing and embedding can take minutes.
        chunks: list[IndexedChunk] = []
        failure = ""
        try:
            chunks = await self._index(job, document, command.content)
        except ProcessingError as err:
            failure = str(err)
        except Exception:
            logger.exception("Processing document %s failed", document.document_id)
            failure = "An unexpected error occurred while processing the document"

        indexing_started = not job.task(TaskCategory.INDEXING).status.is_pending
        if failure and document.chunk_count and not indexing_started:
            failure = f"{failure.rstrip('.')}. The previously indexed version is still in use."

        async with self._uow:
            if failure:
                exists = await self._catalog.mark_failed(document, failure)
            else:
                exists = await self._catalog.mark_indexed(document, chunks)
            if not exists:
                failure = "The document was deleted while it was being processed"

            if failure:
                job.fail_job(failure)
            else:
                job.complete_job(
                    chunk_refs=[_chunk_ref(i) for i in range(len(chunks))],
                    vector_refs=[chunk.vector_id for chunk in chunks],
                )
            await self._repo.save(job)
            await self._uow.commit()

        if not exists:
            await self._discard(document)
        return Result.ok(ProcessingJobMapper.to_dto(job))

    async def _index(
        self, job: ProcessingJob, document: CatalogDocument, content: bytes | None
    ) -> list[IndexedChunk]:
        """Run the pipeline steps, recording each on the job."""
        started = time.perf_counter()

        def finish(category: TaskCategory, output_count: int, **metadata: int) -> None:
            nonlocal started
            now = time.perf_counter()
            job.complete_task(
                category,
                ProcessingResult(
                    output_count=output_count,
                    execution_time_seconds=now - started,
                    metadata=metadata,
                ),
            )
            started = now

        bucket, key = file_location(document)
        if content is None:
            try:
                content = await self._storage.fetch_object(bucket, key)
            except ObjectNotFoundError:
                raise ProcessingError("No file was uploaded for this document") from None
        else:
            await self._storage.store_object(bucket, key, content)
        text = await self._parser.parse_document(content, document.file_type)
        finish(TaskCategory.PARSING, 1, character_count=len(text))

        texts = await self._chunking.chunk_text(text, job.chunking_strategy)
        finish(TaskCategory.CHUNKING, len(texts))

        vectors = await self._embedding.generate_embeddings(texts, job.embedding_strategy)
        finish(TaskCategory.EMBEDDING, len(vectors), dimension=job.embedding_strategy.dimension)

        # Old vectors go only now that the new ones are ready; a shorter document would
        # otherwise leave some behind.
        collection = vector_collection(document.workspace_id)
        if vectors:
            await self._vector_store.ensure_collection(collection, len(vectors[0]))
        await self._vector_store.delete(collection, {"document_id": document.document_id})
        vector_ids = await self._vector_store.store_vectors(
            collection_name=collection,
            vectors=vectors,
            payloads=[
                {
                    "document_id": document.document_id,
                    "kb_id": document.kb_id,
                    "chunk_ref": _chunk_ref(i),
                    "text": chunk,
                    "file_name": document.file_name,
                }
                for i, chunk in enumerate(texts)
            ],
        )
        finish(TaskCategory.INDEXING, len(vector_ids))
        return [
            IndexedChunk(text=chunk, vector_id=id_)
            for chunk, id_ in zip(texts, vector_ids, strict=True)
        ]

    async def _discard(self, document: CatalogDocument) -> None:
        """Remove what was written for a document that was deleted in the meantime."""
        try:
            await self._vector_store.delete(
                vector_collection(document.workspace_id), {"document_id": document.document_id}
            )
            await self._storage.delete_object(*file_location(document))
        except Exception:
            logger.exception("Cleaning up deleted document %s failed", document.document_id)


def _chunk_ref(index: int) -> str:
    return f"chunk-{index + 1}"
