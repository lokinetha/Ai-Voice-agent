"""
Multipart upload reading for the Knowledge API.
"""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator
from pathlib import PurePosixPath
from typing import Any

from fastapi import Request
from python_multipart.exceptions import FormParserError
from shared.presentation.http import http_error
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

_MAX_FILE_NAME_LENGTH = 255
# Boundaries, part headers and small form fields around the file itself.
_MULTIPART_OVERHEAD_BYTES = 64 * 1024

FILE_UPLOAD_OPENAPI: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {"file": {"type": "string", "format": "binary"}},
                }
            }
        },
    }
}


async def read_uploaded_file(request: Request, max_bytes: int) -> tuple[str, bytes]:
    """Return the name and content of the multipart field ``file``.

    Declaring an ``UploadFile`` parameter would make FastAPI spool the whole body to disk before
    authentication and size checks run. Reading the stream here happens after both and stops at
    the limit.
    """
    too_large = http_error(
        "PAYLOAD_TOO_LARGE", f"The file is larger than {max_bytes // (1024 * 1024)} MB"
    )

    async def limited_body() -> AsyncGenerator[bytes, None]:
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > max_bytes + _MULTIPART_OVERHEAD_BYTES:
                raise too_large
            yield chunk

    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        raise http_error("UNSUPPORTED_MEDIA_TYPE", "Send the file as multipart/form-data")
    try:
        form = await MultiPartParser(
            request.headers, limited_body(), max_files=1, max_fields=10
        ).parse()
    except (MultiPartException, FormParserError):
        raise http_error("INVALID_INPUT", "The multipart request is malformed") from None

    try:
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise http_error("INVALID_INPUT", "The multipart field 'file' is missing")
        content = await upload.read()
        file_name = _clean_file_name(upload.filename or "")
    finally:
        await form.close()
    if len(content) > max_bytes:
        raise too_large
    if not content:
        raise http_error("INVALID_INPUT", "The file is empty")
    return file_name, content


def _clean_file_name(raw: str) -> str:
    """Keep only the final path component, without control characters."""
    name = PurePosixPath(raw.replace("\\", "/")).name
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    if len(name) > _MAX_FILE_NAME_LENGTH:
        suffix = PurePosixPath(name).suffix[:20]
        name = name[: _MAX_FILE_NAME_LENGTH - len(suffix)] + suffix
    return name
