"""
DocumentParserAdapter implementing DocumentParserPort for all supported file types.
"""

from __future__ import annotations

import asyncio
import codecs
import io
import logging
import re
import threading
import time
import unicodedata
import zipfile
from collections.abc import Iterator, Sequence

import docx
import pypdf
import pypdfium2
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph
from processing.domain.errors import DocumentParsingError
from processing.domain.ports.document_parser_port import DocumentParserPort
from processing.domain.ports.ocr_port import OCRPort
from processing.infrastructure.adapters.tesseract_ocr_adapter import (
    TesseractOCRAdapter,
)

logger = logging.getLogger(__name__)

# A page with less text than this is a scan, possibly with a digital page number or stamp.
_MIN_PAGE_CHARACTERS = 20
_MAX_OCR_PAGES = 200
_OCR_BATCH_PAGES = 8
_OCR_DPI = 300
_MAX_RENDER_SIDE_PIXELS = 5000
# Pages can share content, so a tiny file can hold hours of work.
_MAX_PDF_READ_SECONDS = 120
_MAX_DOCX_READ_SECONDS = 120
# A label merged over several rows belongs to each of them; long text is not repeated.
_MAX_REPEATED_CELL_CHARACTERS = 200
# Parsing takes about 40 times as much memory as the unpacked XML.
_MAX_DOCX_UNCOMPRESSED_BYTES = 40 * 1024 * 1024

_BYTE_ORDER_MARKS = (
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")

# PDFium must not be entered by two threads at once, even for different documents.
_pdfium_lock = threading.Lock()


class DocumentParserAdapter(DocumentParserPort):
    """Extracts text from PDF, DOCX, plain text and images, using OCR for scanned content."""

    def __init__(self, ocr_port: OCRPort | None = None) -> None:
        self._ocr = ocr_port or TesseractOCRAdapter()
        # One at a time, because the largest accepted file takes more than a gigabyte of memory.
        self._docx_slot = asyncio.Semaphore(1)

    async def parse_document(self, file_content: bytes, file_type: str) -> str:
        """Extract the readable text of a document."""
        if file_type == "pdf":
            text = await self._parse_pdf(file_content)
        elif file_type == "docx":
            async with self._docx_slot:
                text = await asyncio.to_thread(_read_docx, file_content)
        elif file_type in ("txt", "md"):
            text = _decode_text(file_content)
        elif file_type in ("png", "jpg"):
            text = await self._ocr.extract_text_from_image(file_content)
        else:
            raise DocumentParsingError(f"Files of type '{file_type}' are not supported")

        text = _normalise(text)
        if not text:
            raise DocumentParsingError("No readable text was found in the file")
        return text

    async def _parse_pdf(self, content: bytes) -> str:
        pages = await asyncio.to_thread(_read_pdf_pages, content)
        scanned = [i for i, text in enumerate(pages) if len(text.strip()) < _MIN_PAGE_CHARACTERS]
        if len(scanned) > _MAX_OCR_PAGES:
            raise DocumentParsingError(
                f"The PDF has {len(scanned)} scanned pages; at most {_MAX_OCR_PAGES} can be read. "
                "Split it into smaller files."
            )
        # In batches, because a rendered page takes several megabytes.
        for start in range(0, len(scanned), _OCR_BATCH_PAGES):
            batch = scanned[start : start + _OCR_BATCH_PAGES]
            images = await asyncio.to_thread(_render_pdf_pages, content, batch)
            texts = await asyncio.gather(
                *(self._ocr.extract_text_from_image(image) for image in images.values())
            )
            for index, text in zip(images, texts, strict=True):
                pages[index] = max(pages[index], text, key=lambda t: len(t.strip()))
        return "\n\n".join(pages)


def _read_pdf_pages(content: bytes) -> list[str]:
    """Return the embedded text of every page; blank for scanned pages."""
    try:
        reader = pypdf.PdfReader(io.BytesIO(content))
        # Many PDFs are encrypted with an empty password only to restrict printing.
        if reader.is_encrypted and not reader.decrypt(""):
            raise DocumentParsingError("The PDF is protected with a password")
        deadline = time.monotonic() + _MAX_PDF_READ_SECONDS
        pages = []
        for page in reader.pages:
            if time.monotonic() > deadline:
                raise DocumentParsingError(
                    "The PDF takes too long to read. Split it into smaller files."
                )
            pages.append(page.extract_text())
        return pages
    except DocumentParsingError:
        raise
    except Exception as exc:
        # pypdf surfaces damaged files as many different exception types.
        logger.info("pypdf could not read a document: %r", exc)
        raise DocumentParsingError("The PDF is damaged and could not be read") from None


def _render_pdf_pages(content: bytes, indexes: Sequence[int]) -> dict[int, bytes]:
    """Render pages to PNG images, leaving out pages that are really empty."""
    images: dict[int, bytes] = {}
    with _pdfium_lock:
        try:
            document = pypdfium2.PdfDocument(content)
            try:
                for index in indexes:
                    page = document[index]
                    if next(iter(page.get_objects(max_depth=1)), None) is None:
                        continue
                    scale = min(_OCR_DPI / 72, _MAX_RENDER_SIDE_PIXELS / max(page.get_size()))
                    buffer = io.BytesIO()
                    page.render(scale=scale, grayscale=True).to_pil().save(buffer, format="PNG")
                    images[index] = buffer.getvalue()
            finally:
                document.close()
        except pypdfium2.PdfiumError:
            raise DocumentParsingError("The PDF is damaged and could not be read") from None
    return images


def _read_docx(content: bytes) -> str:
    """Return paragraphs and tables in document order."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > _MAX_DOCX_UNCOMPRESSED_BYTES:
                raise DocumentParsingError("The Word document is too large when unpacked")
        document = docx.Document(io.BytesIO(content))
        deadline = time.monotonic() + _MAX_DOCX_READ_SECONDS
        return "\n".join(_docx_lines(document.iter_inner_content(), deadline))
    except DocumentParsingError:
        raise
    except Exception as exc:
        # python-docx surfaces damaged files as many different exception types.
        logger.info("python-docx could not read a document: %r", exc)
        raise DocumentParsingError("The Word document is damaged and could not be read") from None


def _docx_lines(blocks: Iterator[Paragraph | Table], deadline: float) -> Iterator[str]:
    for block in blocks:
        _check_docx_deadline(deadline)
        if isinstance(block, Paragraph):
            yield block.text
            continue
        yield ""
        # Not row.cells: it searches all rows above again for every vertically merged cell.
        merged: dict[int, str] = {}
        for row in block.rows:
            texts = []
            column = row._tr.grid_before
            for tc in row._tr.tc_lst:
                _check_docx_deadline(deadline)
                if tc.vMerge == "continue":
                    text = merged.get(column, "")
                else:
                    lines = _docx_lines(_Cell(tc, block).iter_inner_content(), deadline)
                    text = " ".join(line.strip() for line in lines if line)
                    merged[column] = text if len(text) <= _MAX_REPEATED_CELL_CHARACTERS else ""
                texts.append(text)
                column += tc.grid_span
            yield " | ".join(text for text in texts if text)
        yield ""


def _check_docx_deadline(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise DocumentParsingError(
            "The Word document takes too long to read. Split it into smaller files."
        )


def _decode_text(content: bytes) -> str:
    """Decode by byte order mark, then UTF-8, then the usual Windows encoding."""
    for mark, encoding in _BYTE_ORDER_MARKS:
        if content.startswith(mark):
            return content.decode(encoding, errors="replace")
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace")


def _normalise(text: str) -> str:
    """Unify line endings and Unicode forms and drop characters PostgreSQL cannot store."""
    text = re.sub(r"\r\n?|\f", "\n", text)
    # Broken PDFs yield unpaired surrogates, which have no UTF-8 encoding.
    text = text.encode("utf-8", errors="ignore").decode("utf-8")
    text = unicodedata.normalize("NFC", text)
    text = _CONTROL_CHARACTERS.sub("", text)
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()
