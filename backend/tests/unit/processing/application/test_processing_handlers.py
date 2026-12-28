"""
Unit tests for Processing Application Command and Query Handlers.
"""

from __future__ import annotations

import unittest
from collections.abc import Sequence
from typing import Self

from processing.application.commands.chunk_document import (
    ChunkDocumentCommand,
    ChunkDocumentHandler,
)
from processing.application.commands.generate_embeddings import (
    GenerateEmbeddingsCommand,
    GenerateEmbeddingsHandler,
)
from processing.application.commands.process_document import (
    ProcessDocumentCommand,
    ProcessDocumentHandler,
)
from processing.application.commands.process_knowledge_base import (
    ProcessKnowledgeBaseCommand,
    ProcessKnowledgeBaseHandler,
)
from processing.application.commands.purge_document import (
    PurgeDocumentCommand,
    PurgeDocumentHandler,
)
from processing.application.queries.get_processing_job import (
    GetProcessingJobHandler,
    GetProcessingJobQuery,
)
from processing.application.queries.list_processing_jobs import (
    ListProcessingJobsHandler,
    ListProcessingJobsQuery,
)
from processing.application.queries.search_knowledge import (
    SearchKnowledgeHandler,
    SearchKnowledgeQuery,
)
from processing.domain.entities.processing_job import ProcessingJob
from processing.domain.errors import EmbeddingProviderError, VectorStoreError
from processing.domain.ports.knowledge_catalog_port import (
    CatalogDocument,
    CatalogKnowledgeBase,
    IndexedChunk,
    KnowledgeCatalogPort,
)
from processing.domain.repositories.processing_job_repository import (
    ProcessingJobRepository,
)
from processing.domain.value_objects.embedding_strategy import EmbeddingStrategy
from processing.infrastructure.adapters.chunking_adapter import ChunkingAdapter
from processing.infrastructure.adapters.document_parser_adapter import (
    DocumentParserAdapter,
)
from processing.infrastructure.adapters.embedding_adapter import EmbeddingAdapter
from processing.infrastructure.adapters.object_storage_adapter import (
    ObjectStorageAdapter,
)
from processing.infrastructure.adapters.vector_store_adapter import (
    VectorStoreAdapter,
)
from shared.kernel.domain_event import DomainEvent
from shared.kernel.specification import Specification
from shared.kernel.unit_of_work import UnitOfWork
from shared.kernel.value_objects import DocumentId, EntityId, WorkspaceId


class InMemoryProcessingJobRepository(ProcessingJobRepository):
    """In-memory test double for ProcessingJobRepository."""

    def __init__(self) -> None:
        self.store: dict[str, ProcessingJob] = {}

    async def get_by_id(self, id: EntityId) -> ProcessingJob | None:
        return self.store.get(str(id.value))

    async def find_by_workspace(self, workspace_id: WorkspaceId) -> list[ProcessingJob]:
        return [j for j in self.store.values() if j.workspace_id == workspace_id]

    async def find_by_document(self, document_id: DocumentId) -> list[ProcessingJob]:
        return [j for j in self.store.values() if j.document_id == document_id]

    async def save(self, aggregate: ProcessingJob) -> None:
        self.store[str(aggregate.id.value)] = aggregate

    async def delete(self, aggregate: ProcessingJob) -> None:
        self.store.pop(str(aggregate.id.value), None)

    async def find(self, spec: Specification[ProcessingJob]) -> list[ProcessingJob]:
        return [j for j in self.store.values() if spec.is_satisfied_by(j)]

    async def count(self, spec: Specification[ProcessingJob]) -> int:
        return len(await self.find(spec))


class FakeKnowledgeCatalog(KnowledgeCatalogPort):
    """In-memory test double for KnowledgeCatalogPort with one knowledge base ``kb-1``."""

    def __init__(self, *documents: CatalogDocument) -> None:
        self.documents = {d.document_id: d for d in documents}
        self.states: dict[str, str] = {}
        self.errors: dict[str, str] = {}
        self.chunks: dict[str, list[IndexedChunk]] = {}
        self.reindexed: list[str] = []

    async def get_knowledge_base(self, kb_id: str) -> CatalogKnowledgeBase | None:
        if kb_id != "kb-1":
            return None
        return CatalogKnowledgeBase(
            kb_id=kb_id,
            workspace_id="ws-1",
            top_k=2,
            similarity_threshold=0.1,
            document_ids=tuple(self.documents),
        )

    async def get_document(self, document_id: str) -> CatalogDocument | None:
        return self.documents.get(document_id)

    async def mark_processing(self, document: CatalogDocument) -> bool:
        return self._set(document, "PROCESSING")

    async def mark_indexed(self, document: CatalogDocument, chunks: Sequence[IndexedChunk]) -> bool:
        self.chunks[document.document_id] = list(chunks)
        return self._set(document, "INDEXED")

    async def mark_failed(self, document: CatalogDocument, reason: str) -> bool:
        self.errors[document.document_id] = reason
        return self._set(document, "FAILED")

    async def finish_reindex(self, kb_id: str) -> None:
        self.reindexed.append(kb_id)

    def _set(self, document: CatalogDocument, state: str) -> bool:
        self.states[document.document_id] = state
        return document.document_id in self.documents


def catalog_document(document_id: str = "doc-1", chunk_count: int = 0) -> CatalogDocument:
    return CatalogDocument(
        document_id=document_id,
        kb_id="kb-1",
        workspace_id="ws-1",
        file_name=f"{document_id}.txt",
        file_type="txt",
        chunk_count=chunk_count,
    )


class DummyUnitOfWork(UnitOfWork):
    """Test double for UnitOfWork."""

    def __init__(self) -> None:
        self.committed = False

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object | None,
    ) -> None:
        pass

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        pass

    def collect_events(self) -> list[DomainEvent]:
        return []


COLLECTION = "workspace-ws-1"


class TestProcessingHandlers(unittest.IsolatedAsyncioTestCase):
    """Tests for Processing CQRS Handlers."""

    def setUp(self) -> None:
        self.repo = InMemoryProcessingJobRepository()
        self.uow = DummyUnitOfWork()
        self.catalog = FakeKnowledgeCatalog(catalog_document())
        self.storage = ObjectStorageAdapter()
        self.chunking = ChunkingAdapter()
        self.embedding = EmbeddingAdapter()
        self.vectors = VectorStoreAdapter()
        self.strategy = EmbeddingStrategy(dimension=512)
        self.process = ProcessDocumentHandler(
            job_repository=self.repo,
            knowledge_catalog_port=self.catalog,
            object_storage_port=self.storage,
            parser_port=DocumentParserAdapter(),
            chunking_port=self.chunking,
            embedding_port=self.embedding,
            vector_store_port=self.vectors,
            embedding_strategy=self.strategy,
            unit_of_work=self.uow,
        )

    async def _upload(self, content: bytes, document_id: str = "doc-1", **options: int):
        result = await self.process.handle(
            ProcessDocumentCommand(
                workspace_id="ws-1", document_id=document_id, content=content, **options
            )
        )
        self.assertTrue(result.is_success)
        return result.value

    async def _stored(self, text: str) -> list:
        vector = await self.embedding.embed_query(text, self.strategy)
        return await self.vectors.search(COLLECTION, vector, top_k=100)

    async def test_process_document_end_to_end(self) -> None:
        job = await self._upload(
            b"First sentence here. Second sentence here. Third sentence here.",
            chunk_size=25,
            chunk_overlap=0,
        )
        self.assertEqual(job.status, "COMPLETED")
        self.assertEqual({t.status for t in job.tasks}, {"COMPLETED"})
        self.assertEqual(job.chunk_references, ("chunk-1", "chunk-2", "chunk-3"))
        self.assertEqual(self.catalog.states["doc-1"], "INDEXED")
        chunks = self.catalog.chunks["doc-1"]
        self.assertEqual([c.vector_id for c in chunks], list(job.vector_references))

        [best, *_] = await self._stored("second")
        self.assertEqual(
            best.payload,
            {
                "document_id": "doc-1",
                "kb_id": "kb-1",
                "chunk_ref": "chunk-2",
                "text": "Second sentence here.",
                "file_name": "doc-1.txt",
            },
        )

        fetched = await GetProcessingJobHandler(self.repo).handle(
            GetProcessingJobQuery(job_id=job.id)
        )
        self.assertEqual(fetched.value.id, job.id)

    async def test_reprocessing_uses_the_stored_file_and_leaves_no_old_vectors(self) -> None:
        first = await self._upload(b"One two. " * 20, chunk_size=20, chunk_overlap=0)
        self.assertGreater(len(first.vector_references), 5)
        again = await self.process.handle(
            ProcessDocumentCommand(workspace_id="ws-1", document_id="doc-1", chunk_size=1000)
        )
        self.assertEqual(again.value.status, "COMPLETED")
        self.assertEqual(len(await self._stored("one two")), 1)

    async def test_processing_fails_without_a_file(self) -> None:
        result = await self.process.handle(
            ProcessDocumentCommand(workspace_id="ws-1", document_id="doc-1")
        )
        self.assertEqual(result.value.status, "FAILED")
        self.assertEqual(result.value.error_message, "No file was uploaded for this document")
        self.assertEqual(self.catalog.states["doc-1"], "FAILED")
        self.assertEqual(
            [t.status for t in result.value.tasks], ["FAILED", "PENDING", "PENDING", "PENDING"]
        )

    async def test_documents_of_other_workspaces_are_not_found(self) -> None:
        for workspace_id, document_id in (("ws-2", "doc-1"), ("ws-1", "missing")):
            result = await self.process.handle(
                ProcessDocumentCommand(workspace_id=workspace_id, document_id=document_id)
            )
            self.assertEqual(result.error.code, "NOT_FOUND")
        self.assertEqual(self.repo.store, {})

    async def test_invalid_chunking_is_refused_before_anything_changes(self) -> None:
        result = await self.process.handle(
            ProcessDocumentCommand("ws-1", "doc-1", b"text", chunk_size=10, chunk_overlap=20)
        )
        self.assertEqual(result.error.code, "VALIDATION_ERROR")
        self.assertEqual(self.catalog.states, {})

    async def test_failed_reprocessing_says_which_version_is_in_use(self) -> None:
        await self._upload(b"Original text")
        self.catalog.documents["doc-1"] = catalog_document(chunk_count=1)

        async def no_embeddings(*args):
            raise EmbeddingProviderError("No quota.")

        self.embedding.generate_embeddings = no_embeddings
        job = await self._upload(b"New text")
        self.assertEqual(job.status, "FAILED")
        self.assertEqual(
            job.error_message, "No quota. The previously indexed version is still in use."
        )
        self.assertEqual([h.payload["text"] for h in await self._stored("text")], ["Original text"])

    async def test_failure_while_replacing_vectors_makes_no_claim_about_the_old_version(self) -> None:
        self.catalog.documents["doc-1"] = catalog_document(chunk_count=1)

        async def down(**kwargs):
            raise VectorStoreError("Down")

        self.vectors.store_vectors = down
        job = await self._upload(b"New text")
        self.assertEqual(job.error_message, "Down")
        self.assertEqual(job.tasks[3].status, "FAILED")

    async def test_changed_dimension_leaves_the_old_vectors_in_place(self) -> None:
        await self._upload(b"Original text")
        self.catalog.documents["doc-1"] = catalog_document(chunk_count=1)
        self.process._embedding_strategy = EmbeddingStrategy(dimension=256)
        job = await self._upload(b"New text")
        self.assertEqual(job.status, "FAILED")
        self.assertIn("EMBEDDING_DIMENSION is 256. Restore the setting", job.error_message)
        self.assertEqual([h.payload["text"] for h in await self._stored("text")], ["Original text"])

    async def test_unexpected_errors_are_logged_but_not_exposed(self) -> None:
        async def broken(*args):
            raise RuntimeError("secret internals")

        self.embedding.generate_embeddings = broken
        with self.assertLogs("processing", level="ERROR"):
            job = await self._upload(b"Text")
        self.assertEqual(job.status, "FAILED")
        self.assertNotIn("secret", job.error_message)

    async def test_document_deleted_during_processing_is_cleaned_up(self) -> None:
        original = self.embedding.generate_embeddings

        async def delete_meanwhile(texts, strategy):
            self.catalog.documents.clear()
            return await original(texts, strategy)

        self.embedding.generate_embeddings = delete_meanwhile
        job = await self._upload(b"Text")
        self.assertEqual(job.status, "FAILED")
        self.assertFalse(await self.vectors.has_vectors(COLLECTION))
        self.assertEqual(self.storage._objects, {})

    async def test_reindexing_continues_after_a_failed_document(self) -> None:
        self.catalog.documents["doc-2"] = catalog_document("doc-2")
        await self.storage.store_object("workspace-ws-1", "kb-1/doc-2", b"Second file")
        handler = ProcessKnowledgeBaseHandler(self.catalog, self.process, self.uow)
        self.assertTrue((await handler.handle(ProcessKnowledgeBaseCommand("kb-1"))).is_success)
        self.assertEqual(self.catalog.states, {"doc-1": "FAILED", "doc-2": "INDEXED"})
        self.assertEqual(self.catalog.reindexed, ["kb-1"])
        missing = await handler.handle(ProcessKnowledgeBaseCommand("kb-2"))
        self.assertEqual(missing.error.code, "NOT_FOUND")

    async def test_purge_removes_vectors_and_file(self) -> None:
        await self._upload(b"Text")
        handler = PurgeDocumentHandler(self.catalog, self.storage, self.vectors)
        wrong_kb = await handler.handle(PurgeDocumentCommand("kb-2", "doc-1"))
        self.assertEqual(wrong_kb.error.code, "NOT_FOUND")
        self.assertTrue(await self.vectors.has_vectors(COLLECTION))

        for _ in range(2):
            result = await handler.handle(PurgeDocumentCommand("kb-1", "doc-1"))
            self.assertTrue(result.is_success)
        self.assertFalse(await self.vectors.has_vectors(COLLECTION))
        self.assertEqual(self.storage._objects, {})

    async def test_search_applies_the_knowledge_base_policy(self) -> None:
        for number in range(4):
            document_id = f"doc-{number}"
            self.catalog.documents[document_id] = catalog_document(document_id)
            await self._upload(f"refund rule {number}".encode(), document_id)
        handler = SearchKnowledgeHandler(self.catalog, self.embedding, self.vectors, self.strategy)

        hits = (await handler.handle(SearchKnowledgeQuery("kb-1", "refund rule 3"))).value
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0].text, "refund rule 3")
        self.assertEqual(hits[0].document_id, "doc-3")
        self.assertAlmostEqual(hits[0].score, 1.0)
        more = await handler.handle(SearchKnowledgeQuery("kb-1", "refund", top_k=10))
        self.assertEqual(len(more.value), 4)
        self.assertEqual((await handler.handle(SearchKnowledgeQuery("kb-1", "zebra"))).value, ())

    async def test_search_reports_failures_and_skips_embedding_without_vectors(self) -> None:
        async def broken(*args):
            raise EmbeddingProviderError("Down")

        self.embedding.embed_query = broken
        handler = SearchKnowledgeHandler(self.catalog, self.embedding, self.vectors, self.strategy)
        self.assertEqual((await handler.handle(SearchKnowledgeQuery("kb-1", "x"))).value, ())
        await self._upload(b"Text")
        for query, code in (
            (SearchKnowledgeQuery("kb-1", "x"), "LLM_PROVIDER_ERROR"),
            (SearchKnowledgeQuery("kb-1", "  "), "VALIDATION_ERROR"),
            (SearchKnowledgeQuery("kb-2", "x"), "NOT_FOUND"),
        ):
            self.assertEqual((await handler.handle(query)).error.code, code)

    async def test_chunk_document_handler(self) -> None:
        handler = ChunkDocumentHandler(self.chunking)
        result = await handler.handle(
            ChunkDocumentCommand(
                text="Line one text. Line two text. Line three text.", chunk_size=20, chunk_overlap=5
            )
        )
        self.assertTrue(result.is_success)
        self.assertGreater(len(result.value), 1)

    async def test_generate_embeddings_handler(self) -> None:
        handler = GenerateEmbeddingsHandler(self.embedding, EmbeddingStrategy(dimension=128))
        result = await handler.handle(
            GenerateEmbeddingsCommand(texts=("Chunk one text", "Chunk two text"))
        )
        self.assertTrue(result.is_success)
        self.assertEqual([len(v) for v in result.value], [128, 128])

    async def test_list_processing_jobs(self) -> None:
        await self._upload(b"One")
        await self._upload(b"Two")
        handler = ListProcessingJobsHandler(self.repo)
        listed = await handler.handle(ListProcessingJobsQuery(workspace_id="ws-1"))
        self.assertEqual(len(listed.value), 2)


if __name__ == "__main__":
    unittest.main()
