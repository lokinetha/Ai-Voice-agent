"""
Integration tests for Processing adapters against the real Tesseract, Qdrant and Gemini.

Tests skip when their service is missing. The Gemini test costs quota, so it only runs with
RUN_GEMINI_TESTS=1.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import uuid
from contextlib import asynccontextmanager

import httpx
import pytest
from processing.domain.errors import DocumentParsingError, VectorStoreError
from processing.domain.value_objects.embedding_strategy import EmbeddingStrategy
from processing.infrastructure.adapters import tesseract_ocr_adapter
from processing.infrastructure.adapters.document_parser_adapter import (
    DocumentParserAdapter,
)
from processing.infrastructure.adapters.gemini_embedding_adapter import (
    GeminiEmbeddingAdapter,
)
from processing.infrastructure.adapters.qdrant_vector_store_adapter import (
    QdrantVectorStoreAdapter,
)
from processing.infrastructure.adapters.tesseract_ocr_adapter import (
    TesseractOCRAdapter,
)

from tests.integration.processing.sample_files import picture_of, scanned_pdf

QDRANT_URL = os.getenv("TEST_QDRANT_URL", "http://127.0.0.1:56333")

needs_tesseract = pytest.mark.skipif(not shutil.which("tesseract"), reason="needs Tesseract")


def qdrant_is_up() -> bool:
    try:
        return httpx.get(f"{QDRANT_URL}/readyz", timeout=2).is_success
    except httpx.HTTPError:
        return False


# ── Text recognition ──────────────────────────────────────────────────────


@needs_tesseract
@pytest.mark.parametrize(
    ("content", "file_type"),
    [
        (picture_of("Refund within seven days"), "png"),
        (picture_of("Refund within seven days", "JPEG"), "jpg"),
        (scanned_pdf("Refund within seven days"), "pdf"),
    ],
    ids=["png", "jpg", "scanned-pdf"],
)
def test_scanned_text_is_recognised(content, file_type):
    text = asyncio.run(DocumentParserAdapter().parse_document(content, file_type))
    assert text == "Refund within seven days"


@needs_tesseract
def test_blank_and_damaged_images_are_errors():
    for content, message in (
        (picture_of(""), "No readable text"),
        (picture_of("text")[:300], "damaged"),
        (b"not an image", "damaged"),
    ):
        with pytest.raises(DocumentParsingError, match=message):
            asyncio.run(DocumentParserAdapter().parse_document(content, "png"))


def test_missing_tesseract_is_explained(monkeypatch):
    monkeypatch.setattr(
        tesseract_ocr_adapter.pytesseract.pytesseract, "tesseract_cmd", "no-such-program"
    )
    with pytest.raises(DocumentParsingError, match="not installed on the server"):
        asyncio.run(TesseractOCRAdapter().extract_text_from_image(picture_of("text")))


# ── Qdrant ────────────────────────────────────────────────────────────────


@asynccontextmanager
async def qdrant():
    """A store and a collection name of its own, deleted afterwards."""
    store = QdrantVectorStoreAdapter(QDRANT_URL)
    name = f"vf-test-{uuid.uuid4().hex}"
    try:
        yield store, name
    finally:
        await store._client.delete_collection(name)
        await store.close()


def passage(document_id: str, number: int = 1, kb_id: str = "kb-1") -> dict[str, str]:
    return {
        "document_id": document_id,
        "kb_id": kb_id,
        "chunk_ref": f"chunk-{number}",
        "text": f"{document_id} {number} తెలుగు",
        "file_name": "a.txt",
    }


@pytest.mark.skipif(not qdrant_is_up(), reason=f"needs Qdrant at {QDRANT_URL}")
class TestQdrantVectorStoreAdapter:
    def test_store_search_filter_and_delete(self):
        async def run():
            async with qdrant() as (store, name):
                await store.ping()
                assert not await store.has_vectors(name)
                assert await store.search(name, [1, 0, 0], top_k=3) == []
                await store.delete(name, {"document_id": "a"})

                payloads = [passage("a"), passage("b"), passage("c", kb_id="kb-2")]
                vectors = [[1.0, 0.0, 0.0], [0.6, 0.8, 0.0], [0.9, 0.1, 0.0]]
                ids = await store.store_vectors(name, vectors, payloads)
                assert await store.has_vectors(name)

                hits = await store.search(name, [1, 0, 0], top_k=3)
                assert [h.payload["document_id"] for h in hits] == ["a", "c", "b"]
                assert hits[0].id == ids[0]
                assert hits[0].payload == payloads[0]
                assert hits[0].score == pytest.approx(1.0)
                assert hits[2].score == pytest.approx(0.6)

                assert len(await store.search(name, [1, 0, 0], top_k=1)) == 1
                close = await store.search(name, [1, 0, 0], top_k=3, score_threshold=0.7)
                assert len(close) == 2
                own = await store.search(name, [1, 0, 0], top_k=3, filters={"kb_id": "kb-1"})
                assert [h.payload["document_id"] for h in own] == ["a", "b"]

                await store.delete(name, {"document_id": "a"})
                left = await store.search(name, [1, 0, 0], top_k=3)
                assert [h.payload["document_id"] for h in left] == ["c", "b"]
                with pytest.raises(ValueError):
                    await store.delete(name, {})

        asyncio.run(run())

    def test_storing_a_chunk_again_replaces_it(self):
        async def run():
            async with qdrant() as (store, name):
                first = await store.store_vectors(name, [[1.0, 0.0]], [passage("a")])
                second = await store.store_vectors(name, [[0.0, 1.0]], [passage("a")])
                assert first == second
                [hit] = await store.search(name, [0, 1], top_k=5)
                assert hit.score == pytest.approx(1.0)

        asyncio.run(run())

    def test_many_vectors_and_parallel_first_uploads(self):
        async def run():
            async with qdrant() as (store, name):
                await asyncio.gather(
                    *(
                        store.store_vectors(
                            name,
                            [[1.0, float(i)] for i in range(450)],
                            [passage(document_id, i) for i in range(450)],
                        )
                        for document_id in "abcd"
                    )
                )
                count = await store._client.count(name, exact=True)
                assert count.count == 1800

        asyncio.run(run())

    def test_changed_dimension_is_explained(self):
        async def run():
            async with qdrant() as (store, name):
                await store.store_vectors(name, [[1.0, 0.0]], [passage("a")])
                with pytest.raises(VectorStoreError, match="EMBEDDING_DIMENSION is 3"):
                    await store.store_vectors(name, [[1.0, 0.0, 0.0]], [passage("b")])
                with pytest.raises(VectorStoreError, match="EMBEDDING_DIMENSION is 3"):
                    await store.ensure_collection(name, 3)
                await store.ensure_collection(name, 2)
                assert await store.has_vectors(name)

        asyncio.run(run())


def test_unreachable_qdrant_is_reported_without_internals():
    async def run():
        store = QdrantVectorStoreAdapter("http://127.0.0.1:1")
        for call in (
            store.has_vectors("x"),
            store.ensure_collection("x", 1),
            store.search("x", [1.0], top_k=1),
            store.store_vectors("x", [[1.0]], [passage("a")]),
            store.delete("x", {"document_id": "a"}),
        ):
            with pytest.raises(VectorStoreError, match="^The vector database is not available"):
                await call
        with pytest.raises(Exception):  # noqa: B017 - any error means "not ready"
            await store.ping()
        await store.close()

    asyncio.run(run())


# ── Gemini ────────────────────────────────────────────────────────────────


@pytest.mark.skipif(os.getenv("RUN_GEMINI_TESTS") != "1", reason="set RUN_GEMINI_TESTS=1")
def test_gemini_finds_the_answer_to_a_telugu_question_in_english_text():
    from knowledge.domain.value_objects.retrieval_policy import DEFAULT_SIMILARITY_THRESHOLD
    from shared.config.settings import settings

    async def run():
        strategy = EmbeddingStrategy(
            model_name=settings.embedding_model, dimension=settings.embedding_dimension
        )
        adapter = GeminiEmbeddingAdapter(settings.gemini_api_key, settings.embedding_model)
        refund, hours = await adapter.generate_embeddings(
            [
                "Customers can get a full refund within seven days of purchase.",
                "The office is open from Monday to Saturday, 9 am to 6 pm.",
            ],
            strategy,
        )
        question = await adapter.embed_query("డబ్బు వాపసు ఎప్పటి వరకు తీసుకోవచ్చు?", strategy)
        await adapter.close()

        def similarity(vector):
            return sum(a * b for a, b in zip(question, vector, strict=True))

        assert similarity(refund) >= DEFAULT_SIMILARITY_THRESHOLD
        assert similarity(refund) > similarity(hours)

    asyncio.run(run())
