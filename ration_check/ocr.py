"""Optional captcha OCR (Tesseract via pytesseract).

Returns None when pytesseract or the ``tesseract`` binary is not
installed, so the app can fall back to asking the user to type the
captcha shown in the image. Install hints are in the README.

The portal captcha is light alphanumeric text on a dark noisy
background, so several preprocessed variants (thresholded/inverted)
are tried and the first plausible 6-character reading wins.
"""

from __future__ import annotations

import io
import re

_WHITELIST = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"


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


def _preprocessed_variants(img):
    """Enlarged, padded variants tuned for dark-background captchas."""
    from PIL import ImageOps

    gray = img.convert("L")
    scale = 3 if min(gray.size) < 150 else 2
    big = gray.resize((gray.width * scale, gray.height * scale))
    thresholded = big.point(lambda p: 255 if p > 140 else 0)
    variants = [
        # Light letters on dark bg -> threshold then invert (letters black).
        ImageOps.expand(ImageOps.invert(thresholded), border=16, fill=255),
        # Dark letters on light bg -> threshold as-is.
        ImageOps.expand(thresholded, border=16, fill=255),
        # Autocontrast + invert (keeps anti-aliased edges).
        ImageOps.expand(ImageOps.autocontrast(ImageOps.invert(big)),
                        border=16, fill=255),
        # Plain enlarged grayscale.
        ImageOps.expand(big, border=16, fill=255),
    ]
    return variants


def try_ocr(image_bytes: bytes) -> str | None:
    """Best-effort OCR of a captcha image; returns cleaned text or None."""
    if not ocr_available():
        return None
    try:
        import pytesseract
        from PIL import Image

        img = Image.open(io.BytesIO(image_bytes))
        candidates: list[str] = []
        for variant in _preprocessed_variants(img):
            for psm in (7, 6):
                text = pytesseract.image_to_string(
                    variant,
                    config=f"--psm {psm} -c tessedit_char_whitelist={_WHITELIST}",
                )
                cleaned = re.sub(r"[^A-Za-z0-9]", "", text)
                if len(cleaned) == 6:
                    return cleaned
                if 4 <= len(cleaned) <= 8 and cleaned not in candidates:
                    candidates.append(cleaned)
        return candidates[0] if candidates else None
    except Exception:
        return None
