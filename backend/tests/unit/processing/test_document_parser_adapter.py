"""Unit tests for DocumentParserAdapter with a fake OCR engine."""

from __future__ import annotations

import asyncio
import io
import time
import zipfile

import docx
import pypdf
import pytest
from processing.domain.errors import DocumentParsingError
from processing.domain.ports.ocr_port import OCRPort
from processing.infrastructure.adapters import document_parser_adapter
from processing.infrastructure.adapters.document_parser_adapter import (
    DocumentParserAdapter,
)

from tests.integration.processing.sample_files import (
    picture_of,
    scanned_pdf,
    text_pdf,
    word_document,
)

LONG_LINE = "This page has embedded text."


class FakeOCR(OCRPort):
    def __init__(self, text: str = "Recognised text") -> None:
        self.text = text
        self.images: list[bytes] = []

    async def extract_text_from_image(self, image_bytes: bytes) -> str:
        self.images.append(image_bytes)
        return self.text


def parse(content: bytes, file_type: str, ocr: OCRPort | None = None) -> str:
    return asyncio.run(
        DocumentParserAdapter(ocr or FakeOCR()).parse_document(content, file_type)
    )


def join_pdfs(*files: bytes) -> bytes:
    writer = pypdf.PdfWriter()
    for file in files:
        writer.append(io.BytesIO(file))
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def encrypted(content: bytes, user_password: str) -> bytes:
    writer = pypdf.PdfWriter(clone_from=io.BytesIO(content))
    writer.encrypt(user_password, "owner", algorithm="RC4-128")
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_pdf_text_is_read_without_ocr():
    ocr = FakeOCR()
    text = parse(text_pdf(LONG_LINE, "Second page, also with text."), "pdf", ocr)
    assert text == f"{LONG_LINE}\n\nSecond page, also with text."
    assert ocr.images == []


def test_only_scanned_pdf_pages_go_through_ocr():
    ocr = FakeOCR("Text of the scan")
    content = join_pdfs(text_pdf(LONG_LINE), scanned_pdf("a scan"), text_pdf(""))
    assert parse(content, "pdf", ocr) == f"{LONG_LINE}\n\nText of the scan"
    assert [image[:4] for image in ocr.images] == [b"\x89PNG"]


def test_embedded_text_wins_when_ocr_finds_less():
    assert parse(text_pdf("Page 7"), "pdf", FakeOCR("")) == "Page 7"


def test_pdf_with_empty_password_is_readable():
    assert parse(encrypted(text_pdf(LONG_LINE), ""), "pdf") == LONG_LINE


@pytest.mark.parametrize(
    ("content", "file_type", "message"),
    [
        (encrypted(text_pdf(LONG_LINE), "secret"), "pdf", "protected with a password"),
        (b"%PDF-1.4 nonsense", "pdf", "PDF is damaged"),
        (text_pdf(LONG_LINE)[:200], "pdf", "PDF is damaged"),
        (b"PK\x03\x04 nonsense", "docx", "Word document is damaged"),
        (b"  \n ", "txt", "No readable text"),
        (word_document([]), "docx", "No readable text"),
        (b"x", "xls", "not supported"),
    ],
    ids=["password", "garbage", "truncated", "docx", "blank", "empty-docx", "type"],
)
def test_unreadable_files_give_clear_errors(content, file_type, message):
    with pytest.raises(DocumentParsingError, match=message):
        parse(content, file_type)


def test_docx_that_unpacks_to_a_huge_size_is_refused():
    # Not in word/document.xml: a relationship can make any part the main document.
    buffer = io.BytesIO(word_document(["Small"]))
    with zipfile.ZipFile(buffer, "a", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/other.bin", bytes(41 * 1024 * 1024))
    assert len(buffer.getvalue()) < 200_000
    with pytest.raises(DocumentParsingError, match="too large when unpacked"):
        parse(buffer.getvalue(), "docx")


def test_pdf_that_takes_too_long_is_given_up(monkeypatch):
    content = text_pdf(*[LONG_LINE] * 5)
    read = []
    original = pypdf.PageObject.extract_text

    def slow(page, *args, **kwargs):
        read.append(page)
        clock[0] += 50
        return original(page, *args, **kwargs)

    clock = [0.0]
    monkeypatch.setattr(pypdf.PageObject, "extract_text", slow)
    monkeypatch.setattr(document_parser_adapter.time, "monotonic", lambda: clock[0])
    with pytest.raises(DocumentParsingError, match="takes too long to read"):
        document_parser_adapter._read_pdf_pages(content)
    assert len(read) == 3


def test_docx_paragraphs_and_tables_in_order():
    text = parse(
        word_document(["Fees", "Prices include tax."], [["Course", "Fee"], ["Python", "5000"]]),
        "docx",
    )
    assert text == "Fees\nPrices include tax.\n\nCourse | Fee\nPython | 5000"


def saved(document) -> bytes:
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def test_docx_merged_cells():
    document = docx.Document()
    table = document.add_table(3, 3)
    for r, row in enumerate(table.rows):
        for c, cell in enumerate(row.cells):
            cell.text = f"{r}{c}"
    table.cell(0, 1).merge(table.cell(0, 2)).text = "Wide"
    table.cell(1, 0).merge(table.cell(2, 0)).text = "Tall"
    assert parse(saved(document), "docx") == "00 | Wide\nTall | 11 | 12\nTall | 21 | 22"


def test_docx_long_merged_text_is_not_repeated():
    document = docx.Document()
    table = document.add_table(3, 1)
    table.cell(0, 0).merge(table.cell(2, 0)).text = "x" * 1000
    assert parse(saved(document), "docx") == "x" * 1000


def test_docx_with_many_merged_rows_is_read_quickly():
    document = docx.Document()
    table = document.add_table(400, 20)
    for r, tr in enumerate(table._tbl.tr_lst):
        for tc in tr.tc_lst:
            tc.vMerge = "restart" if r == 0 else "continue"
    document.add_paragraph("End")
    content = saved(document)
    start = time.monotonic()
    assert parse(content, "docx") == "End"
    assert time.monotonic() - start < 15


def test_docx_that_takes_too_long_is_given_up(monkeypatch):
    monkeypatch.setattr(document_parser_adapter, "_MAX_DOCX_READ_SECONDS", -1)
    with pytest.raises(DocumentParsingError, match="takes too long to read"):
        parse(word_document(["Text"]), "docx")


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_unicode_text_files(encoding):
    assert parse("రిఫండ్ విధానం".encode(encoding), "txt") == "రిఫండ్ విధానం"


def test_windows_text_and_control_characters():
    assert parse("Price: 5 € – caf\u00e9\r\n\r\n\r\n\r\nNext\x07 line".encode("cp1252"), "txt") == (
        "Price: 5 € – café\n\nNext line"
    )


def test_images_are_read_by_ocr():
    assert parse(picture_of("x"), "png", FakeOCR(" From a photo \f")) == "From a photo"
