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


def test_check_service_button_desktop_full_steps():
    html = _read("templates/index.html")
    js = _read("static/app.js")
    assert ">Check service</button>" in html
    assert "Check NIC site health" not in html
    assert "Checking portal step by step" in js


def test_no_check_service_on_mobile_and_checking_spinner():
    html = _read("templates/index.html")
    css = _read("static/style.css")
    js = _read("static/app.js")
    # No Check service anywhere on mobile: no menu button, panel button
    # hidden <=880px, no mobile trigger in the network banner.
    assert "mobileServiceBtn" not in html and "mobileServiceBtn" not in js
    assert ".mobile-menu-btn" not in css
    assert "#siteHealthBtn { display: none; }" in css
    assert "sitehealth-trigger" in js  # desktop banner trigger remains
    # Checking loader stays advanced: spinner + shimmer progress.
    assert 'id="batchSpinner"' in html
    assert ".spinner" in css and "progressSlide" in css
    assert "batchSpinner" in js


def test_first_card_loading_note():
    html = _read("templates/index.html")
    js = _read("static/app.js")
    assert 'id="firstCardNote"' in html
    assert "up to a minute" in html
    assert "firstCardNote" in js


def test_search_box_design_and_no_mobile_netbanner():
    html = _read("templates/index.html")
    css = _read("static/style.css")
    js = _read("static/app.js")
    assert 'class="search-box"' in html and 'id="searchClearBtn"' in html
    assert ".search-box" in css and ".search-clear" in css
    assert "searchClear" in js
    assert "#netBanner { display: none" in css
    banner_fn = js.split("function renderNetBanner")[1].split("function loadHealth")[0]
    assert 'matchMedia("(max-width: 880px)")' in banner_fn


def test_fixed_captcha_row_hidden_unless_text_mode():
    css = _read("static/style.css")
    js = _read("static/app.js")
    # The row carries class="row" (display:flex), which used to
    # override the hidden attribute and show it for every mode.
    assert "[hidden] { display: none !important; }" in css
    assert 'mode === "text"' in js


def test_render_blueprint_present():
    yml = _read("render.yaml")
    assert "runtime: python" in yml
    assert "startCommand: python app.py" in yml
    assert "healthCheckPath: /api/health" in yml
    assert "arena/4434ec3e-ration" in yml  # until PR #1 merges to main
    guide = _read("DEPLOY_RENDER.md")
    assert "Blueprint" in guide and "datacenter" in guide


def test_no_docker_cloud_files_render_only():
    # Hosting is Render-only: no Dockerfile/compose/Oracle-VM files.
    for rel in ("Dockerfile", "docker-compose.yml", ".dockerignore",
                "HOSTING_FREE.md"):
        assert not os.path.exists(os.path.join(ROOT, rel)), rel
    assert "render.yaml" and os.path.exists(os.path.join(ROOT, "render.yaml"))


def test_web_manual_verdict_override_persists():
    js = _read("static/app.js")
    assert "verdict-select" in js
    assert "verdict-overrides:v1" in js and "localStorage" in js
    assert "overrideQuery" in js
    assert "currentMonthKey" in js
