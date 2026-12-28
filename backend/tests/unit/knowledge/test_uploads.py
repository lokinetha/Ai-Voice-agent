"""Unit tests for reading uploads and detecting their type."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException, Request
from knowledge.domain.value_objects.document_file_type import (
    DocumentFileType,
    UnsupportedFileTypeError,
)
from knowledge.domain.value_objects.document_metadata import DocumentMetadata
from knowledge.presentation.api.upload import read_uploaded_file

HEAD = b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.txt"\r\n\r\n'


def read(chunks: list[bytes], max_bytes: int) -> tuple[tuple[str, bytes] | int, int]:
    """Return the result (or HTTP status) and how many body chunks were consumed."""
    consumed = 0

    async def receive():
        nonlocal consumed
        consumed += 1
        body = chunks[consumed - 1]
        return {"type": "http.request", "body": body, "more_body": consumed < len(chunks)}

    headers = [(b"content-type", b"multipart/form-data; boundary=b")]
    request = Request({"type": "http", "headers": headers}, receive)
    try:
        return asyncio.run(read_uploaded_file(request, max_bytes)), consumed
    except HTTPException as exc:
        return exc.status_code, consumed


def test_file_is_read_from_the_multipart_body():
    result, _ = read([HEAD, b"con", b"tent", b"\r\n--b--\r\n"], 100)
    assert result == ("a.txt", b"content")


def test_reading_stops_soon_after_the_limit():
    megabyte = 1024 * 1024
    status, consumed = read([HEAD, *[b"x" * megabyte] * 50], 2 * megabyte)
    assert status == 413
    assert consumed == 4


@pytest.mark.parametrize(
    ("name", "content", "expected"),
    [
        ("a.PDF", b"%PDF-1.7", DocumentFileType.PDF),
        ("a.jpeg", b"\xff\xd8\xff\xe0", DocumentFileType.JPG),
        ("mislabelled-by-a-phone.png", b"\xff\xd8\xff\xe0", DocumentFileType.JPG),
        ("a.markdown", b"# Title", DocumentFileType.MD),
        ("a.txt", "తెలుగు".encode(), DocumentFileType.TXT),
        ("a.txt", "తెలుగు".encode("utf-16"), DocumentFileType.TXT),
    ],
)
def test_type_detection(name, content, expected):
    assert DocumentFileType.detect(name, content) is expected


@pytest.mark.parametrize(
    ("name", "content"),
    [("a.pdf", b"PK\x03\x04"), ("a.png", b"%PDF-1.7"), ("a.txt", b"a\x00b"), ("a", b"x")],
)
def test_content_must_match_the_extension(name, content):
    with pytest.raises(UnsupportedFileTypeError):
        DocumentFileType.detect(name, content)


def test_mime_type_follows_the_file_type():
    assert DocumentMetadata.create(file_type="png", size_bytes=1).mime_type == "image/png"
    unknown = DocumentMetadata.create(file_type="xyz", size_bytes=1)
    assert unknown.mime_type == "application/octet-stream"
