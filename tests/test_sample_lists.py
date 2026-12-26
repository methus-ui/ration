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

def test_ui_has_no_demo_controls():
    """The product UI ships without demo/sample controls (removed by
    design): no demo buttons, no demo mode radio, no DEMO tag."""
    html = _read("templates/index.html")
    js = _read("static/app.js")
    for token in ('id="demoBtn"', 'id="sampleBtn"', 'id="demo30Btn"',
                  'value="demo"', "Preview Demo", "Load demo"):
        assert token not in html
    for token in ("demoBtn", "DEMO_30", "demo-tag", "sampleBtn", "demo30Btn"):
        assert token not in js


def test_results_have_search_filter_and_print():
    html = _read("templates/index.html")
    js = _read("static/app.js")
    css = _read("static/style.css")
    assert 'id="resultSearch"' in html and 'id="printBtn"' in html
    assert "data-filter" in js and "visibleResults" in js
    assert "window.print" in js
    assert "@media print" in css


def test_ui_has_no_download_app_option():
    """The Download-app (zip) option is removed from UI and backend;
    result-file downloads (CSV/Excel/HTML report) stay."""
    html = _read("templates/index.html")
    assert "/api/download.zip" not in html
    assert "Download app" not in html
    assert '@app.get("/api/download.zip")' not in _read("app.py")


def test_no_rules_card_and_tappable_transaction_details():
    html = _read("templates/index.html")
    js = _read("static/app.js")
    css = _read("static/style.css")
    assert 'id="rulesCard"' not in html
    assert "Checking rules" not in html
    assert "transaction details" in js.lower() and "txn-details" in js
    assert "touch-action: manipulation" in css


def test_branding_no_build_badge_and_mobile_menu():
    html = _read("templates/index.html")
    css = _read("static/style.css")
    js = _read("static/app.js")
    assert "FPS ePOS Register" in html
    assert "build-pill" not in html and "footer-build" not in html
    assert "Build {{" not in html and "Build:" not in html
    assert 'id="menuBtn"' in html and 'id="mobileMenu"' in html
    assert "aria-expanded" in html and 'id="howCard"' in html
    assert ".hamburger" in css and ".mobile-menu" in css
    assert "setMenu" in js and "matchMedia" in js
