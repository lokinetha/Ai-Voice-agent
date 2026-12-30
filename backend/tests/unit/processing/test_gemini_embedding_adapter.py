"""Unit tests for GeminiEmbeddingAdapter with a fake API client."""

from __future__ import annotations

import asyncio
import math
from types import SimpleNamespace

import pytest
from google.genai import errors
from processing.domain.errors import EmbeddingProviderError
from processing.domain.value_objects.embedding_strategy import EmbeddingStrategy
from processing.infrastructure.adapters import gemini_embedding_adapter
from processing.infrastructure.adapters.gemini_embedding_adapter import (
    GeminiEmbeddingAdapter,
)

KEY = "secret-api-key"
STRATEGY = EmbeddingStrategy(model_name="model-x", dimension=2)


def api_error(code: int, message: str = "failed", delay: str | None = None) -> errors.APIError:
    details = [{"retryDelay": delay}] if delay else []
    body = {"error": {"code": code, "message": message, "status": "S", "details": details}}
    return errors.APIError(code, body)


class FakeModels:
    def __init__(self, *failures: Exception) -> None:
        self.failures = list(failures)
        self.calls: list[tuple[list[str], str, int]] = []
        self.values = [3.0, 4.0]

    async def embed_content(self, *, model, contents, config):
        self.calls.append((contents, config.task_type, config.output_dimensionality))
        if self.failures:
            raise self.failures.pop(0)
        return SimpleNamespace(embeddings=[SimpleNamespace(values=self.values) for _ in contents])


@pytest.fixture
def sleeps(monkeypatch):
    recorded: list[float] = []

    async def sleep(seconds: float) -> None:
        recorded.append(seconds)

    monkeypatch.setattr(gemini_embedding_adapter.asyncio, "sleep", sleep)
    return recorded


def adapter(models: FakeModels) -> GeminiEmbeddingAdapter:
    return GeminiEmbeddingAdapter(
        KEY, "model-x", client=SimpleNamespace(aio=SimpleNamespace(models=models))
    )


def embed(models: FakeModels, texts: list[str], strategy: EmbeddingStrategy = STRATEGY):
    return asyncio.run(adapter(models).generate_embeddings(texts, strategy))


def test_documents_are_batched_and_vectors_have_unit_length():
    models = FakeModels()
    vectors = embed(models, [str(i) for i in range(250)])
    assert [len(texts) for texts, _, _ in models.calls] == [100, 100, 50]
    assert {call[1:] for call in models.calls} == {("RETRIEVAL_DOCUMENT", 2)}
    assert len(vectors) == 250
    assert vectors[0] == pytest.approx([0.6, 0.8])
    assert math.hypot(*vectors[0]) == pytest.approx(1.0)


def test_queries_use_the_query_task_type():
    models = FakeModels()
    vector = asyncio.run(adapter(models).embed_query("question", STRATEGY))
    assert vector == pytest.approx([0.6, 0.8])
    assert models.calls == [(["question"], "RETRIEVAL_QUERY", 2)]


def test_no_texts_need_no_request():
    models = FakeModels()
    assert embed(models, []) == []
    assert models.calls == []


def test_temporary_errors_are_retried_with_the_requested_delay(sleeps):
    models = FakeModels(api_error(429, delay="17.5s"), TimeoutError(), api_error(503))
    assert len(embed(models, ["a"])) == 1
    assert sleeps == [17.5, 2.0, 4.0]


def test_queries_give_up_quickly(sleeps):
    models = FakeModels(*[api_error(429, delay="50s")] * 9)
    with pytest.raises(EmbeddingProviderError, match="not available"):
        asyncio.run(adapter(models).embed_query("question", STRATEGY))
    assert len(models.calls) == 2
    assert sleeps == [0.5]


def test_permanent_errors_are_not_retried_and_never_show_the_key(sleeps):
    models = FakeModels(api_error(400, f"API key {KEY} not valid"))
    with pytest.raises(EmbeddingProviderError) as caught:
        embed(models, ["a"])
    assert KEY not in str(caught.value)
    assert "not valid" in str(caught.value)
    assert len(models.calls) == 1
    assert sleeps == []


def test_incomplete_responses_are_errors():
    models = FakeModels()
    models.values = [1.0]
    with pytest.raises(EmbeddingProviderError, match="incomplete"):
        embed(models, ["a"])


def test_another_model_is_refused():
    models = FakeModels()
    with pytest.raises(EmbeddingProviderError, match="configured"):
        embed(models, ["a"], EmbeddingStrategy(model_name="other", dimension=2))
    assert models.calls == []
