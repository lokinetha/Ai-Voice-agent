"""
QdrantVectorStoreAdapter implementing VectorStorePort.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from processing.domain.errors import VectorStoreError
from processing.domain.ports.vector_store_port import VectorHit, VectorStorePort
from processing.infrastructure.adapters.vector_identity import vector_id
from qdrant_client import AsyncQdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

logger = logging.getLogger(__name__)

_FILTERABLE_KEYS = ("kb_id", "document_id")
_POINTS_PER_REQUEST = 200
_TIMEOUT_SECONDS = 15


class QdrantVectorStoreAdapter(VectorStorePort):
    """Stores vectors in a Qdrant server, one collection per workspace."""

    def __init__(self, url: str, api_key: str | None = None) -> None:
        self._client = AsyncQdrantClient(
            url=url, api_key=api_key, timeout=_TIMEOUT_SECONDS, check_compatibility=False
        )

    async def ping(self) -> None:
        """Raise if the server is not reachable or refuses the API key."""
        await self._client.get_collections()

    async def close(self) -> None:
        """Release the HTTP connections."""
        await self._client.close()

    async def ensure_collection(self, collection_name: str, dimension: int) -> None:
        """Create the collection if needed and check its vector size."""
        async with _translate_errors():
            await self._ensure_collection(collection_name, dimension)

    async def store_vectors(
        self,
        collection_name: str,
        vectors: list[list[float]],
        payloads: list[dict[str, Any]],
    ) -> list[str]:
        """Upsert vectors and wait until they are searchable."""
        if not vectors:
            return []
        points = [
            models.PointStruct(id=vector_id(payload), vector=vector, payload=payload)
            for vector, payload in zip(vectors, payloads, strict=True)
        ]
        async with _translate_errors():
            await self._ensure_collection(collection_name, len(vectors[0]))
            for start in range(0, len(points), _POINTS_PER_REQUEST):
                await self._client.upsert(
                    collection_name, points[start : start + _POINTS_PER_REQUEST], wait=True
                )
        return [str(point.id) for point in points]

    async def has_vectors(self, collection_name: str) -> bool:
        """Tell whether the collection exists and is not empty."""
        async with _translate_errors():
            try:
                points, _ = await self._client.scroll(
                    collection_name, limit=1, with_payload=False
                )
            except UnexpectedResponse as exc:
                if exc.status_code == 404:
                    return False
                raise
        return bool(points)

    async def search(
        self,
        collection_name: str,
        vector: list[float],
        top_k: int,
        score_threshold: float | None = None,
        filters: dict[str, Any] | None = None,
    ) -> list[VectorHit]:
        """Run an approximate nearest neighbour search."""
        async with _translate_errors():
            try:
                response = await self._client.query_points(
                    collection_name,
                    query=vector,
                    limit=top_k,
                    score_threshold=score_threshold,
                    query_filter=_filter(filters) if filters else None,
                )
            except UnexpectedResponse as exc:
                if exc.status_code == 404:
                    return []
                raise
        return [
            VectorHit(id=str(point.id), score=point.score, payload=point.payload or {})
            for point in response.points
        ]

    async def delete(self, collection_name: str, filters: dict[str, Any]) -> None:
        """Delete matching vectors and wait until they are gone."""
        if not filters:
            raise ValueError("Refusing to delete a whole collection")
        async with _translate_errors():
            try:
                await self._client.delete(
                    collection_name,
                    points_selector=models.FilterSelector(filter=_filter(filters)),
                    wait=True,
                )
            except UnexpectedResponse as exc:
                if exc.status_code != 404:
                    raise

    async def _ensure_collection(self, name: str, dimension: int) -> None:
        if not await self._client.collection_exists(name):
            try:
                await self._client.create_collection(
                    name,
                    vectors_config=models.VectorParams(
                        size=dimension, distance=models.Distance.COSINE
                    ),
                )
            except UnexpectedResponse as exc:
                # 409: a parallel upload created the collection first.
                if exc.status_code != 409:
                    raise
            for key in _FILTERABLE_KEYS:
                await self._client.create_payload_index(
                    name, key, models.PayloadSchemaType.KEYWORD, wait=True
                )

        info = await self._client.get_collection(name)
        stored = info.config.params.vectors
        if isinstance(stored, models.VectorParams) and stored.size != dimension:
            raise VectorStoreError(
                f"This workspace was indexed with {stored.size}-dimensional embeddings, but "
                f"EMBEDDING_DIMENSION is {dimension}. Restore the setting."
            )


def _filter(filters: dict[str, Any]) -> models.Filter:
    return models.Filter(
        must=[
            models.FieldCondition(key=key, match=models.MatchValue(value=value))
            for key, value in filters.items()
        ]
    )


@asynccontextmanager
async def _translate_errors() -> AsyncIterator[None]:
    """Turn client exceptions into domain errors without exposing server details to users."""
    try:
        yield
    except (UnexpectedResponse, ResponseHandlingException) as exc:
        logger.error("Qdrant request failed: %s", exc)
        raise VectorStoreError("The vector database is not available right now") from exc
