"""Sample/demo list files: numbers removed from sample, 30-number demo list."""
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ration_check.numbers import parse_rc_numbers

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def test_sample_list_has_no_card_numbers():
    assert parse_rc_numbers(_read("sample_data/ration_numbers.txt")) == []


def test_demo_30_list_has_30_unique_numbers():
    numbers = parse_rc_numbers(_read("sample_data/demo_30_numbers.txt"))
    assert len(numbers) == 30
    assert len(set(numbers)) == 30
    assert all(re.fullmatch(r"\d{12}", n) for n in numbers)


def test_demo_30_matches_first_30_of_yarigund_list():
    demo = parse_rc_numbers(_read("sample_data/demo_30_numbers.txt"))
    full = parse_rc_numbers(_read("sample_data/yarigund_ration_numbers.txt"))
    assert demo == full[:30]


def test_ui_demo30_array_matches_demo_file():
    js = _read("static/app.js")
    match = re.search(r"const DEMO_30 = \[(.*?)\];", js, re.S)
    assert match, "DEMO_30 array not found in app.js"
    assert re.findall(r'"(\d{12})"', match.group(1)) == parse_rc_numbers(
        _read("sample_data/demo_30_numbers.txt"))
