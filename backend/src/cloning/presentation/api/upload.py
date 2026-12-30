"""
Multipart upload reading for the Cloning API.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import PurePosixPath
from typing import Any

from fastapi import Request
from python_multipart.exceptions import FormParserError
from shared.presentation.http import http_error
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from voice.infrastructure.adapters.audio_decoder import is_audio_file

from cloning.application.cloning_service import UploadedFile
from cloning.domain.cloning_job import SourceKind
from cloning.domain.transcript_text import decode_text

MAX_FILES = 20
# All files of a request together, as a multiple of the limit for one file.
MAX_TOTAL_FACTOR = 10

_AUDIO_EXTENSIONS = ("wav", "mp3", "m4a", "ogg", "webm")
_MAX_FILE_NAME_LENGTH = 255
_MEGABYTE = 1024 * 1024

CLONING_FORM_OPENAPI: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["workspace_id", "agent_name", "files"],
                    "properties": {
                        "workspace_id": {"type": "string"},
                        "agent_name": {"type": "string"},
                        "language": {
                            "type": "string",
                            "default": "auto",
                            "description": "Language of the conversations: auto, en-IN or te-IN",
                        },
                        "files": {
                            "type": "array",
                            "maxItems": MAX_FILES,
                            "items": {"type": "string", "format": "binary"},
                            "description": "Recordings (wav, mp3, m4a, ogg, webm) and "
                            "transcripts (txt)",
                        },
                    },
                }
            }
        },
    }
}


class _TooLargeError(MultiPartException):
    """A size limit is exceeded. The base class makes the parser delete its temporary files."""


class _LimitedParser(MultiPartParser):
    """Stops at the limits instead of first writing everything to disk."""

    def __init__(self, request: Request, max_file_bytes: int) -> None:
        super().__init__(
            request.headers, self._limited(request, max_file_bytes), max_files=MAX_FILES, max_fields=10
        )
        self._max_file_bytes = max_file_bytes
        self._part_bytes = 0

    @staticmethod
    async def _limited(request: Request, max_file_bytes: int) -> AsyncGenerator[bytes, None]:
        max_total = MAX_TOTAL_FACTOR * max_file_bytes
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > max_total:
                raise _TooLargeError(
                    f"All files together may have at most {max_total // _MEGABYTE} MB"
                )
            yield chunk

    def on_part_begin(self) -> None:
        super().on_part_begin()
        self._part_bytes = 0

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        self._part_bytes += end - start
        if self._part_bytes > self._max_file_bytes:
            raise _TooLargeError(
                f"Each file may have at most {self._max_file_bytes // _MEGABYTE} MB"
            )
        super().on_part_data(data, start, end)


@asynccontextmanager
async def read_form(request: Request, max_file_bytes: int) -> AsyncIterator[FormData]:
    """Receive a multipart form with files, which are deleted when the context ends.

    Declaring ``UploadFile`` parameters would make FastAPI store the whole body, whatever its
    size, before the caller is authenticated.
    """
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        raise http_error("UNSUPPORTED_MEDIA_TYPE", "Send the files as multipart/form-data")
    try:
        form = await _LimitedParser(request, max_file_bytes).parse()
    except _TooLargeError as exc:
        raise http_error("PAYLOAD_TOO_LARGE", exc.message) from None
    except MultiPartException as exc:
        raise http_error("INVALID_INPUT", exc.message) from None
    except FormParserError:
        raise http_error("INVALID_INPUT", "The multipart request is malformed") from None
    try:
        yield form
    finally:
        await form.close()


async def verified_files(uploads: Sequence[UploadFile]) -> AsyncIterator[UploadedFile]:
    """Load the files one after the other and check that they are what their names say."""
    for upload in uploads:
        name = _clean_file_name(upload.filename or "")
        content = await upload.read()
        if not content:
            raise http_error("INVALID_INPUT", f"'{name}' is empty")
        yield UploadedFile(name, await _detect_kind(name, content), content)


async def _detect_kind(name: str, content: bytes) -> SourceKind:
    extension = PurePosixPath(name).suffix.lower().lstrip(".")
    if extension == "txt":
        try:
            text = await asyncio.to_thread(decode_text, content)
        except ValueError:
            raise http_error("UNSUPPORTED_MEDIA_TYPE", f"'{name}' is not a text file") from None
        if not text:
            raise http_error("INVALID_INPUT", f"'{name}' is empty")
        return SourceKind.TEXT
    if extension not in _AUDIO_EXTENSIONS:
        supported = ", ".join((*_AUDIO_EXTENSIONS, "txt"))
        raise http_error(
            "UNSUPPORTED_MEDIA_TYPE", f"'{name}' cannot be used. Use one of: {supported}"
        )
    # Phones and chat apps often mislabel audio formats, which the decoder does not mind.
    if not is_audio_file(content):
        raise http_error("UNSUPPORTED_MEDIA_TYPE", f"'{name}' is not an audio file")
    return SourceKind.AUDIO


def _clean_file_name(raw: str) -> str:
    """Keep only the final path component, without control characters."""
    name = PurePosixPath(raw.replace("\\", "/")).name
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    suffix = PurePosixPath(name).suffix[:20]
    return name if len(name) <= _MAX_FILE_NAME_LENGTH else name[:200] + suffix
