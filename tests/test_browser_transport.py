"""Real-browser fallback: HTTP 404 -> Chromium client (faked, no network)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ration_check.browser_client import (
    BrowserEposClient,
    browser_available,
    find_chromium_executable,
    name_selector,
    want_headless,
)
from ration_check.client import CaptchaChallenge, EposClient, EposError, FormInfo
from ration_check.parser import parse_result_html
from ration_check.site_health import check_site_health

ROOT = os.path.join(os.path.dirname(__file__), "..")
FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def _load(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as fh:
        return fh.read()


class FakeBrowserClient:
    """Stand-in for BrowserEposClient recording how it was driven."""

    made = 0

    def __init__(self, base_url=None, timeout=30.0):
        FakeBrowserClient.made += 1
        self.base_url = base_url
        self.timeout = timeout
        self.form_url = "https://epos.jk.gov.in/SRC_Trans_Int"
        self.form = FormInfo(
            action_url=self.form_url, rc_field="txtRCNo",
            captcha_field="txtCaptcha", submit_field="btnSubmit",
            fields={"__VIEWSTATE": "abc"},
        )
        self.closed = False

    def open_form(self):
        return self.form

    def fetch_captcha(self):
        return CaptchaChallenge(image_bytes=b"\x89PNG-fake-browser")

    def submit(self, rc_number, captcha_text):
        parsed = parse_result_html(_load("sample_result.html"),
                                    rc_number_hint=rc_number)
        return "ok", parsed

    def close(self):
        self.closed = True


class FakeResp:
    def __init__(self, text="", status_code=404, url=""):
        self.text = text
        self.content = text.encode()
        self.status_code = status_code
        self.url = url
        self.headers = {}

    def close(self):
        pass


class All404Session:
    def __init__(self):
        self.headers = {}

    def request(self, method, url, **kwargs):
        return FakeResp(text="404 Not Found", url=url)


def _patch_browser(monkeypatch):
    FakeBrowserClient.made = 0
    monkeypatch.setattr("ration_check.browser_client.BrowserEposClient",
                        FakeBrowserClient)


def test_auto_transport_falls_back_to_browser_on_http_404(monkeypatch):
    _patch_browser(monkeypatch)
    monkeypatch.setenv("EPOS_TRANSPORT", "auto")
    client = EposClient()
    client.session = All404Session()
    info = client.open_form()
    assert info.rc_field == "txtRCNo"
    assert client.transport == "browser"
    challenge = client.fetch_captcha()
    assert challenge.image_bytes.startswith(b"\x89PNG")
    status, parsed = client.submit("011000250386", "1234")
    assert status == "ok"
    assert len(parsed.members) == 3
    client.close()
    assert client._browser is None


def test_forced_browser_transport_skips_http(monkeypatch):
    _patch_browser(monkeypatch)
    monkeypatch.setenv("EPOS_TRANSPORT", "browser")

    class ExplodingSession:
        headers = {}

        def request(self, *a, **k):
            raise AssertionError("HTTP must not be used in browser mode")

    client = EposClient()
    client.session = ExplodingSession()
    info = client.open_form()
    assert info.captcha_field == "txtCaptcha"
    assert client.transport == "browser"


def test_404s_then_http_timeout_still_falls_back_to_browser(monkeypatch):
    # User-PC shape: https variants answer 404, final http variant times
    # out. The timeout must not abort the browser fallback.
    import requests as _requests

    _patch_browser(monkeypatch)
    monkeypatch.setenv("EPOS_TRANSPORT", "auto")

    class FourOhFourThenTimeout:
        headers = {}

        def request(self, method, url, **kwargs):
            if url.startswith("http://"):
                raise _requests.exceptions.ConnectTimeout("timed out")
            return FakeResp(text="404 Not Found", url=url)

    client = EposClient()
    client.session = FourOhFourThenTimeout()
    info = client.open_form()
    assert info.rc_field == "txtRCNo"
    assert client.transport == "browser"
    client.close()


def test_http_transport_never_uses_browser(monkeypatch):
    _patch_browser(monkeypatch)
    monkeypatch.setenv("EPOS_TRANSPORT", "http")
    client = EposClient()
    client.session = All404Session()
    try:
        client.open_form()
        raise AssertionError("expected EposError on all-404 HTTP")
    except EposError as exc:
        assert "404" in str(exc)
    assert FakeBrowserClient.made == 0


def test_site_health_browser_step_recovers_from_404():
    def fake_get(url, timeout=None, headers=None):
        return FakeResp(text="not found", status_code=404, url=url)

    result = check_site_health(
        _get=fake_get,
        _resolve=lambda h: "203.0.113.1",
        _connect=lambda h, p, t: None,
        _browser_factory=lambda base_url, timeout: FakeBrowserClient(
            base_url=base_url, timeout=timeout),
    )
    assert result["verdict"] == "HEALTHY"
    assert result["browser_used"] is True
    assert result["captcha_ok"] is True
    steps = {s["name"]: s for s in result["steps"]}
    assert steps["Real browser (Chromium)"]["status"] == "ok"
    assert "Browser transport" in result["report"]


def test_browser_helpers():
    assert name_selector("txtRCNo") == '[name="txtRCNo"]'
    assert '\\"' in name_selector('a"b')
    exe = find_chromium_executable()
    assert exe is None or os.path.exists(exe)
    assert isinstance(browser_available(), bool)
    assert BrowserEposClient is not None


def test_want_headless_env_override(monkeypatch):
    monkeypatch.setenv("EPOS_BROWSER_HEADLESS", "0")
    assert want_headless() is False
    monkeypatch.setenv("EPOS_BROWSER_HEADLESS", "1")
    assert want_headless() is True
