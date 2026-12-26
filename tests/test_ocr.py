"""OCR preprocessing helpers (no tesseract binary needed)."""
import io
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PIL import Image

from ration_check.ocr import _preprocessed_variants, try_ocr


def test_preprocessed_variants_enlarge_and_pad():
    img = Image.new("RGB", (60, 20), "black")
    variants = _preprocessed_variants(img)
    assert len(variants) == 4
    for v in variants:
        assert v.width > 60 and v.height > 20
        assert v.mode == "L"


def test_try_ocr_invalid_image_returns_none():
    assert try_ocr(b"not an image") is None


def test_try_ocr_blank_image_returns_none_or_text():
    buf = io.BytesIO()
    Image.new("RGB", (60, 20), "white").save(buf, format="PNG")
    result = try_ocr(buf.getvalue())
    # Without tesseract: None. With tesseract on a blank image: None or short junk filtered out.
    assert result is None or isinstance(result, str)
