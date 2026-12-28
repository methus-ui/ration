#!/usr/bin/env python3
"""Extract Ration Card numbers from an INDEX-style PDF.

The Yarigund index PDF has one row per card:

    S.No.  Ration Card No.  Family Head  AADHAAR NO.  BANK ACCOUNT NO. ...

This tool reads every text row `S.No <12-digit RC> <Family Head>`, and writes:
  * a plain .txt list - one RC number per line (upload this into the web UI
    or use it with `cli.py --file`), leading zeros preserved;
  * a .csv result file - S.No, Ration Card No., Family Head, PDF page.

Usage:
    python extract_rc_from_pdf.py "INDEX YARIGUND.pdf"
    python extract_rc_from_pdf.py "INDEX YARIGUND.pdf" --txt mylist.txt --csv mylist.csv

The parsing itself lives in ration_check/extract.py (shared with the web
UI's whole-file upload); this file is the command-line wrapper.
"""

from __future__ import annotations

import argparse
import csv
import sys

from ration_check.extract import rows_from_pages

# Backwards-compatible alias (used by tests).
extract_rows = rows_from_pages


def pdf_pages_text(path: str) -> list[str]:
    try:
        from pypdf import PdfReader
    except ImportError:
        raise SystemExit("pypdf is not installed - run: pip install pypdf")
    reader = PdfReader(path)
    return [(page.extract_text() or "") for page in reader.pages]


def write_outputs(rows: list[dict], txt_path: str, csv_path: str) -> None:
    with open(txt_path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(row["rc_number"] + "\n")
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["S.No", "Ration Card No.", "Family Head", "PDF Page"])
        for row in rows:
            writer.writerow([row["s_no"], row["rc_number"], row["family_head"], row["pdf_page"]])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Extract ration card numbers from an INDEX PDF")
    ap.add_argument("pdf", help="input PDF (e.g. 'INDEX YARIGUND.pdf')")
    ap.add_argument("--txt", default="sample_data/yarigund_ration_numbers.txt",
                    help="output RC-number list (one per line)")
    ap.add_argument("--csv", default="sample_data/yarigund_ration_cards.csv",
                    help="output result CSV")
    args = ap.parse_args(argv)

    rows = extract_rows(pdf_pages_text(args.pdf))
    if not rows:
        print("No rows matched 'S.No <12-digit RC> <Family Head>' - check the PDF format.")
        return 1
    write_outputs(rows, args.txt, args.csv)

    snos = {r["s_no"] for r in rows}
    missing = [n for n in range(min(snos), max(snos) + 1) if n not in snos]
    print(f"Extracted {len(rows)} ration card numbers (S.No {min(snos)}-{max(snos)}).")
    if missing:
        print(f"Note: S.No missing in the PDF itself: {missing}")
    print(f"  Numbers list (upload this): {args.txt}")
    print(f"  Result file:                {args.csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
