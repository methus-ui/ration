"""End-to-end client flow against a stubbed portal session (no network)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ration_check.client import EposClient

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def _load(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as fh:
        return fh.read()


class FakeResp:
    def __init__(self, text="", content=b"", status_code=200, url=""):
        self.text = text
        self.content = content or text.encode()
        self.status_code = status_code
        self.url = url
        self.headers = {"Content-Type": "image/png"}


class StubSession:
    """GET form -> GET captcha -> POST result (or captcha-error page)."""

    def __init__(self, fail_captcha=False):
        self.headers = {}
        self.fail_captcha = fail_captcha
        self.posts = []
        self.urls = []

    def request(self, method, url, **kwargs):
        self.urls.append(url)
        if method == "GET" and "captcha_image" in url:
            return FakeResp(content=b"\x89PNG-fake", url=url)
        if method == "GET":
            return FakeResp(text=_load("form_page.html"), url=url)
        self.posts.append(kwargs.get("data") or {})
        if self.fail_captcha:
            return FakeResp(text="<html><body>Invalid Captcha</body></html>", url=url)
        return FakeResp(text=_load("sample_result.html"), url=url)


def test_submit_flow_ok():
    client = EposClient()
    client.session = StubSession()
    client.open_form()
    # Homepage is visited first (session cookies) before the form page.
    assert client.session.urls[0].rstrip("/") == "https://epos.jk.gov.in"
    challenge = client.fetch_captcha()
    assert challenge.image_bytes.startswith(b"\x89PNG")
    status, parsed = client.submit("011000250386", "1234")
    assert status == "ok"
    assert len(parsed.members) == 3
    # Hidden fields from the form were carried into the POST.
    sent = client.session.posts[0]
    assert sent["__VIEWSTATE"] == "abc123"
    assert sent[client.form.rc_field] == "011000250386"


class JspOnlySession(StubSession):
    """404 on bare, trailing-slash and /smartepos/ paths, form only at
    the root .jsp variant (portal behaviour reported from a user's PC)."""

    def request(self, method, url, **kwargs):
        if method == "GET" and url.startswith("https://epos.jk.gov.in/") and (
            "smartepos" in url or url.endswith("SRC_Trans_Int")
            or url.endswith("SRC_Trans_Int/")
        ):
            return FakeResp(text="404 not found", status_code=404, url=url)
        return super().request(method, url, **kwargs)


def test_open_form_falls_back_to_jsp_variant_on_404():
    client = EposClient(base_url="https://epos.jk.gov.in/SRC_Trans_Int")
    client.session = JspOnlySession()
    info = client.open_form()
    assert info.rc_field  # form discovered on the variant that worked
    assert client.form_url == "https://epos.jk.gov.in/SRC_Trans_Int.jsp"


def test_default_url_is_the_bare_page():
    # Bare path is the actual page (confirmed in a browser); .jsp and
    # /smartepos/ variants remain fallbacks in the candidate list.
    from ration_check.client import DEFAULT_URL, candidate_urls

    assert DEFAULT_URL == "https://epos.jk.gov.in/SRC_Trans_Int"
    candidates = candidate_urls(DEFAULT_URL)
    assert candidates[0] == DEFAULT_URL
    assert "https://epos.jk.gov.in/SRC_Trans_Int.jsp" in candidates
    assert "https://epos.jk.gov.in/smartepos/SRC_Trans_Int.jsp" in candidates
    assert "https://epos.jk.gov.in/smartepos/SRC_Trans_Int" in candidates


def test_ensure_ok_404_message_is_diagnostic():
    client = EposClient()
    resp = FakeResp(text="IIS 404.0 Not Found", status_code=404,
                    url="https://epos.jk.gov.in/SRC_Trans_Int")
    try:
        client._ensure_ok(resp)
        raise AssertionError("expected EposError")
    except Exception as exc:
        message = str(exc)
    assert "404" in message and "browser" in message.lower()


def test_submit_flow_captcha_failed():
    client = EposClient()
    client.session = StubSession(fail_captcha=True)
    client.open_form()
    status, parsed = client.submit("011000250386", "wrong")
    assert status == "captcha_failed"
    assert parsed.captcha_error
