"""
ObjectStorageAdapter implementing ObjectStoragePort in memory.
"""

from __future__ import annotations

from processing.domain.errors import ObjectNotFoundError
from processing.domain.ports.object_storage_port import ObjectStoragePort


class ObjectStorageAdapter(ObjectStoragePort):
    """In-memory test double; deployments use FilesystemObjectStorageAdapter."""

    def __init__(self) -> None:
        self._objects: dict[tuple[str, str], bytes] = {}

    async def store_object(self, bucket: str, key: str, data: bytes) -> str:
        """Keep the object for the lifetime of this instance."""
        self._objects[bucket, key] = data
        return f"storage://{bucket}/{key}"

    async def fetch_object(self, bucket: str, key: str) -> bytes:
        """Return a previously stored object."""
        try:
            return self._objects[bucket, key]
        except KeyError:
            raise ObjectNotFoundError("The stored file no longer exists") from None

    async def delete_object(self, bucket: str, key: str) -> None:
        """Forget an object if it exists."""
        self._objects.pop((bucket, key), None)
