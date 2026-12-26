"""Tests for the INDEX-PDF ration-number extractor (pure text parsing)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from extract_rc_from_pdf import extract_rows

PAGE1 = """S.No. Ration Card No. Family Head AADHAAR NO. BANK ACCOUNT NO. IFSC CODE PHONE NO.
1 011000250075 ABDUL RASHID MIR
2 011000250076 GHULAM MOHAMMAD GANIE
"""
PAGE2 = """4 011000250079 GHULAM MOHAMMAD BHAT
5 011000250080 ABDUL MAJEED BHAT
"""


def test_extract_rows_keeps_order_and_leading_zero():
    rows = extract_rows([PAGE1, PAGE2])
    assert [r["rc_number"] for r in rows] == [
        "011000250075", "011000250076", "011000250079", "011000250080",
    ]
    assert rows[0]["family_head"] == "ABDUL RASHID MIR"
    assert rows[0]["pdf_page"] == 1 and rows[-1]["pdf_page"] == 2
    assert rows[0]["rc_number"].startswith("0")  # leading zero preserved


def test_extract_rows_dedupes_and_ignores_non_rows():
    text = PAGE1 + "1 011000250075 ABDUL RASHID MIR\nsome footer text\n"
    rows = extract_rows([text])
    assert len(rows) == 2
