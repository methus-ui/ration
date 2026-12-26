"""Example list files: template has no numbers; example list is clean."""
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ration_check.numbers import parse_rc_numbers

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def test_template_list_has_no_card_numbers():
    assert parse_rc_numbers(_read("sample_data/ration_card_numbers_template.txt")) == []


def test_example_card_list_is_clean():
    numbers = parse_rc_numbers(_read("sample_data/example_card_list.txt"))
    assert len(numbers) == 237
    assert len(set(numbers)) == 237
    assert all(re.fullmatch(r"\d{12}", n) for n in numbers)
    assert numbers[0] in _read("sample_data/example_card_list.csv")


def test_ui_has_no_demo_controls():
    html = _read("templates/index.html")
    js = _read("static/app.js")
    for token in ('id="demoBtn"', 'id="sampleBtn"', 'id="demo30Btn"',
                  'value="demo"', "Preview Demo", "Load demo"):
        assert token not in html
    for token in ("demoBtn", "DEMO_30", "demo-tag", "sampleBtn", "demo30Btn"):
        assert token not in js


def test_check_service_button_mobile_short_output():
    html = _read("templates/index.html")
    js = _read("static/app.js")
    assert ">Check service</button>" in html
    assert "Check NIC site health" not in html
    assert "Service not reachable" in js and "Service reachable" in js
    assert 'matchMedia("(max-width: 880px)")' in js


def test_mobile_menu_service_button_and_checking_spinner():
    html = _read("templates/index.html")
    css = _read("static/style.css")
    js = _read("static/app.js")
    assert 'id="mobileServiceBtn"' in html
    assert ".mobile-menu-btn" in css and "#siteHealthBtn" in css
    assert '["HEALTHY", "DEGRADED"].includes' in js
    assert "/api/health?fresh=1" not in js.split("async function runSiteHealth")[1]
    assert 'id="batchSpinner"' in html
    assert ".spinner" in css and "progressSlide" in css
    assert "batchSpinner" in js
