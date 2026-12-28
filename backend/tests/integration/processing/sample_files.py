"""Builders for small real documents used by the tests."""

from __future__ import annotations

import io

import docx
from PIL import Image, ImageDraw, ImageFont


def text_pdf(*pages: str) -> bytes:
    """A PDF with embedded text, one string per page (Latin characters only)."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", ""]
    page_ids = []
    for page in pages:
        lines = "".join(f"({line}) Tj T* " for line in page.split("\n"))
        stream = f"BT /F1 12 Tf 14 TL 50 750 Td {lines}ET"
        page_ids.append(len(objects) + 1)
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {len(objects) + 2} 0 R "
            "/Resources << /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> >>"
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    kids = " ".join(f"{i} 0 R" for i in page_ids)
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>"

    output = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(output))
        output += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(output)
    output += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    output += "".join(f"{offset:010} 00000 n \n" for offset in offsets).encode()
    output += f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return output


def picture_of(text: str, image_format: str = "PNG") -> bytes:
    """An image showing text, like a photo or scan of a page."""
    image = Image.new("RGB", (1240, 400), "white")
    ImageDraw.Draw(image).multiline_text(
        (60, 60), text, fill="black", font=ImageFont.load_default(size=44), spacing=20
    )
    buffer = io.BytesIO()
    image.save(buffer, format=image_format, resolution=150)
    return buffer.getvalue()


def scanned_pdf(text: str) -> bytes:
    """A PDF whose only page is an image."""
    return picture_of(text, "PDF")


def word_document(paragraphs: list[str], table: list[list[str]] | None = None) -> bytes:
    """A DOCX with paragraphs followed by an optional table."""
    document = docx.Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    if table:
        grid = document.add_table(rows=len(table), cols=len(table[0]))
        for row, values in zip(grid.rows, table, strict=True):
            for cell, value in zip(row.cells, values, strict=True):
                cell.text = value
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()
