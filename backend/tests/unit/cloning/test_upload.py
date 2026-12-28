"""Unit tests for receiving uploads."""

from __future__ import annotations

import asyncio

import pytest
from cloning.presentation.api.upload import MAX_TOTAL_FACTOR, read_form
from fastapi import HTTPException, Request

KILOBYTE = b"x" * 1024
MEGABYTE = 1024 * 1024


def head(name: str) -> bytes:
    disposition = f'Content-Disposition: form-data; name="files"; filename="{name}"'
    return f"\r\n--b\r\n{disposition}\r\n\r\n".encode()


def read(chunks: list[bytes], max_file_bytes: int) -> tuple[list[str] | int, int]:
    """Return the file names (or HTTP status) and how many body chunks were consumed."""
    consumed = 0

    async def receive():
        nonlocal consumed
        consumed += 1
        body = chunks[consumed - 1]
        return {"type": "http.request", "body": body, "more_body": consumed < len(chunks)}

    async def main() -> list[str]:
        headers = [(b"content-type", b"multipart/form-data; boundary=b")]
        async with read_form(Request({"type": "http", "headers": headers}, receive), max_file_bytes) as form:
            return [file.filename for file in form.getlist("files")]

    try:
        return asyncio.run(main()), consumed
    except HTTPException as exc:
        return exc.status_code, consumed


def test_files_are_read_from_the_body():
    result, _ = read([head("a.txt"), b"x", head("b.txt"), b"y", b"\r\n--b--\r\n"], 100)
    assert result == ["a.txt", "b.txt"]


@pytest.mark.parametrize("name", ["a.txt", "b.wav"])
def test_receiving_stops_when_one_file_is_too_large(name):
    result, consumed = read([head("ok.txt"), KILOBYTE, head(name), *[KILOBYTE] * 500], 5 * 1024)
    assert (result, consumed) == (413, 9)


def test_receiving_stops_when_all_files_are_too_large_together():
    one_file = [head("a.txt"), *[KILOBYTE] * 4]
    result, consumed = read(one_file * 20, 4 * 1024)
    assert result == 413
    assert consumed <= len(one_file) * MAX_TOTAL_FACTOR


def test_endless_data_outside_of_files_is_not_accepted():
    result, consumed = read([b"\r\n" * 512] * 1000, 1024)
    assert result in (400, 413)
    assert consumed <= MAX_TOTAL_FACTOR + 1
