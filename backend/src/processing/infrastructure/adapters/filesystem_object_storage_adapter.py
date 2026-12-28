"""
FilesystemObjectStorageAdapter implementing ObjectStoragePort.
"""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
from pathlib import Path

from processing.domain.errors import ObjectNotFoundError
from processing.domain.ports.object_storage_port import ObjectStoragePort

# Excludes separators, drive colons, NUL and names made of dots, so a segment is always one
# plain directory entry below the root.
_SAFE_SEGMENT = re.compile(r"(?!\.+$)[A-Za-z0-9._-]{1,200}")


class FilesystemObjectStorageAdapter(ObjectStoragePort):
    """Stores objects as files at ``<root>/<bucket>/<key>``."""

    def __init__(self, root: str) -> None:
        self._root = Path(root)

    async def store_object(self, bucket: str, key: str, data: bytes) -> str:
        """Write the object atomically: readers see the old or the new content, never a part."""
        path = self._path(bucket, key)
        await asyncio.to_thread(self._write, path, data)
        return f"storage://{bucket}/{key}"

    async def fetch_object(self, bucket: str, key: str) -> bytes:
        """Read an object."""
        path = self._path(bucket, key)
        try:
            return await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError:
            raise ObjectNotFoundError("The stored file no longer exists") from None

    async def delete_object(self, bucket: str, key: str) -> None:
        """Delete an object if it exists."""
        path = self._path(bucket, key)
        await asyncio.to_thread(path.unlink, missing_ok=True)

    def _path(self, bucket: str, key: str) -> Path:
        segments = [bucket, *key.split("/")]
        if not all(_SAFE_SEGMENT.fullmatch(segment) for segment in segments):
            raise ValueError("Invalid storage bucket or key")
        return self._root.joinpath(*segments)

    @staticmethod
    def _write(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".upload-")
        try:
            with os.fdopen(descriptor, "wb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
