"""Unit tests for file storage and the in-memory doubles."""

from __future__ import annotations

import asyncio

import pytest
from processing.domain.errors import ObjectNotFoundError
from processing.domain.value_objects.embedding_strategy import EmbeddingStrategy
from processing.infrastructure.adapters.embedding_adapter import EmbeddingAdapter
from processing.infrastructure.adapters.filesystem_object_storage_adapter import (
    FilesystemObjectStorageAdapter,
)
from processing.infrastructure.adapters.object_storage_adapter import (
    ObjectStorageAdapter,
)
from processing.infrastructure.adapters.vector_store_adapter import (
    VectorStoreAdapter,
)


@pytest.fixture(params=["filesystem", "memory"])
def storage(request, tmp_path):
    if request.param == "memory":
        return ObjectStorageAdapter()
    return FilesystemObjectStorageAdapter(str(tmp_path / "root"))


def test_objects_can_be_stored_replaced_and_deleted(storage):
    async def run():
        assert await storage.store_object("b", "kb/doc", b"one") == "storage://b/kb/doc"
        await storage.store_object("b", "kb/doc", b"two")
        assert await storage.fetch_object("b", "kb/doc") == b"two"
        await storage.delete_object("b", "kb/doc")
        await storage.delete_object("b", "kb/doc")
        with pytest.raises(ObjectNotFoundError):
            await storage.fetch_object("b", "kb/doc")

    asyncio.run(run())


@pytest.mark.parametrize(
    ("bucket", "key"),
    [
        ("..", "x"), ("b", "../x"), ("b", "a/../../x"), ("b", "/etc/passwd"), ("b", "a//b"),
        ("b", "C:x"), ("b", "..\\x"), ("b", "a\x00"), ("b", ""), ("", "x"), ("b", "x\n"), ("b", "."),
    ],
)
def test_paths_outside_the_root_are_refused(tmp_path, bucket, key):
    storage = FilesystemObjectStorageAdapter(str(tmp_path / "root"))
    for call in (
        storage.store_object(bucket, key, b"x"),
        storage.fetch_object(bucket, key),
        storage.delete_object(bucket, key),
    ):
        with pytest.raises(ValueError):
            asyncio.run(call)
    assert list(tmp_path.iterdir()) == []


def test_failed_write_keeps_the_old_object_and_no_leftovers(tmp_path, monkeypatch):
    storage = FilesystemObjectStorageAdapter(str(tmp_path))
    asyncio.run(storage.store_object("b", "k", b"old"))

    def broken(*args):
        raise OSError("disk full")

    monkeypatch.setattr("os.fsync", broken)
    with pytest.raises(OSError):
        asyncio.run(storage.store_object("b", "k", b"new"))
    assert asyncio.run(storage.fetch_object("b", "k")) == b"old"
    assert [p.name for p in (tmp_path / "b").iterdir()] == ["k"]


def test_word_embeddings_rank_by_shared_words():
    async def run():
        strategy = EmbeddingStrategy(dimension=512)
        store, embedding = VectorStoreAdapter(), EmbeddingAdapter()
        texts = ["Refund within seven days", "Office is open on Monday"]
        payloads = [{"document_id": "d", "chunk_ref": str(i), "text": t} for i, t in enumerate(texts)]
        vectors = await embedding.generate_embeddings(texts, strategy)
        assert vectors == await embedding.generate_embeddings(texts, strategy)
        ids = await store.store_vectors("c", vectors, payloads)
        assert ids == await store.store_vectors("c", vectors, payloads)

        query = await embedding.embed_query("When is the office open?", strategy)
        hits = await store.search("c", query, top_k=5)
        assert [h.payload["text"] for h in hits] == texts[::-1]
        assert await store.search("c", query, top_k=5, score_threshold=0.99) == []
        assert await store.search("c", query, top_k=5, filters={"document_id": "x"}) == []

    asyncio.run(run())
