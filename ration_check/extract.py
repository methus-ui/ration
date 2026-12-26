"""Extract ration card numbers from an uploaded whole file.

Supports the three file shapes FPS users actually have:

* **PDF index** (like ``INDEX YARIGUND.pdf``): one text row per card,
  ``S.No  <12-digit RC>  <Family Head> ...`` -> RC numbers plus, when
  readable, the S.No / family-head metadata for the result file.
* **CSV** with a Ration Card column (header contains "ration"/"rc").
* **Plain text**: one number per line / comma separated.

PDFs without that row layout fall back to 12-digit tokens starting
with ``0`` (J&K RC numbers look like ``011000250075``; Aadhaar numbers
do not start with 0), so neighbouring columns are not picked up.

Returns a dict: ``numbers`` (deduped, file order), ``source_rows``
(rc -> {s_no, family_head, pdf_page}), ``method``, ``warnings``.
"""

from __future__ import annotations

import csv
import io
import re

from .numbers import parse_rc_numbers

ROW_RE = re.compile(r"^\s*(\d{1,4})\s+(\d{12})\s+(.+?)\s*$")
RC_LIKE_RE = re.compile(r"\b0\d{11}\b")


def rows_from_pages(pages_text: list[str]) -> list[dict]:
    """Parse `S.No <12-digit RC> <Family Head>` rows from PDF page texts."""
    rows: list[dict] = []
    seen: set[str] = set()
    for page_no, text in enumerate(pages_text, 1):
        for line in (text or "").splitlines():
            match = ROW_RE.match(line)
            if not match:
                continue
            sno, rc, head = match.groups()
            if rc in seen:
                continue
            seen.add(rc)
            rows.append(
                {"s_no": int(sno), "rc_number": rc,
                 "family_head": head.strip(), "pdf_page": page_no}
            )
    rows.sort(key=lambda r: r["s_no"])
    return rows


def _result(numbers, source_rows=None, method="text", warnings=None):
    return {
        "numbers": numbers,
        "source_rows": source_rows or {},
        "method": method,
        "warnings": warnings or [],
    }


def _from_rows(rows):
    return _result(
        [r["rc_number"] for r in rows],
        {r["rc_number"]: r for r in rows},
        method="pdf-index-rows",
    )


def numbers_from_text(text: str) -> dict:
    """Extraction for .txt / .csv content (already decoded to str)."""
    # 1) Index-style rows in plain text (same layout as the PDF has).
    rows = rows_from_pages([text])
    if rows:
        out = _from_rows(rows)
        out["method"] = "index-rows"
        return out
    # 2) CSV with a recognisable RC column header.
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if lines and "," in lines[0] and any(
        key in lines[0].lower() for key in ("ration", "rc no", "rc_number", "card")
    ):
        reader = csv.DictReader(io.StringIO(text))
        col = next(
            (c for c in (reader.fieldnames or [])
             if any(k in c.lower() for k in ("ration", "rc", "card"))),
            None,
        )
        if col:
            numbers = []
            for record in reader:
                numbers.extend(parse_rc_numbers(record.get(col) or ""))
            numbers = list(dict.fromkeys(numbers))
            if numbers:
                return _result(numbers, method="csv-column")
    # 3) Generic digit runs (our own yarigund_ration_numbers.txt etc.).
    numbers = parse_rc_numbers(text)
    return _result(numbers, method="text-numbers",
                   warnings=[] if numbers else ["No ration-card-like numbers found in the text."])


def extract_from_pdf_bytes(data: bytes) -> dict:
    """Extraction for PDF uploads (bytes, so it works from a web form)."""
    try:
        from pypdf import PdfReader
    except ImportError:
        return _result([], warnings=["pypdf is not installed on the server (pip install pypdf)."])
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [(page.extract_text() or "") for page in reader.pages]
    except Exception as exc:  # noqa: BLE001 - surface a friendly upload error
        return _result([], warnings=[f"Could not read this PDF ({exc.__class__.__name__})."])
    if not any(pages):
        return _result([], warnings=[
            "This PDF has no extractable text (it may be a scanned image). "
            "OCR it first, or paste the numbers instead."
        ])
    rows = rows_from_pages(pages)
    if rows:
        return _from_rows(rows)
    numbers = list(dict.fromkeys(RC_LIKE_RE.findall("\n".join(pages))))
    return _result(
        numbers, method="pdf-12-digit-tokens",
        warnings=[] if numbers else [
            "No 'S.No + ration card number' rows and no 12-digit card numbers found in this PDF."
        ],
    )


def extract_from_upload(filename: str, data: bytes) -> dict:
    """Dispatch by extension (falling back to content sniffing)."""
    name = (filename or "").lower()
    if name.endswith(".pdf") or data[:4] == b"%PDF":
        return extract_from_pdf_bytes(data)
    text = data.decode("utf-8", errors="replace")
    return numbers_from_text(text)
