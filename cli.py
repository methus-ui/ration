#!/usr/bin/env python3
"""Command-line ration-card biometric cross-check.

Examples:
    python cli.py --rc 011000250386 011000250092
    python cli.py --file sample_data/ration_numbers.txt --mode manual --out results.csv
    python cli.py --demo

Modes: manual (type the captcha image shown), text (auto-submit a fixed
captcha text, default 1234), ocr (Tesseract, if installed), demo (offline).
"""

from __future__ import annotations

import argparse
import os
import secrets
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ration_check.client import EposClient, EposError, human_delay
from ration_check.demo import demo_results
from ration_check.logic import ParsedResult, evaluate
from ration_check.numbers import parse_rc_numbers
from ration_check.ocr import try_ocr
from app import results_to_csv, results_to_xlsx  # noqa: E402  (writers shared with web UI)


def _placeholder(rc, summary):
    r = evaluate(ParsedResult(rc_number=rc, found=False), source="live")
    r.update(verdict="MANUAL_CHECK", verdict_label="Check Manually", summary=summary)
    return r


def _open_image(path: str):
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        print(f"  (open the image manually: {path})")


def check_manual(client: EposClient, rc: str) -> dict:
    for _attempt in range(3):
        client.open_form()
        challenge = client.fetch_captcha()
        path = os.path.join(os.getcwd(), f"captcha_{rc}.png")
        with open(path, "wb") as fh:
            fh.write(challenge.image_bytes)
        print(f"\nRC {rc}: captcha saved to {path} - opening it for you...")
        _open_image(path)
        text = input("  Enter the captcha shown: ").strip()
        status, parsed = client.submit(rc, text)
        if status in ("ok", "not_found"):
            return evaluate(parsed, source="live")
        print("  Wrong captcha, try again with the fresh image.")
    return _placeholder(rc, "Captcha could not be entered correctly after 3 tries.")


def check_auto(client: EposClient, rc: str, solver: str, captcha_text: str) -> dict:
    # Blind first try (unless the user pinned fixed text): fresh-session
    # submit with a random code and no captcha image fetch.
    if solver != "text" or captcha_text == "1234":
        client.open_form()
        text = f"{secrets.randbelow(1_000_000):06d}"
        status, parsed = client.submit(rc, text, blind=True)
        if status in ("ok", "not_found"):
            return evaluate(parsed, source="live")
        print("  Blind (no-image) submit was not accepted; using the captcha image...")
    for _attempt in range(2):
        client.open_form()
        challenge = client.fetch_captcha()
        if solver == "random":
            text = f"{secrets.randbelow(1_000_000):06d}"
        elif solver == "text":
            text = captcha_text if captcha_text != "1234" else f"{secrets.randbelow(1_000_000):06d}"
        else:
            text = try_ocr(challenge.image_bytes) or ""
        if not text:
            return _placeholder(rc, "OCR could not read the captcha - use --mode manual.")
        status, parsed = client.submit(rc, text)
        if status in ("ok", "not_found"):
            return evaluate(parsed, source="live")
    return _placeholder(rc, "Auto captcha was not accepted - use --mode manual and type the image.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ration card biometric cross-check (ePOS SRC_Trans_Int)")
    ap.add_argument("--rc", nargs="*", default=[], help="ration card number(s)")
    ap.add_argument("--file", help="text/csv file with ration card numbers (one per line)")
    ap.add_argument("--pdf", help="whole PDF index file - RC numbers are extracted from it automatically")
    ap.add_argument("--mode", choices=["manual", "text", "ocr", "random"], default="manual")
    ap.add_argument("--transport", choices=["auto", "http", "browser"], default="auto",
                    help="auto: HTTP first, real Chromium fallback on HTTP 404 (default); "
                         "browser: always drive real Chromium; http: scripted requests only")
    ap.add_argument("--captcha-text", default="1234", help="for --mode text (default 1234)")
    ap.add_argument("--out", default="results.csv", help="result file path (.csv or .xlsx)")
    ap.add_argument("--delay", type=float, default=1.0, help="seconds between portal requests")
    ap.add_argument("--demo", action="store_true", help="offline demo with sample data")
    args = ap.parse_args(argv)

    source_rows = {}
    if args.demo:
        rows = demo_results()
    else:
        numbers = list(args.rc)
        source_rows = {}
        if args.pdf:
            from ration_check.extract import extract_from_upload

            with open(args.pdf, "rb") as fh:
                extracted = extract_from_upload(args.pdf, fh.read())
            numbers += extracted["numbers"]
            source_rows = extracted["source_rows"]
            print(f"Extracted {len(extracted['numbers'])} RC number(s) from {args.pdf} ({extracted['method']})")
            for warning in extracted["warnings"]:
                print(f"  WARNING: {warning}")
        if args.file:
            with open(args.file, encoding="utf-8", errors="ignore") as fh:
                numbers += parse_rc_numbers(fh.read())
        numbers = list(dict.fromkeys(numbers))
        if not numbers:
            ap.error("give --rc numbers, a --file list, a --pdf file, or --demo")
        if args.mode == "manual" and len(numbers) > 50:
            print(f"WARNING: manual mode asks you to type a captcha per card ({len(numbers)} cards) - "
                  "consider --mode text or --mode ocr for whole files.")

        client = EposClient(transport=args.transport)
        rows = []
        try:
            for i, rc in enumerate(numbers, 1):
                print(f"[{i}/{len(numbers)}] Checking {rc} ...")
                try:
                    if args.mode == "manual":
                        row = check_manual(client, rc)
                    else:
                        row = check_auto(client, rc, args.mode, args.captcha_text)
                except EposError as exc:
                    print(f"  ERROR: {exc}")
                    row = _placeholder(rc, str(exc))
                rows.append(row)
                print(f"  -> {row['verdict_label']}: {row['summary']}")
                human_delay(args.delay)
        finally:
            client.close()

    if args.out.lower().endswith(".xlsx"):
        with open(args.out, "wb") as fh:
            fh.write(results_to_xlsx(rows, source_rows or None))
    else:
        with open(args.out, "w", encoding="utf-8", newline="") as fh:
            fh.write(results_to_csv(rows, source_rows or None))
    print(f"\nWrote {args.out} ({len(rows)} card(s))")
    ok = sum(1 for r in rows if r["verdict"] == "SUCCESS")
    print(f"Summary: SUCCESS={ok}, others={len(rows) - ok} (see CSV)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
