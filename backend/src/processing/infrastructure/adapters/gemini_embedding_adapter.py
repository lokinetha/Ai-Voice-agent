"""
GeminiEmbeddingAdapter implementing EmbeddingPort.
"""

from __future__ import annotations

import asyncio
import logging
import math
from typing import Any

from google import genai
from google.genai import errors, types
from processing.domain.errors import EmbeddingProviderError
from processing.domain.ports.embedding_port import EmbeddingPort
from processing.domain.value_objects.embedding_strategy import EmbeddingStrategy

logger = logging.getLogger(__name__)

_MAX_TEXTS_PER_REQUEST = 100
_RETRYABLE_STATUS_CODES = (429, 500, 502, 503, 504)

# Indexing can wait out a per-minute quota. Queries run while a caller is on the line.
_DOCUMENT_ATTEMPTS, _DOCUMENT_TIMEOUT, _DOCUMENT_MAX_DELAY = 5, 60.0, 60.0
_QUERY_ATTEMPTS, _QUERY_TIMEOUT, _QUERY_MAX_DELAY = 2, 5.0, 0.5


class GeminiEmbeddingAdapter(EmbeddingPort):
    """Generates embeddings with the Gemini API."""

    def __init__(self, api_key: str, model: str, client: Any | None = None) -> None:
        self._api_key = api_key
        self._model = model
        self._client = client or genai.Client(api_key=api_key)

    async def generate_embeddings(
        self, texts: list[str], strategy: EmbeddingStrategy
    ) -> list[list[float]]:
        """Embed passages, in as few requests as the API allows."""
        vectors: list[list[float]] = []
        for start in range(0, len(texts), _MAX_TEXTS_PER_REQUEST):
            vectors += await self._embed(
                texts[start : start + _MAX_TEXTS_PER_REQUEST],
                "RETRIEVAL_DOCUMENT",
                strategy,
                attempts=_DOCUMENT_ATTEMPTS,
                timeout=_DOCUMENT_TIMEOUT,
                max_delay=_DOCUMENT_MAX_DELAY,
            )
        return vectors

    async def embed_query(self, text: str, strategy: EmbeddingStrategy) -> list[float]:
        """Embed a question so that it is close to the passages answering it."""
        vectors = await self._embed(
            [text],
            "RETRIEVAL_QUERY",
            strategy,
            attempts=_QUERY_ATTEMPTS,
            timeout=_QUERY_TIMEOUT,
            max_delay=_QUERY_MAX_DELAY,
        )
        return vectors[0]

    async def close(self) -> None:
        """Release the HTTP connections."""
        await self._client.aio.aclose()

    async def _embed(
        self,
        texts: list[str],
        task_type: str,
        strategy: EmbeddingStrategy,
        *,
        attempts: int,
        timeout: float,
        max_delay: float,
    ) -> list[list[float]]:
        if strategy.model_name != self._model:
            raise EmbeddingProviderError(
                f"Embedding model '{strategy.model_name}' is not the configured '{self._model}'"
            )
        contents: list[types.ContentUnion] = list(texts)
        config = types.EmbedContentConfig(
            task_type=task_type, output_dimensionality=strategy.dimension
        )
        for attempt in range(1, attempts + 1):
            try:
                response = await asyncio.wait_for(
                    self._client.aio.models.embed_content(
                        model=self._model, contents=contents, config=config
                    ),
                    timeout,
                )
                break
            except errors.APIError as exc:
                reason = f"{exc.code} {exc.status}"
                if exc.code not in _RETRYABLE_STATUS_CODES:
                    detail = (exc.message or reason).replace(self._api_key, "***")
                    raise EmbeddingProviderError(
                        f"The embedding service refused the request: {detail}"
                    ) from None
                delay = _requested_delay(exc) or 2.0 ** (attempt - 1)
            except Exception as exc:
                # Timeouts and connection failures; their type depends on the HTTP library in use.
                reason = type(exc).__name__
                delay = 2.0 ** (attempt - 1)
            logger.warning("Embedding attempt %d of %d failed: %s", attempt, attempts, reason)
            if attempt == attempts:
                raise EmbeddingProviderError(
                    f"The embedding service is not available right now ({reason})"
                )
            await asyncio.sleep(min(delay, max_delay))

        vectors = [_normalised(embedding.values or []) for embedding in response.embeddings or []]
        if len(vectors) != len(texts) or any(len(v) != strategy.dimension for v in vectors):
            raise EmbeddingProviderError("The embedding service returned an incomplete response")
        return vectors


def _requested_delay(error: errors.APIError) -> float | None:
    """Seconds the API asks to wait, from the RetryInfo detail of a quota error."""
    details = error.details if isinstance(error.details, dict) else {}
    for detail in details.get("error", {}).get("details", []):
        delay = str(detail.get("retryDelay", ""))
        if delay.endswith("s"):
            try:
                return float(delay[:-1])
            except ValueError:
                return None
    return None


def _normalised(vector: list[float]) -> list[float]:
    """Scale to unit length; the API does so only for its full 3072 dimensions."""
    norm = math.hypot(*vector)
    return [value / norm for value in vector] if norm else vector
