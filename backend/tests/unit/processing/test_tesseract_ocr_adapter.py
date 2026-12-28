"""Unit tests for the image preparation of TesseractOCRAdapter, without the Tesseract program."""

from __future__ import annotations

import asyncio
import io

import pytest
from PIL import Image
from processing.domain.errors import DocumentParsingError
from processing.infrastructure.adapters import tesseract_ocr_adapter
from processing.infrastructure.adapters.tesseract_ocr_adapter import TesseractOCRAdapter


@pytest.fixture
def prepare(monkeypatch):
    """Return the page that Tesseract would get for an image."""

    def run(image: Image.Image, image_format: str = "PNG", **options) -> Image.Image:
        pages = []
        monkeypatch.setattr(
            tesseract_ocr_adapter.pytesseract,
            "image_to_string",
            lambda page, **kwargs: pages.append(page) or "text",
        )
        adapter = TesseractOCRAdapter()
        adapter.__dict__["_language"] = "eng"
        buffer = io.BytesIO()
        image.save(buffer, format=image_format, **options)
        assert asyncio.run(adapter.extract_text_from_image(buffer.getvalue())) == "text"
        return pages[0]

    return run


def test_transparent_areas_become_white(prepare):
    image = Image.new("RGBA", (3, 1), (0, 0, 0, 0))
    image.putpixel((1, 0), (0, 0, 0, 255))
    image.putpixel((2, 0), (255, 255, 255, 255))
    page = prepare(image)
    assert page.mode == "L"
    assert [page.getpixel((x, 0)) for x in range(3)] == [255, 0, 255]


def test_transparent_palette_colour_becomes_white(prepare):
    image = Image.new("P", (2, 1), 0)
    image.putpalette([0, 0, 0, 10, 10, 10])
    image.putpixel((1, 0), 1)
    page = prepare(image, transparency=0)
    assert [page.getpixel((x, 0)) for x in range(2)] == [255, 10]


def test_photo_is_turned_upright(prepare):
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate by 90 degrees to display
    page = prepare(Image.new("RGB", (40, 20), "white"), "JPEG", exif=exif)
    assert page.size == (20, 40)


def test_opaque_image_is_not_copied_in_colour(prepare, monkeypatch):
    modes = []
    original = Image.Image.convert

    def recording(self, mode=None, *args, **kwargs):
        modes.append(mode)
        return original(self, mode, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "convert", recording)
    assert prepare(Image.new("1", (20, 20), 1)).mode == "L"
    assert set(modes) == {"L"}


def test_image_with_too_many_pixels_is_refused_before_decoding(prepare):
    with pytest.raises(DocumentParsingError, match="at most 80 megapixels"):
        prepare(Image.new("1", (9000, 9000)))
    with pytest.raises(DocumentParsingError, match="at most 50 megapixels"):
        prepare(Image.new("1", (7200, 7200)), transparency=0)


def test_largest_phone_photo_is_accepted(prepare):
    page = prepare(Image.new("RGB", (9248, 6936), "white"), "JPEG")
    assert (page.mode, page.size) == ("L", (9248, 6936))
