"""Real-browser fallback: HTTP 404 -> Chromium client (faked, no network)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ration_check.browser_client import (
    BrowserEposClient,
    browser_available,
    find_chromium_executable,
    name_selector,
    should_retry_headless,
    summarize_attempts,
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

    def submit(self, rc_number, captcha_text, blind=False, mode="normal"):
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


class _FakeResponse:
    def __init__(self, status):
        self.status = status


class _FakePage:
    """Minimal async page double driven by a handler(url, page) callable.

    Handler returns (status, html) or an Exception instance to raise
    (it may set page.url/page._html first to simulate landing despite
    goto raising, e.g. ERR_ABORTED on redirect).
    """

    def __init__(self, handler):
        self.handler = handler
        self.url = ""
        self._html = ""
        self.gotos = []

    async def goto(self, url, wait_until=None, timeout=None, referer=None):
        self.gotos.append(url)
        result = self.handler(url, self)
        if isinstance(result, Exception):
            raise result
        status, html = result
        self.url = url
        self._html = html
        return _FakeResponse(status)

    async def content(self):
        return self._html

    async def wait_for_timeout(self, ms):
        pass

    async def wait_for_load_state(self, state, timeout=None):
        pass

    async def evaluate(self, expr, arg=None):
        return []

    def on(self, event, handler):
        pass

    def locator(self, selector):
        class _Loc:
            @property
            def first(self):
                return self

            async def count(self):
                return 0

            async def click(self):
                pass

            async def wait_for(self, state=None, timeout=None):
                pass

            async def fill(self, value):
                pass

        return _Loc()


def _browser_client_with_page(handler):
    client = BrowserEposClient(
        base_url="https://epos.jk.gov.in/SRC_Trans_Int", timeout=5, headless=True)
    client._page = _FakePage(handler)
    return client


def test_browser_open_form_visits_homepage_first_for_cookies():
    import asyncio

    state = {"home": False}

    def handler(url, page):
        if url.rstrip("/") == "https://epos.jk.gov.in":
            state["home"] = True
            return 200, "<html><body>dashboard</body></html>"
        if "SRC_Trans_Int" in url:
            if state["home"]:
                return 200, _load("form_page.html")
            return 404, "<html><body>404</body></html>"
        return 404, ""

    client = _browser_client_with_page(handler)
    form = asyncio.run(client._open_form())
    assert form.rc_field
    assert client._page.gotos[0].rstrip("/") == "https://epos.jk.gov.in"


def test_browser_open_form_reports_every_attempt_on_failure():
    import asyncio

    def handler(url, page):
        if url.rstrip("/") == "https://epos.jk.gov.in":
            return RuntimeError("net::ERR_CONNECTION_CLOSED")
        if url == "https://epos.jk.gov.in/SRC_Trans_Int":
            return 404, "<html><body>404</body></html>"
        return RuntimeError("net::ERR_ABORTED")

    client = _browser_client_with_page(handler)
    try:
        asyncio.run(client._open_form())
        raise AssertionError("expected EposError")
    except EposError as exc:
        message = str(exc)
    assert "Attempts:" in message
    assert "homepage" in message and "ERR_CONNECTION_CLOSED" in message
    assert "HTTP 404" in message
    assert "ERR_ABORTED" in message


def test_browser_open_form_salvages_form_when_goto_raises():
    import asyncio

    def handler(url, page):
        if url.rstrip("/") == "https://epos.jk.gov.in":
            return 200, "<html><body>dashboard</body></html>"
        if "SRC_Trans_Int" in url:
            page.url = url
            page._html = _load("form_page.html")
            return RuntimeError("net::ERR_ABORTED")
        return 404, ""

    client = _browser_client_with_page(handler)
    form = asyncio.run(client._open_form())
    assert form.rc_field == "ctl00_MainContent_txtRCNo"


def test_browser_open_form_via_homepage_menu_click():
    import asyncio

    class MenuPage(_FakePage):
        def locator(self, selector):
            page = self

            class _Loc:
                @property
                def first(self):
                    return self

                async def count(self):
                    return 1 if "Beneficiary" in selector else 0

                async def click(self):
                    page.url = "https://epos.jk.gov.in/SRC_Trans_Int"
                    page._html = _load("form_page.html")

                async def wait_for(self, state=None, timeout=None):
                    pass

            return _Loc()

    def handler(url, page):
        if url.rstrip("/") == "https://epos.jk.gov.in":
            return 200, "<html><body>dashboard menu</body></html>"
        return 404, "<html><body>404 direct</body></html>"

    client = BrowserEposClient(
        base_url="https://epos.jk.gov.in/SRC_Trans_Int", timeout=5, headless=True)
    client._page = MenuPage(handler)
    form = asyncio.run(client._open_form())
    assert form.rc_field == "ctl00_MainContent_txtRCNo"


def test_browser_open_form_via_js_click_on_menu_item():
    import asyncio

    class JsClickPage(_FakePage):
        async def evaluate(self, expr, arg=None):
            if "closest" in expr:
                self.url = "https://epos.jk.gov.in/SRC_Trans_Int"
                self._html = _load("form_page.html")
                return "LI :: SRC_Trans_Int"
            if "a[href]" in expr:
                return {"title": "dash", "url": "https://epos.jk.gov.in/",
                        "anchors": [], "benef": []}
            if "get_Public_Menus" in expr:
                return {"objs": [], "strs": []}
            return []

    def handler(url, page):
        if url.rstrip("/") == "https://epos.jk.gov.in":
            return 200, "<html><body>dashboard</body></html>"
        return 404, "<html><body>404</body></html>"

    client = BrowserEposClient(
        base_url="https://epos.jk.gov.in/SRC_Trans_Int", timeout=5, headless=True)
    client._page = JsClickPage(handler)
    form = asyncio.run(client._open_form())
    assert form.rc_field == "ctl00_MainContent_txtRCNo"


def test_spa_form_discovery_without_classic_form():
    import asyncio

    class SpaPage(_FakePage):
        async def evaluate(self, expr, arg=None):
            if "querySelectorAll('input')" in expr:
                return {
                    "inputs": [{"name": "rcNumber", "id": "rcNumber",
                                "type": "text", "placeholder": "Ration Card Number",
                                "label": "RC Number"}],
                    "selects": [], "buttons": [{"name": "", "id": "", "text": "Search"}],
                    "imgs": [], "title": "Beneficiary",
                    "url": "https://epos.jk.gov.in/beneficiary",
                    "text": "Beneficiary Details",
                }
            return []

    def handler(url, page):
        page.url = url
        page._html = "<html><body>react spa, no form element</body></html>"
        return 200, page._html

    client = BrowserEposClient(
        base_url="https://epos.jk.gov.in/beneficiary", timeout=5, headless=True)
    client._page = SpaPage(handler)
    client._page.url = "https://epos.jk.gov.in/beneficiary"
    client._page._html = "<html><body>react spa, no form element</body></html>"
    form = asyncio.run(client._try_discover())
    assert form is not None
    assert form.rc_field == "rcNumber"
    assert form.captcha_field == ""
    assert client._submit_text == "Search"


def test_app_build_helper_returns_nonempty_string():
    import app as app_module

    build = app_module._app_build()
    assert isinstance(build, str) and build


def test_browser_open_form_follows_homepage_anchor():
    import asyncio

    class AnchorPage(_FakePage):
        async def evaluate(self, expr, arg=None):
            if "a[href]" in expr:
                return {"title": "dash", "url": "https://epos.jk.gov.in/",
                        "anchors": [["SRC_Trans_Int", "Beneficiary Details"]],
                        "benef": []}
            if "get_Public_Menus" in expr:
                return {"objs": [], "strs": []}
            return []

    def handler(url, page):
        if url.rstrip("/") == "https://epos.jk.gov.in":
            return 200, "<html><body>dashboard</body></html>"
        if "SRC_Trans_Int" in url:
            return 200, _load("form_page.html")
        return 404, ""

    client = BrowserEposClient(
        base_url="https://epos.jk.gov.in/SRC_Trans_Int", timeout=5, headless=True)
    client._page = AnchorPage(handler)
    form = asyncio.run(client._open_form())
    assert form.rc_field == "ctl00_MainContent_txtRCNo"


def test_doh_helpers(monkeypatch):
    from ration_check import browser_client as bc

    payload = {"Answer": [
        {"type": 1, "data": "203.0.113.5"},
        {"type": 28, "data": "2001:db8::1"},
        {"type": 1, "data": "203.0.113.6"},
    ]}
    assert bc.parse_doh_answers(payload) == ["203.0.113.5", "203.0.113.6"]
    assert bc.parse_doh_answers({}) == []
    assert bc.parse_doh_answers(None) == []

    monkeypatch.setattr(bc.socket, "gethostbyname", lambda h: "103.195.217.181")
    monkeypatch.setattr(bc, "doh_ips", lambda h: ["203.0.113.5"])
    assert bc.find_doh_ip("epos.jk.gov.in") == "203.0.113.5"
    monkeypatch.setattr(bc, "doh_ips", lambda h: ["103.195.217.181"])
    assert bc.find_doh_ip("epos.jk.gov.in") is None


def test_headless_is_default_and_retry_helper(monkeypatch):
    monkeypatch.delenv("EPOS_BROWSER_HEADLESS", raising=False)
    assert want_headless() is True
    err = EposError("x TargetClosedError: Page.goto closed y")
    assert should_retry_headless(err, headless=False) is True
    assert should_retry_headless(err, headless=True) is False
    assert should_retry_headless(EposError("HTTP 404"), headless=False) is False


def test_summarize_attempts_keeps_early_diagnostics():
    attempts = ["homepage snapshot: {...}"] + [
        f"https://epos.jk.gov.in/SRC_Trans_Int -> TargetClosedError: Page.goto: closed"
    ] * 6 + ["homepage JS click failed -> TargetClosedError"]
    summary = summarize_attempts(attempts)
    assert "homepage snapshot" in summary
    assert "6 candidate URLs -> TargetClosedError" in summary
    assert summary.count("Page.goto") == 0


def test_browser_open_form_fast_path_known_url():
    import asyncio

    def handler(url, page):
        if url.rstrip("/") == "https://epos.jk.gov.in":
            return 200, "<html><body>dashboard</body></html>"
        if "SRC_Trans_Int" in url:
            return 200, _load("form_page.html")
        return 404, ""

    client = _browser_client_with_page(handler)
    form1 = asyncio.run(client._open_form())
    assert form1.rc_field
    client._page.gotos.clear()
    form2 = asyncio.run(client._open_form())
    assert form2.rc_field
    # Second open reuses the form already on screen (no navigation at all)
    assert client._page.gotos == []


def test_run_auto_random_solver_uses_random_6digit(monkeypatch):
    import app as app_module

    sent = []

    class FakeClient:
        def open_form(self):
            return FormInfo(rc_field="rc_no", captcha_field="captcha")

        def fetch_captcha(self):
            return CaptchaChallenge(image_bytes=b"\x89PNG")

        def submit(self, rc, text, blind=False, mode="normal"):
            sent.append(text)
            parsed = parse_result_html(_load("sample_result.html"),
                                        rc_number_hint=rc)
            return "ok", parsed

        def close(self):
            pass

    monkeypatch.setattr(app_module, "human_delay", lambda s=1.0: None)

    def run(solver, captcha_text):
        sent.clear()
        job = {"client": FakeClient(), "queue": ["011000250386"],
               "results": [], "index": 0}
        out = app_module._run_auto(job, solver, captcha_text)
        assert out["done"] and len(job["results"]) == 1
        return job

    job = run("random", "1234")
    assert len(sent[0]) == 6 and sent[0].isdigit()
    assert job.get("current_rc") == "011000250386"
    assert app_module._job_payload(job, "j1")["current_rc"] == "011000250386"

    run("text", "1234")  # UI default counts as unset -> random 6-digit
    assert len(sent[0]) == 6 and sent[0].isdigit()

    run("text", "999888")  # explicit fixed text respected
    assert sent[0] == "999888"


def test_run_auto_card_error_does_not_abort_batch(monkeypatch):
    import app as app_module

    calls = {"n": 0}

    class FlakyClient:
        def open_form(self):
            calls["n"] += 1
            if calls["n"] <= 3:  # first card: every strategy attempt fails
                raise EposError("No captcha image found on the portal form")
            return FormInfo(rc_field="rc_no", captcha_field="captcha")

        def fetch_captcha(self):
            return CaptchaChallenge(image_bytes=b"\x89PNG")

        def submit(self, rc, text, blind=False, mode="normal"):
            parsed = parse_result_html(_load("sample_result.html"),
                                        rc_number_hint=rc)
            return "ok", parsed

        def close(self):
            pass

    monkeypatch.setattr(app_module, "human_delay", lambda s=1.0: None)
    job = {"client": FlakyClient(), "queue": ["011000250386", "011000250092"],
           "results": [], "index": 0}
    out = app_module._run_auto(job, "random", "1234")
    assert out["done"] and len(job["results"]) == 2
    assert job["results"][0]["verdict"] == "MANUAL_CHECK"
    assert job["results"][1]["verdict"] == "SUCCESS"


def test_run_auto_directpost_first_succeeds_without_fetching_captcha(monkeypatch):
    import app as app_module

    seen = []

    class DirectPostClient:
        def open_form(self):
            return FormInfo(rc_field="rc_no", captcha_field="captcha")

        def fetch_captcha(self):
            raise AssertionError("directpost success must not fetch the captcha image")

        def submit(self, rc, text, blind=False, mode="normal"):
            seen.append((text, mode))
            parsed = parse_result_html(_load("sample_result.html"), rc_number_hint=rc)
            return ("ok", parsed) if mode == "directpost" else ("captcha_failed", parsed)

        def close(self):
            pass

    monkeypatch.setattr(app_module, "human_delay", lambda s=1.0: None)
    job = {"client": DirectPostClient(), "queue": ["011000250386"], "results": [], "index": 0}
    out = app_module._run_auto(job, "random", "1234")
    assert out["done"]
    assert seen and seen[0][1] == "directpost"  # directpost was the first strategy
    assert len(seen[0][0]) == 6 and seen[0][0].isdigit()
    assert job["results"][0]["verdict"] == "SUCCESS"


def test_run_auto_placeholder_has_no_column_gate_noise(monkeypatch):
    import app as app_module

    class FailClient:
        def open_form(self):
            return FormInfo(rc_field="rc_no", captcha_field="captcha")

        def fetch_captcha(self):
            return CaptchaChallenge(image_bytes=b"\x89PNG")

        def submit(self, rc, text, blind=False, mode="normal"):
            parsed = parse_result_html("<html></html>", rc_number_hint=rc)
            return "captcha_failed", parsed

        def close(self):
            pass

    monkeypatch.setattr(app_module, "human_delay", lambda s=1.0: None)
    job = {"client": FailClient(), "queue": ["011000250386"], "results": [], "index": 0}
    app_module._run_auto(job, "random", "1234")
    r = job["results"][0]
    assert r["verdict"] == "MANUAL_CHECK"
    assert r["column_status"] == ""
    assert r["missing_columns"] == []
    assert r["expected_commodities"] == []


def test_embedded_captcha_candidates():
    from ration_check.browser_client import _embedded_captcha_candidates

    html = (
        "<script>var captchaCode = 'Ab3xY9'; var other = 'hello';</script>"
        "<input name='captcha' value=\"zz42\">"
    )
    found = _embedded_captcha_candidates(html)
    assert "Ab3xY9" in found
    assert "captcha" not in found
    assert _embedded_captcha_candidates("<p>nothing here</p>") == []
    assert _embedded_captcha_candidates("") == []


def test_sdms_endpoint_derivation():
    from ration_check.browser_client import _sdms_endpoint

    assert _sdms_endpoint("https://epos.jk.gov.in/SRC_Trans_Int") == \
        "https://epos.jk.gov.in/Epos_Spring/sdms/SRC_Trans_Int"
    assert _sdms_endpoint("") == ""
    assert _sdms_endpoint("not a url") == ""


def test_direct_payload_exact_shape():
    from ration_check.browser_client import _direct_payload

    payload = _direct_payload("011000250089", "12", "2026", "ae05T0",
                              "98f051f0-83cf-4acb-8062-1b372590b57f")
    assert payload == {"month": "12", "year": "2026",
                       "src_no": "011000250089", "captcha": "ae05T0",
                       "salt": "98f051f0-83cf-4acb-8062-1b372590b57f"}
    no_salt = _direct_payload("011000250089", "12", "2026", "123456", "")
    assert "salt" not in no_salt

def test_parse_direct_response_json_wrapped_html():
    import json as _json

    from ration_check.browser_client import _parse_direct_response

    sample = _load("sample_result.html")
    parsed, outcome = _parse_direct_response(
        _json.dumps({"data": {"html": sample}}), "011000250386")
    assert outcome == "ok"
    assert parsed.found
    assert parsed.rc_number == "011000250386"


def test_parse_sdms_json_aay_success():
    import json as _json

    from ration_check.browser_client import _parse_direct_response
    from ration_check.logic import evaluate

    payload = {
        "respcode": "200", "respmsg": "Success",
        "beneficaryMemberHeading": (
            "District : Budgam Taluk : Magam B FPS Id : 100201300032 "
            "Status : online Scheme : AAY"),
        "beneficaryMemberList": [
            {"slNo": 1, "memberName": "Firdous Ahmad Dar",
             "memberId": "01100025008908", "gender": "Male",
             "status": "Active", "uid": "seeded",
             "verificationStatus": "XXXX-XXXX-1162"},
            {"slNo": 2, "memberName": "Tahjid Bashir",
             "memberId": "01100025008906", "gender": "Female",
             "status": "Active", "uid": "seeded",
             "verificationStatus": "XXXX-XXXX-6389"},
            {"slNo": 3, "memberName": "Javid Ahmad Dar",
             "memberId": "01100025008905", "gender": "Male",
             "status": "Active", "uid": "seeded",
             "verificationStatus": "XXXX-XXXX-2557"},
            {"slNo": 4, "memberName": "Shagufta Nabi",
             "memberId": "01100025008909", "gender": "Female",
             "status": "Active", "uid": "seeded",
             "verificationStatus": "XXXX-XXXX-6229"},
        ],
        "beneficaryEntitlementHeading": "Entitlement for RC :011000250089",
        "beneficaryEntitlementList": [{"atta": 1.0, "saayRice": 35.0, "fRice": 34.0}],
        "beneficaryAuthenticationHeading": "Authentications",
        "beneficaryAuthenticationList": [
            {"slNo": 1, "fpsId": "100201300032", "authType": "Bio",
             "memberName": "Firdous Ahmad Dar", "errorCode": "100",
             "errorDesc": "Success", "date": "25-12-2026", "totalAuth": "2"}],
        "beneficaryTransHeading": "Transaction Details",
        "beneficaryTransList": [
            {"slNo": 1, "memberName": "Firdous Ahmad Dar",
             "fpsId": "100201300032", "month": "December", "year": "2026",
             "date": "25-12-2026", "availType": "Bio",
             "atta": 1, "saayRice": 35, "fRice": 34}],
    }
    parsed, outcome = _parse_direct_response(_json.dumps(payload), "011000250089")
    assert outcome == "ok" and parsed.found
    assert parsed.scheme == "AAY"
    assert len(parsed.members) == 4
    assert parsed.entitlement == {"Atta": 1.0, "SAAY Rice": 35.0, "FRice": 34.0}
    assert evaluate(parsed, source="live")["verdict"] == "SUCCESS"


def test_parse_sdms_json_no_data():
    import json as _json

    from ration_check.browser_client import _parse_direct_response

    payload = {"respcode": "204", "respmsg": "No data found",
               "beneficaryMemberList": None, "beneficaryEntitlementList": None}
    parsed, outcome = _parse_direct_response(_json.dumps(payload), "011000250076")
    assert outcome == "notfound" and not parsed.found


def test_page_month_year_uses_today():
    import asyncio
    import datetime

    from ration_check.browser_client import _page_month_year

    month, year = asyncio.run(_page_month_year(None))
    today = datetime.date.today()
    assert (month, year) == (str(today.month), str(today.year))


def test_hunt_salt():
    from ration_check.browser_client import _hunt_salt

    html = "<script>var salt = '98f051f0-83cf-4acb-8062-1b372590b57f';</script>"
    assert _hunt_salt(html) == "98f051f0-83cf-4acb-8062-1b372590b57f"
    html2 = "<input name='salt' value='0ba94dbe-d8d5-498b-8129-60e2b8026097'>"
    assert _hunt_salt(html2) == "0ba94dbe-d8d5-498b-8129-60e2b8026097"
    assert _hunt_salt("<p>no salt here</p>") == ""


def test_parse_sdms_json_plural_auth_key_and_html_heading():
    import json as _json

    from ration_check.browser_client import _parse_direct_response

    payload = {
        "respcode": "200", "respmsg": "Success",
        "benficaryMemberHeading": (
            "<span>District :</span> Budgam <span>Taluk :</span> Magam B "
            "<span>FPS Id :</span> 100201300032 <span>Scheme :</span> AAY"),
        "benficaryMemberList": [
            {"slNo": 1, "memberName": "Firdous Ahmad Dar",
             "memberId": "01100025008908", "gender": "Male",
             "status": "Active", "uid": "seeded",
             "verificationStatus": "XXXX-XXXX-1162"},
            {"slNo": 2, "memberName": "Tahjid Bashir",
             "memberId": "01100025008906", "gender": "Female",
             "status": "Active", "uid": "seeded",
             "verificationStatus": "XXXX-XXXX-6389"},
        ],
        "benficaryEntitlementHeading": "Entitlement",
        "benficaryEntitlementList": [
            {"commodity": "Atta", "quantity": "1.000"},
            {"commodity": "SAAY Rice", "quantity": "35.000"},
            {"commodity": "FRice", "quantity": "34.000"},
        ],
        "benficaryAuthenticationsList": [
            {"fpsId": "100201300032", "authType": "Bio",
             "memberName": "Firdous Ahmad Dar", "errorCode": "100",
             "errorDesc": "Success", "date": "25-12-2026", "totalAuth": "2"}],
        "benficaryTransList": [
            {"memberName": "Firdous Ahmad Dar", "month": "December",
             "year": "2026", "date": "25-12-2026", "availType": "Bio",
             "atta": 1, "saayRice": 35, "fRice": 34}],
    }
    parsed, outcome = _parse_direct_response(_json.dumps(payload), "011000250089")
    assert outcome == "ok" and parsed.found
    assert parsed.scheme == "AAY"
    assert parsed.district == "Budgam"
    assert parsed.entitlement == {"Atta": 1.0, "SAAY Rice": 35.0, "FRice": 34.0}
    assert len(parsed.authentications) == 1
    assert parsed.authentications[0].error_code == "100"
    assert parsed.transactions[0].commodities == {
        "Atta": 1.0, "SAAY Rice": 35.0, "FRice": 34.0}


def test_parse_sdms_json_small_aay_nbsp_heading():
    # User screenshot RC 011000250081: 1-member AAY, Done with only
    # Atta + FRice. Heading carries &nbsp; entities; scheme must still
    # be detected as AAY so the card is judged by the AAY <=3 rule.
    import json as _json

    from ration_check.browser_client import _parse_direct_response
    from ration_check.logic import evaluate

    payload = {
        "respcode": "200", "respmsg": "Success",
        "benficaryMemberHeading": (
            "District&nbsp;:&nbsp;Budgam Taluk&nbsp;:&nbsp;Magam B "
            "FPS Id&nbsp;:&nbsp;100201300032 Status&nbsp;:&nbsp;online "
            "Scheme&nbsp;:&nbsp;AAY"),
        "benficaryMemberList": [
            {"slNo": 1, "memberName": "Mehmooda Bano",
             "memberId": "01100025008101", "gender": "Female",
             "status": "Active", "uid": "seeded",
             "verificationStatus": "XXXX-XXXX-0802"}],
        "benficaryEntitlementHeading": "Entitlement for RC :011000250081",
        "benficaryEntitlementList": [{"atta": 1.0, "fRice": 34.0}],
        "benficaryAuthenticationsList": [
            {"fpsId": "100201300032", "authType": "Bio",
             "memberName": "Mehmooda Bano", "errorCode": "100",
             "errorDesc": "Success", "date": "20-12-2026", "totalAuth": "1"}],
        "benficaryTransList": [
            {"memberName": "Mehmooda Bano", "month": "December",
             "year": "2026", "date": "20-12-2026", "availType": "Bio",
             "atta": 1, "fRice": 34}],
    }
    parsed, outcome = _parse_direct_response(_json.dumps(payload), "011000250081")
    assert outcome == "ok" and parsed.found
    assert parsed.scheme == "AAY"
    assert parsed.entitlement == {"Atta": 1.0, "FRice": 34.0}
    result = evaluate(parsed, source="live")
    assert result["expected_commodities"] == ["Atta", "FRice"]
    assert result["verdict"] == "SUCCESS"


def test_parse_sdms_json_qty_priority_and_null_skip():
    import json as _json

    from ration_check.browser_client import _parse_direct_response

    payload = {
        "respcode": "200", "respmsg": "Success",
        "benficaryMemberHeading": "District : Budgam Scheme : PHH",
        "benficaryMemberList": [
            {"slNo": 1, "memberName": "Mohammad Farooq Bhat",
             "memberId": "01100025024101", "gender": "Male",
             "status": "Active", "uid": "seeded",
             "verificationStatus": "XXXX-XXXX-0001"}],
        "benficaryEntitlementList": [
            {"atta": 0, "attaQty": "0.750", "pmfRice": 0,
             "pmfRiceQty": "10.000", "fRice": 0, "fRiceQty": "14.250"}],
        "benficaryAuthenticationsList": [
            {"fpsId": "100201300032", "authType": "Bio",
             "memberName": "Mohammad Farooq Bhat", "errorCode": "100",
             "errorDesc": "Success", "date": None,
             "transactionDate": "20-12-2026", "totalAuth": "1"}],
        "benficaryTransList": [
            {"memberName": "Mohammad Farooq Bhat", "fpsId": 100201300032,
             "month": "December", "year": "2026", "availType": "Bio",
             "attaQty": "0.750", "pmfRiceQty": "10.000", "fRiceQty": "14.250"}],
    }
    parsed, outcome = _parse_direct_response(_json.dumps(payload), "011000250241")
    assert outcome == "ok" and parsed.found
    assert parsed.entitlement == {"Atta": 0.75, "PMF Rice": 10.0, "FRice": 14.25}
    assert parsed.authentications[0].date == "20-12-2026"
    assert parsed.transactions[0].commodities == {
        "Atta": 0.75, "PMF Rice": 10.0, "FRice": 14.25}


def test_parse_sdms_json_nested_and_unit_quantities():
    import json as _json

    from ration_check.browser_client import _parse_direct_response

    payload = {
        "respcode": "200", "respmsg": "Success",
        "benficaryMemberHeading": "Scheme : PHH",
        "benficaryMemberList": [
            {"slNo": 1, "memberName": "Mohammad Farooq Bhat",
             "memberId": "01100025024101", "gender": "Male",
             "status": "Active", "uid": "seeded",
             "verificationStatus": "XXXX-XXXX-0001"}],
        "benficaryEntitlementList": [
            {"atta": {"qty": "0.750 Kg"}, "pmfRice": "10.000 Kg",
             "fRice": {"December": "14.250"}}],
        "benficaryAuthenticationsList": [
            {"fpsId": "100201300032", "authType": "Bio",
             "memberName": "Mohammad Farooq Bhat", "errorCode": "100",
             "errorDesc": "Success", "date": "20-12-2026", "totalAuth": "1"}],
        "benficaryTransList": [
            {"memberName": "Mohammad Farooq Bhat", "fpsId": 100201300032,
             "month": "December", "year": "2026", "availType": "Bio",
             "atta": {"qty": "0.750"}, "pmfRice": "10.000 Kg",
             "fRice": "14.250"}],
    }
    parsed, outcome = _parse_direct_response(_json.dumps(payload), "011000250241")
    assert outcome == "ok" and parsed.found
    assert parsed.entitlement == {"Atta": 0.75, "PMF Rice": 10.0, "FRice": 14.25}
    assert parsed.transactions[0].commodities == {
        "Atta": 0.75, "PMF Rice": 10.0, "FRice": 14.25}


def test_parse_sdms_json_exact_portal_shapes():
    """Real portal excerpts (RC 011000250076): snake_case members,
    allocation_qty entitlement, commoditylist transactions."""
    import copy
    import json as _json

    from ration_check.browser_client import _parse_direct_response
    from ration_check.logic import evaluate

    member = {"member_id": "01100025007601", "rc_id": "011000250076",
              "member_name_en": "Ghulam Mohammad Ganie", "mob_no": "8803934649",
              "active": "Active", "scheme_short_name": "AAY", "uid": "seeded",
              "fps_id": "100201300032", "gender_type_gt_type_id": "Male",
              "dist_name_en": "Budgam", "afso_name_en": "Magam B",
              "kyc_uid": "XXXX-XXXX-1415", "member_age": 46, "scheme_id": 2,
              "fpsStatus": "NA", "shopType": "S"}
    members = []
    for i in range(5):
        m = dict(member); m["member_id"] = f"0110002500760{i + 1}"
        members.append(m)

    def comm(short, allot):
        return {"allot_month": 0, "allot_year": 0, "comm_code": 0,
                "comm_name_en": None, "comm_name_ll": None,
                "availed_qty": None, "unit_type": "Kg", "type_ll": None,
                "scheme_id": 0, "scheme_desc": None, "comm_scheme": None,
                "source_type": None, "comm_short": short,
                "unit_type_scm": None, "comm_id": 7, "saleQty": None,
                "allomtQty": 0.0, "total_cards": 0, "avail_cards": 0,
                "avail_qty": None, "availed_per": None, "unit": None,
                "qty_1": None, "alot_month": 0, "alot_year": 0,
                "scheme_type": None, "scheme_name_en": None,
                "comm_measure_unit": None, "scheme_short_name": None,
                "rate": None, "zerocount": 0, "nonzerocount": 0,
                "recqty": None, "allocation_type": None, "allot_qty": allot,
                "sale_qty": None, "nfsasaleQty": 0.0, "statesaleQty": 0.0}

    payload = {
        "respcode": "200", "respmsg": "Success",
        "benficaryMemberList": members,
        "benficaryEntitlementList": [
            {"comm_name_eng": "Atta", "unit_type": "Kg",
             "allocation_qty": "1.000", "bal_quantity_entitled": "0.000",
             "month_short_name": "December"},
            {"comm_name_eng": "SAAY Rice", "unit_type": "Kg",
             "allocation_qty": "15.000", "bal_quantity_entitled": "0.000",
             "month_short_name": "December"},
            {"comm_name_eng": "FRice", "unit_type": "Kg",
             "allocation_qty": "34.000", "bal_quantity_entitled": "0.000",
             "month_short_name": "December"}],
        "benficaryAuthenticationsList": [
            {"fps_id": "100201300032", "auth_type": "Fusion",
             "response_code": "100", "error_desc": "Success",
             "member_name_en": "Ghulam Mohammad Ganie",
             "auth_time": "19-12-2026", "total": 2}],
        "benficaryTransList": [
            {"trans_status": "Bio", "port_fpsid": "100201300032",
             "availed_member_name": "Ghulam Mohammad Ganie", "month": 12,
             "year": 2026, "alot_month": 12, "alot_year": 2026,
             "avail_date": "19-12-2026",
             "commoditylist": [comm("Atta", 1.0), comm("SAAY Rice", 15.0),
                               comm("FRice", 34.0)]}],
    }
    parsed, outcome = _parse_direct_response(_json.dumps(payload),
                                             "011000250076")
    assert outcome == "ok" and parsed.found
    assert parsed.scheme == "AAY" and len(parsed.members) == 5
    assert parsed.members[0].name == "Ghulam Mohammad Ganie"
    assert parsed.fps_id == "100201300032" and parsed.district == "Budgam"
    assert parsed.entitlement == {"Atta": 1.0, "SAAY Rice": 15.0,
                                  "FRice": 34.0}
    assert parsed.transactions[0].commodities == {
        "Atta": 1.0, "SAAY Rice": 15.0, "FRice": 34.0}
    assert parsed.transactions[0].avail_type == "Bio"
    assert parsed.transactions[0].avail_date == "19-12-2026"
    auth = parsed.authentications[0]
    assert auth.error_code == "100" and auth.is_success
    assert auth.date == "19-12-2026" and auth.auth_type == "Fusion"
    assert evaluate(parsed)["verdict"] == "SUCCESS"

    # Partial lift: balance still shows 10 kg of FRice -> availed 24.
    partial = copy.deepcopy(payload)
    partial["benficaryEntitlementList"][2]["bal_quantity_entitled"] = "10.000"
    parsed2, outcome2 = _parse_direct_response(_json.dumps(partial),
                                               "011000250076")
    assert outcome2 == "ok"
    assert parsed2.transactions[0].commodities["FRice"] == 24.0
    assert evaluate(parsed2)["verdict"] == "PARTIAL"
