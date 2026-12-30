"""
DocumentFileType Value Object for Knowledge Bounded Context.
"""

from __future__ import annotations

import io
import zipfile
from enum import StrEnum
from pathlib import PurePath

_IMAGE_SIGNATURES = {b"\x89PNG\r\n\x1a\n": "png", b"\xff\xd8\xff": "jpg"}
_UTF_16_BYTE_ORDER_MARKS = (b"\xff\xfe", b"\xfe\xff")


class UnsupportedFileTypeError(ValueError):
    """The upload is not one of the supported document types; the message is user-facing."""


class DocumentFileType(StrEnum):
    """File types whose text can be extracted."""

    PDF = "pdf"
    DOCX = "docx"
    TXT = "txt"
    MD = "md"
    PNG = "png"
    JPG = "jpg"

    @property
    def mime_type(self) -> str:
        return _MIME_TYPES[self]

    @classmethod
    def detect(cls, file_name: str, content: bytes) -> DocumentFileType:
        """Determine the type from the extension and confirm it against the content.

        The extension alone is not trusted: a renamed executable must not reach the parsers.
        PNG and JPG are interchangeable because phones and chat apps often mislabel them.

        Raises:
            UnsupportedFileTypeError: If the type is unsupported or the content contradicts it.
        """
        extension = PurePath(file_name).suffix.lower().lstrip(".")
        declared = {"jpeg": "jpg", "markdown": "md"}.get(extension, extension)
        if declared not in cls:
            supported = ", ".join(cls)
            raise UnsupportedFileTypeError(
                f"Files of type '{extension or 'unknown'}' are not supported. Use one of: {supported}."
            )

        expected = cls(declared)
        actual = _sniff(content)
        images = (cls.PNG, cls.JPG)
        if expected in images and actual in images:
            return cls(actual)
        if expected in (cls.TXT, cls.MD):
            is_valid = _looks_like_text(content)
        else:
            is_valid = actual == expected
        if is_valid:
            return expected
        raise UnsupportedFileTypeError(f"The content of the file is not a valid .{extension} file.")


_MIME_TYPES = {
    DocumentFileType.PDF: "application/pdf",
    DocumentFileType.DOCX: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    DocumentFileType.TXT: "text/plain",
    DocumentFileType.MD: "text/markdown",
    DocumentFileType.PNG: "image/png",
    DocumentFileType.JPG: "image/jpeg",
}


def _sniff(content: bytes) -> str | None:
    """Identify binary formats by signature."""
    # Some generators put a few bytes in front of the PDF header; readers accept that.
    if b"%PDF-" in content[:1024]:
        return DocumentFileType.PDF
    for signature, image_type in _IMAGE_SIGNATURES.items():
        if content.startswith(signature):
            return image_type
    if content.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                is_word = "word/document.xml" in archive.namelist()
        except zipfile.BadZipFile:
            is_word = False
        return DocumentFileType.DOCX if is_word else "zip"
    return None


def _looks_like_text(content: bytes) -> bool:
    """Text has no NUL bytes, except in UTF-16 which starts with a byte order mark."""
    return content.startswith(_UTF_16_BYTE_ORDER_MARKS) or b"\x00" not in content
