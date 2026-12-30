"""
TesseractOCRAdapter implementing OCRPort.
"""

from __future__ import annotations

import asyncio
import io
import os
from functools import cached_property

import pytesseract
from PIL import Image, ImageOps
from processing.domain.errors import DocumentParsingError
from processing.domain.ports.ocr_port import OCRPort

_LANGUAGES = ("eng", "tel")
_MAX_IMAGE_PIXELS = 80_000_000  # enough for a 64-megapixel phone photo
_MAX_TRANSPARENT_IMAGE_PIXELS = 50_000_000  # these need several full-size copies
_TIMEOUT_SECONDS = 120


class TesseractOCRAdapter(OCRPort):
    """Reads English and Telugu text from images with the local Tesseract program."""

    def __init__(self) -> None:
        # Each call runs a CPU-bound process; leave cores for live conversations.
        self._slots = asyncio.Semaphore(max(1, min(4, (os.cpu_count() or 1) // 2)))

    @cached_property
    def _language(self) -> str:
        """The supported languages whose Tesseract data is installed, e.g. ``eng+tel``."""
        installed = pytesseract.get_languages()
        available = [language for language in _LANGUAGES if language in installed]
        if not available:
            raise DocumentParsingError("Text recognition has no English or Telugu data installed")
        return "+".join(available)

    async def extract_text_from_image(self, image_bytes: bytes) -> str:
        """Recognise the text in an image."""
        async with self._slots:
            return await asyncio.to_thread(self._recognise, image_bytes)

    def _recognise(self, image_bytes: bytes) -> str:
        try:
            with Image.open(io.BytesIO(image_bytes), formats=("PNG", "JPEG")) as image:
                transparent = image.has_transparency_data
                limit = _MAX_TRANSPARENT_IMAGE_PIXELS if transparent else _MAX_IMAGE_PIXELS
                if image.width * image.height > limit:
                    raise DocumentParsingError(
                        "The image has too many pixels to be read. "
                        f"Shrink it to at most {limit // 1_000_000} megapixels."
                    )
                image.draft("L", image.size)  # JPEG only: decode straight to grey
                # Phone photos store their rotation in EXIF, which Tesseract ignores.
                ImageOps.exif_transpose(image, in_place=True)
                # Full-size colour copies of a tiny file can take a gigabyte, so make few.
                if transparent:
                    # Transparent areas usually hide black pixels, which would swallow dark text.
                    upright = image.convert("RGBA")
                    page = Image.new("L", upright.size, 255)
                    page.paste(upright.convert("L"), mask=upright.getchannel("A"))
                else:
                    page = image.convert("L")
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
            raise DocumentParsingError("The image is damaged and could not be read") from None

        try:
            return pytesseract.image_to_string(
                page, lang=self._language, timeout=_TIMEOUT_SECONDS
            )
        except pytesseract.TesseractNotFoundError:
            raise DocumentParsingError(
                "The document contains scanned text, but Tesseract OCR is not installed on the server"
            ) from None
        except (pytesseract.TesseractError, RuntimeError) as exc:
            raise DocumentParsingError("Text recognition failed for an image") from exc
