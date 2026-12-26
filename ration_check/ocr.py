"""Optional captcha OCR (Tesseract via pytesseract).

Returns None when pytesseract or the ``tesseract`` binary is not
installed, so the app can fall back to asking the user to type the
captcha shown in the image. Install hints are in the README.
"""

from __future__ import annotations

import io
import re


def ocr_available() -> bool:
    try:
        import pytesseract  # noqa: F401
    except Exception:
        return False
    try:
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def try_ocr(image_bytes: bytes) -> str | None:
    """Best-effort OCR of a captcha image; returns cleaned text or None."""
    if not ocr_available():
        return None
    try:
        import pytesseract
        from PIL import Image, ImageOps

        img = Image.open(io.BytesIO(image_bytes)).convert("L")
        # Upscale + pad: small captcha glyphs OCR much better enlarged.
        scale = 3 if min(img.size) < 120 else 2
        img = img.resize((img.width * scale, img.height * scale))
        img = ImageOps.expand(img, border=12, fill=255)
        text = pytesseract.image_to_string(
            img, config="--psm 6 -c tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
        )
        cleaned = re.sub(r"[^A-Za-z0-9]", "", text)
        if 3 <= len(cleaned) <= 8:
            return cleaned
    except Exception:
        return None
    return None
