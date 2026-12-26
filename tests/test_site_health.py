"""Site-health checker tests with a faked network (no real connections)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import requests

from ration_check.site_health import check_site_health

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _form_html():
    with open(os.path.join(ROOT, "tests/fixtures/form_page.html"), encoding="utf-8") as fh:
        return fh.read()


class FakeResp:
    def __init__(self, status_code=200, text="", content=b"", url="", headers=None):
        self.status_code = status_code
        self.text = text
        self.content = content or text.encode()
        self.url = url
        self.headers = headers or {"Content-Type": "image/png"}

    def close(self):
        pass


def _ok_connect(host, port, timeout):
    return None


def test_health_healthy_path():
    def fake_get(url, timeout=None, headers=None):
        if "captcha_image" in url:
            return FakeResp(200, content=b"\x89PNGdata", url=url)
        return FakeResp(200, text=_form_html(), url=url)

    result = check_site_health(_get=fake_get, _resolve=lambda h: "203.0.113.1",
                               _connect=_ok_connect)
    assert result["verdict"] == "HEALTHY"
    assert result["form_found"] and result["captcha_ok"]
    assert "OK" in result["report"]


def test_health_all_404_is_path_not_found():
    def fake_get(url, timeout=None, headers=None):
        return FakeResp(404, text="not found", url=url)

    result = check_site_health(_get=fake_get, _resolve=lambda h: "203.0.113.1",
                               _connect=_ok_connect)
    assert result["verdict"] == "PATH_NOT_FOUND"
    assert not result["form_found"]


def test_health_timeout_is_slow_or_unreachable():
    def fake_get(url, timeout=None, headers=None):
        raise requests.exceptions.ConnectTimeout("timed out")

    result = check_site_health(_get=fake_get, _resolve=lambda h: "203.0.113.1",
                               _connect=_ok_connect)
    assert result["verdict"] == "SLOW_OR_UNREACHABLE"


def test_health_ssl_failure_is_tls_blocked():
    def fake_get(url, timeout=None, headers=None):
        raise requests.exceptions.SSLError("TLS/SSL connection has been closed (EOF)")

    result = check_site_health(_get=fake_get, _resolve=lambda h: "203.0.113.1",
                               _connect=_ok_connect)
    assert result["verdict"] == "TLS_BLOCKED"


def test_health_dns_retry_recovers():
    calls = {"n": 0}

    def flaky(host):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("temporary resolver failure")
        return "203.0.113.1"

    def fake_get(url, timeout=None, headers=None):
        if "captcha_image" in url:
            return FakeResp(200, content=b"\x89PNGdata", url=url)
        return FakeResp(200, text=_form_html(), url=url)

    result = check_site_health(_get=fake_get, _resolve=flaky, _connect=_ok_connect)
    assert result["verdict"] == "HEALTHY"
    assert calls["n"] == 2


def test_health_dns_failure():
    def boom(host):
        raise OSError("name resolution failed")

    result = check_site_health(_get=lambda *a, **k: None, _resolve=boom,
                               _connect=_ok_connect)
    assert result["verdict"] == "DNS_FAILED"
    assert any(s["status"] == "skip" for s in result["steps"])


def test_site_health_endpoint(monkeypatch):
    import app as app_module

    monkeypatch.setattr(app_module, "check_site_health",
                        lambda: {"verdict": "HEALTHY", "verdict_label": "Healthy",
                                 "guidance": "ok", "steps": [], "report": "r",
                                 "form_url": None, "form_found": True, "captcha_ok": True})
    body = app_module.app.test_client().get("/api/site-health").get_json()
    assert body["verdict"] == "HEALTHY"
