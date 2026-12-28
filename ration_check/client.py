"""HTTP client for https://epos.jk.gov.in/SRC_Trans_Int

The portal page contains a small form: ration-card number + a captcha
image + Submit. Field names are discovered from the served HTML (the
client does not hard-code NIC field names), hidden fields such as
session tokens are carried through, and the same session is kept so
the captcha stays bound to the session that fetched its image.

Browser-likeness matters: the bare URL works in a real browser but
returned HTTP 404 to plain ``requests`` from a user's PC (confirmed
via site-health: DNS/TCP fine, scripted GET 404). The client therefore
(1) visits the homepage first so the server sets session cookies,
(2) sends a full Chrome header set, and (3) uses curl-cffi with
Chrome impersonation when available (TLS/HTTP2 fingerprint), falling
back to plain ``requests`` otherwise.

Confirmed on a user's PC (Dec 2026): even (1)+(2)+(3) still got HTTP
404 on every URL variant while a real browser on the same PC worked.
So when every HTTP variant 404s, ``auto`` transport falls back to a
real Chromium window via Playwright (``ration_check.browser_client``)
and drives the same form there. ``EPOS_TRANSPORT=http|browser|auto``
(or the ``transport=`` constructor argument) selects the behaviour.

Captcha handling strategies:
  * ``text``   - submit a fixed/auto text (some deployments do not
                 strictly validate). Default try: ``1234``.
  * ``ocr``    - solve the image with Tesseract when available.
  * ``manual`` - the caller shows the image to a human and types it
                 back (this always works; see README).
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from .parser import parse_result_html

DEFAULT_URL = "https://epos.jk.gov.in/SRC_Trans_Int"


def candidate_urls(base_url: str) -> list[str]:
    """Form URL variants to try, in order.

    The bare path is the actual page (confirmed in a browser on the
    user's PC: Beneficiary Details form + results). The bare/.jsp
    paths 404 only to non-browser scripted requests, and legacy
    report pages also exist under the ``/smartepos/`` context
    (e.g. ``/smartepos/Stock_Register_Int``). Trying all variants lets
    the checker find the page wherever NIC currently serves it.
    """
    from urllib.parse import urlparse

    urls = [base_url]
    parsed = urlparse(base_url)
    origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else ""
    if "SRC_Trans_Int" in base_url and origin:
        urls += [
            f"{origin}/smartepos/SRC_Trans_Int.jsp",
            f"{origin}/smartepos/SRC_Trans_Int",
        ]
    if base_url.endswith(".jsp"):
        urls.append(base_url[: -len(".jsp")])
    elif not base_url.endswith("/"):
        urls.append(base_url + ".jsp")
    if not base_url.endswith("/"):
        urls.append(base_url.rstrip("/") + "/")
    if base_url.startswith("https://"):
        urls.append("http://" + base_url[len("https://"):])
    elif base_url.startswith("http://"):
        urls.append("https://" + base_url[len("http://"):])
    return list(dict.fromkeys(urls))
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

# Full browser header set — plain requests sends only UA + Accept: */*,
# which the NIC front server appears to treat as a non-browser (404).
BROWSER_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
              "image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-IN,en;q=0.9,hi;q=0.8",
    "sec-ch-ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Linux"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}


def make_session():
    """Browser-like session: curl-cffi Chrome impersonation if
    installed (matches Chrome TLS + HTTP/2 fingerprint), else requests."""
    try:
        from curl_cffi import requests as _curl_requests

        return _curl_requests.Session(impersonate="chrome")
    except Exception:
        return requests.Session()


class EposError(Exception):
    """Network/portal unreachable errors with a user-friendly message."""


@dataclass
class CaptchaChallenge:
    image_bytes: bytes
    content_type: str = "image/png"


@dataclass
class FormInfo:
    action_url: str = ""
    method: str = "POST"
    fields: dict = field(default_factory=dict)  # hidden/default inputs
    rc_field: str = ""
    captcha_field: str = ""
    captcha_img_url: str = ""
    submit_field: str = ""
    submit_value: str = ""
    extra_fields: dict = field(default_factory=dict)  # month/year selects etc.


def _field_name(el) -> str:
    return (el.get("name") or el.get("id") or "").strip()


def discover_form(html: str, page_url: str) -> FormInfo:
    """Find the RC+captcha form in a page and guess each field's role."""
    soup = BeautifulSoup(html, "lxml") if _has_lxml() else BeautifulSoup(html, "html.parser")
    forms = soup.find_all("form")
    chosen = None
    for form in forms:
        names = " ".join(_field_name(i).lower() for i in form.find_all("input"))
        if "captcha" in names or form.find("img", src=re.compile("captcha", re.I)):
            chosen = form
            break
    if chosen is None and forms:
        chosen = forms[0]
    if chosen is None:
        raise EposError("Could not find the search form on the portal page.")

    info = FormInfo()
    info.action_url = urljoin(page_url, chosen.get("action") or page_url)
    info.method = (chosen.get("method") or "POST").upper()

    text_like = []
    for el in chosen.find_all("input"):
        name = _field_name(el)
        if not name:
            continue
        itype = (el.get("type") or "text").lower()
        lname = name.lower()
        if itype in ("submit", "button", "image"):
            if not info.submit_field:
                info.submit_field, info.submit_value = name, el.get("value") or ""
            continue
        if itype in ("hidden", "checkbox", "radio"):
            if itype == "hidden":
                info.fields[name] = el.get("value") or ""
            continue
        # visible text-like inputs, in page order
        text_like.append(name)
        if "captcha" in lname and not info.captcha_field:
            info.captcha_field = name
        elif any(k in lname for k in ("ration", "rc_no", "rcno", "rcnumber", "rc_number", "cardno", "card_no", "src")) and not info.rc_field:
            info.rc_field = name
        info.fields.setdefault(name, el.get("value") or "")

    if not info.rc_field and text_like:
        info.rc_field = next((n for n in text_like if n != info.captcha_field), text_like[0])
    if not info.captcha_field:
        rest = [n for n in text_like if n != info.rc_field]
        info.captcha_field = rest[0] if rest else ""

    for sel in chosen.find_all("select"):
        name = _field_name(sel)
        if not name:
            continue
        opt = sel.find("option", selected=True) or sel.find("option")
        if opt is not None:
            info.extra_fields[name] = opt.get("value") or opt.get_text(strip=True)

    # Captcha image: prefer src/id/alt mentioning captcha, else the img
    # nearest the captcha input, else any img inside the form.
    img = chosen.find("img", src=re.compile("captcha", re.I)) or chosen.find(
        "img", id=re.compile("captcha", re.I)
    )
    if img is None:
        for candidate in chosen.find_all("img"):
            blob = " ".join(str(candidate.get(a) or "") for a in ("src", "id", "alt", "class")).lower()
            if "captcha" in blob:
                img = candidate
                break
    if img is not None and img.get("src"):
        info.captcha_img_url = urljoin(page_url, img["src"])
    return info


def _has_lxml() -> bool:
    try:
        import lxml  # noqa: F401
        return True
    except Exception:
        return False


class EposClient:
    """One session against SRC_Trans_Int (one captcha flow at a time)."""

    def __init__(self, base_url: str | None = None, timeout: float = 30.0,
                 transport: str | None = None):
        self.base_url = base_url or os.environ.get("EPOS_URL", DEFAULT_URL)
        self.timeout = timeout
        # auto (default): HTTP first, real-browser fallback on HTTP 404.
        # http: scripted requests only. browser: Chromium from the start.
        mode = (transport or os.environ.get("EPOS_TRANSPORT", "auto") or "auto")
        self.transport_mode = mode.strip().lower()
        if self.transport_mode not in ("auto", "http", "browser"):
            self.transport_mode = "auto"
        self.transport = "http"  # becomes "browser" if Chromium takes over
        self.session = make_session()
        self.session.headers.update(BROWSER_HEADERS)
        self.form: FormInfo | None = None
        self.form_url: str | None = None  # URL variant that actually worked
        self._verify_fallback_warned = False
        self._bootstrapped = False
        self._browser = None  # BrowserEposClient once fallback/forced mode engages

    # -- real-browser fallback -------------------------------------------
    def _make_browser_client(self):
        from .browser_client import BrowserEposClient

        return BrowserEposClient(base_url=self.base_url, timeout=self.timeout)

    def _open_via_browser(self) -> FormInfo:
        if self._browser is None:
            self._browser = self._make_browser_client()
        form = self._browser.open_form()
        self.transport = "browser"
        self.form = form
        self.form_url = self._browser.form_url or self.form_url
        return form

    def close(self) -> None:
        """Release the Chromium window if the browser transport engaged."""
        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:
                pass
            self._browser = None

    # -- low level request with govt-SSL fallback -----------------------
    def _unreachable(self, exc: Exception) -> EposError:
        detail = str(exc)
        tls_closed = any(
            marker in detail
            for marker in (
                "SSLZeroReturnError",
                "connection has been closed (EOF)",
                "EOF occurred in violation",
                "TLS/SSL connection has been closed",
                "SSL_ERROR_SYSCALL",
                "curl: (35)",
            )
        )
        if tls_closed:
            # Signature of a hosting/sandbox firewall dropping the NIC
            # connection (this hosted preview does exactly this) — the
            # user's own internet is normally fine.
            return EposError(
                "This app's server could not connect to epos.jk.gov.in — the "
                "connection was closed during the TLS handshake. That means "
                "the network this app is running on blocks NIC/government "
                "sites (the hosted preview does this; your own internet is "
                "likely fine). FIX: download the app (Download button on "
                "this page) and run it on your PC with run.bat, where the "
                "site opens in your browser. If you ARE on your PC, try "
                "another network, or switch off VPN / antivirus HTTPS "
                "scanning, then try again."
            )
        if "Timeout" in exc.__class__.__name__ or "timed out" in detail.lower():
            return EposError(
                "The NIC portal (epos.jk.gov.in) did not respond in time — it is "
                "often slow or busy, especially in daytime. Wait a few minutes and "
                "try again. Quick test: open https://epos.jk.gov.in/SRC_Trans_Int "
                "in your browser; if it also loads very slowly or times out, the "
                "portal/network is the bottleneck, not this software. "
                f"({exc.__class__.__name__})"
            )
        return EposError(
            "Could not reach epos.jk.gov.in from the machine running this "
            "app. Check that the site opens in a browser on that machine, "
            "then try again. "
            f"({exc.__class__.__name__})"
        )

    @staticmethod
    def _is_ssl_error(exc: Exception) -> bool:
        return "SSL" in exc.__class__.__name__ or "SSL" in str(exc) or "TLS" in str(exc)

    def _request(self, method: str, url: str, **kwargs):
        # Transport may be curl_cffi or requests; their exception types
        # differ, so classify by name/text instead of one library's types.
        kwargs.setdefault("timeout", self.timeout)
        try:
            return self.session.request(method, url, verify=True, **kwargs)
        except Exception as exc:  # noqa: BLE001 - transport errors become EposError below
            if not self._is_ssl_error(exc):
                raise self._unreachable(exc) from exc
            # Some NIC certificates fail on user machines; retry once
            # without verification rather than failing the whole check.
            try:
                resp = self.session.request(method, url, verify=False, **kwargs)
                self._verify_fallback_warned = True
                return resp
            except Exception as exc2:  # noqa: BLE001
                raise self._unreachable(exc2) from exc2

    @staticmethod
    def _ensure_ok(resp) -> None:
        if resp.status_code == 404:
            snippet = " ".join((resp.text or "").split())[:200]
            raise EposError(
                f"The portal returned HTTP 404 to this software for {resp.url}, even "
                "though the same URL opens fine in a real browser. That means NIC is "
                "treating our scripted request differently from a browser. The software "
                "already tries a real Chromium window automatically in this case "
                "(Playwright, installed by ./run.sh) — if you still see this, run "
                "Check NIC Site Health and send its Copy-report text. "
                f"(Server said: {snippet})"
            )
        if resp.status_code >= 400:
            raise EposError(
                f"The portal returned HTTP {resp.status_code} for {resp.url}. "
                "The site may be down or busy - please try again in a few minutes."
            )

    def _candidate_urls(self) -> list[str]:
        return candidate_urls(self.base_url)

    # -- flow ------------------------------------------------------------
    def _bootstrap_homepage(self) -> None:
        """Visit the portal homepage first, like a browser user would,
        so the server sets session cookies before the form page. The
        bare form URL 404s to scripted clients that skip this step
        (confirmed on a user's PC: works in browser, 404 via requests).
        Failures are swallowed — the form attempt itself reports errors.
        """
        if self._bootstrapped:
            return
        self._bootstrapped = True
        from urllib.parse import urlparse

        parsed = urlparse(self.base_url)
        if not parsed.netloc:
            return
        home = f"{parsed.scheme}://{parsed.netloc}/"
        try:
            self._request("GET", home, timeout=min(self.timeout, 15.0))
        except Exception:
            pass

    def open_form(self) -> FormInfo:
        if self._browser is not None:
            return self._open_via_browser()
        if self.transport_mode == "browser":
            return self._open_via_browser()
        self._bootstrap_homepage()
        last_resp = None
        from urllib.parse import urlparse

        parsed = urlparse(self.base_url)
        home = f"{parsed.scheme}://{parsed.netloc}/" if parsed.netloc else None
        for candidate in self._candidate_urls():
            if (self.transport_mode == "auto" and last_resp is not None
                    and candidate.startswith("http://")):
                break  # https already 404'd; go straight to browser fallback
            try:
                # Once an https variant answered (404), don't spend the
                # full 30s timeout on the trailing http variant before
                # falling back to the real browser.
                req_timeout = 10.0 if (last_resp is not None
                                       and candidate.startswith("http://")) \
                    else self.timeout
                resp = self._request(
                    "GET", candidate, headers={"Referer": home} if home else {},
                    timeout=req_timeout,
                )
            except EposError:
                # Later variants (e.g. plain http) can time out after
                # earlier https variants already answered 404 — that must
                # not abort the real-browser fallback below. But if no
                # variant has answered at all, fail fast as unreachable.
                if last_resp is not None:
                    continue
                raise
            if resp.status_code < 400:
                self.form_url = resp.url or candidate
                self.form = discover_form(resp.text, self.form_url)
                return self.form
            last_resp = resp
        # Every HTTP variant 404'd (confirmed PC behaviour: same URL
        # works in a real browser). Fall back to driving real Chromium.
        if (self.transport_mode == "auto" and last_resp is not None
                and last_resp.status_code == 404):
            try:
                return self._open_via_browser()
            except EposError as browser_exc:
                raise EposError(
                    f"HTTP requests to the portal form returned 404, and the "
                    f"automatic real-browser (Chromium) fallback also failed: "
                    f"{browser_exc} Run Check NIC Site Health and send its "
                    f"Copy-report text."
                ) from browser_exc
        self._ensure_ok(last_resp)  # raises with guidance (404-aware)
        raise EposError("Could not open the portal form.")  # unreachable

    def fetch_captcha(self) -> CaptchaChallenge:
        if self._browser is not None:
            return self._browser.fetch_captcha()
        if self.form is None:
            self.open_form()
        url = self.form.captcha_img_url
        if not url:
            raise EposError(
                "No captcha image found on the portal form. The portal layout "
                "may have changed - please open SRC_Trans_Int in your browser."
            )
        resp = self._request("GET", url, headers={"Referer": self.form_url or self.base_url})
        self._ensure_ok(resp)
        return CaptchaChallenge(
            image_bytes=resp.content,
            content_type=resp.headers.get("Content-Type", "image/png").split(";")[0],
        )

    def submit(self, rc_number: str, captcha_text: str,
               blind: bool = False, mode: str | None = None) -> tuple[str, object]:
        """Submit one RC number. Returns (status, ParsedResult).

        status is 'ok', 'captcha_failed' or 'not_found'. On
        'captcha_failed' call fetch_captcha() again for a fresh image.

        mode: "normal" (plain submit), "blind" (fresh session that
        never fetched the captcha image; HTTP-only effect),
        "noajax"/"nojs" (browser-transport JS bypasses; plain submit
        over HTTP). blind=True is kept as an alias for mode="blind".
        """
        mode = mode or ("blind" if blind else "normal")
        if self._browser is not None:
            return self._browser.submit(rc_number, captcha_text, mode=mode)
        if self.form is None:
            self.open_form()
        if self._browser is not None:  # engaged by the browser fallback
            return self._browser.submit(rc_number, captcha_text, mode=mode)
        if mode == "blind":
            self.session = make_session()
            self.session.headers.update(BROWSER_HEADERS)
        data = dict(self.form.fields)
        data.update(self.form.extra_fields)
        if self.form.rc_field:
            data[self.form.rc_field] = rc_number
        if self.form.captcha_field:
            data[self.form.captcha_field] = captcha_text
        if self.form.submit_field:
            data[self.form.submit_field] = self.form.submit_value
        if self.form.method == "GET":
            resp = self._request("GET", self.form.action_url, params=data)
        else:
            resp = self._request(
                "POST", self.form.action_url, data=data,
                headers={"Referer": self.form_url or self.base_url},
            )
        self._ensure_ok(resp)
        parsed = parse_result_html(resp.text, rc_number_hint=rc_number)
        if parsed.captcha_error:
            # Portal bounced us back to a fresh form; rediscover it so the
            # next captcha image/fields are current.
            try:
                self.form = discover_form(resp.text, self.form_url or self.base_url)
            except EposError:
                pass
            return "captcha_failed", parsed
        if not parsed.found:
            return "not_found", parsed
        return "ok", parsed


def human_delay(seconds: float = 1.0):
    """Small pause between portal hits (be polite to the NIC server)."""
    if seconds > 0:
        time.sleep(seconds)
