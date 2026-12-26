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

    def request(self, method, url, **kwargs):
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
    challenge = client.fetch_captcha()
    assert challenge.image_bytes.startswith(b"\x89PNG")
    status, parsed = client.submit("011000250386", "1234")
    assert status == "ok"
    assert len(parsed.members) == 3
    # Hidden fields from the form were carried into the POST.
    sent = client.session.posts[0]
    assert sent["__VIEWSTATE"] == "abc123"
    assert sent[client.form.rc_field] == "011000250386"


def test_submit_flow_captcha_failed():
    client = EposClient()
    client.session = StubSession(fail_captcha=True)
    client.open_form()
    status, parsed = client.submit("011000250386", "wrong")
    assert status == "captcha_failed"
    assert parsed.captcha_error
