"""Optional captcha OCR (Tesseract via pytesseract).

Returns None when pytesseract or the ``tesseract`` binary is not
installed, so the app can fall back to asking the user to type the
captcha shown in the image. Install hints are in the README.

The portal captcha is light alphanumeric text on a dark noisy
background with scratch lines. Several preprocessed variants
(thresholded/inverted, median-filtered to kill thin scratch lines,
autocontrast) are read with multiple page-segmentation modes; the
first 6-character reading seen twice wins, otherwise a per-position
majority vote across all 6-character readings is returned.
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
    from PIL import ImageFilter, ImageOps

    gray = img.convert("L")
    scale = 3 if min(gray.size) < 150 else 2
    big = gray.resize((gray.width * scale, gray.height * scale))
    thresholded = big.point(lambda p: 255 if p > 140 else 0)
    # Median filter kills thin scratch lines while keeping glyphs.
    medianed = big.filter(ImageFilter.MedianFilter(3))
    med_thr = medianed.point(lambda p: 255 if p > 140 else 0)
    variants = [
        # Light letters on dark bg -> threshold then invert (letters black).
        ImageOps.expand(ImageOps.invert(thresholded), border=16, fill=255),
        # Median-filtered version (scratch lines removed).
        ImageOps.expand(ImageOps.invert(med_thr), border=16, fill=255),
        # Dark letters on light bg -> threshold as-is.
        ImageOps.expand(thresholded, border=16, fill=255),
        # Autocontrast + invert (keeps anti-aliased edges).
        ImageOps.expand(ImageOps.autocontrast(ImageOps.invert(big)),
                        border=16, fill=255),
        # Plain enlarged grayscale.
        ImageOps.expand(big, border=16, fill=255),
    ]
    return variants


def _elect(candidates: list[str]) -> str | None:
    """Pick the best reading: per-position vote among 6-char candidates."""
    six = [c for c in candidates if len(c) == 6]
    if six:
        voted = []
        for i in range(6):
            counts: dict[str, int] = {}
            for c in six:
                counts[c[i]] = counts.get(c[i], 0) + 1
            voted.append(max(counts.items(), key=lambda kv: kv[1])[0])
        return "".join(voted)
    for c in candidates:
        if 4 <= len(c) <= 8:
            return c
    return None


def try_ocr(image_bytes: bytes) -> str | None:
    """Best-effort OCR of a captcha image; returns cleaned text or None."""
    if not ocr_available():
        return None
    try:
        import pytesseract
        from PIL import Image

        img = Image.open(io.BytesIO(image_bytes))
        candidates: list[str] = []
        seen6: dict[str, int] = {}
        for variant in _preprocessed_variants(img):
            for psm in (7, 6, 8):
                text = pytesseract.image_to_string(
                    variant,
                    config=f"--psm {psm} -c tessedit_char_whitelist={_WHITELIST}",
                )
                cleaned = re.sub(r"[^A-Za-z0-9]", "", text)
                if 4 <= len(cleaned) <= 8:
                    candidates.append(cleaned)
                if len(cleaned) == 6:
                    seen6[cleaned] = seen6.get(cleaned, 0) + 1
                    if seen6[cleaned] >= 2:
                        return cleaned
        return _elect(candidates)
    except Exception:
        return None
