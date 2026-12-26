"""Step-by-step NIC portal health check behind the UI button.

The light banner probe is a single GET; this checker walks the whole
path a real check needs, step by step, with timings:

    DNS -> TCP 443 -> HTTPS GET (bare / trailing-slash / http variants)
        -> form discovery -> captcha image fetch

and returns a single verdict (HEALTHY / PATH_NOT_FOUND /
SLOW_OR_UNREACHABLE / UNREACHABLE / DNS_FAILED / PORTAL_ERROR /
DEGRADED) plus plain-language guidance. Callables are injectable so
unit tests can fake the network.
"""

from __future__ import annotations

import socket
import time
from urllib.parse import urlparse

import requests

from .browser_client import INSTALL_HINT as BROWSER_INSTALL_HINT
from .browser_client import BrowserEposClient, browser_available, doh_ips
from .client import BROWSER_HEADERS, DEFAULT_URL, candidate_urls, discover_form, make_session

_candidates = candidate_urls


def _step(name, status, detail, started):
    return {
        "name": name,
        "status": status,  # ok | fail | warn | skip
        "detail": detail,
        "ms": round((time.perf_counter() - started) * 1000),
    }


def check_site_health(base_url: str | None = None, timeout: float = 10.0,
                      _get=None, _resolve=None, _connect=None,
                      _browser_factory=None) -> dict:
    # Browser-like session (homepage cookies + Chrome headers/TLS):
    # plain scripted requests 404 where a real browser succeeds.
    _session = make_session() if _get is None else None
    if _session is not None:
        _session.headers.update(BROWSER_HEADERS)
    http_transport = ("injected-fake" if _session is None
                      else f"{type(_session).__module__}.{type(_session).__name__}")
    _bootstrapped = {"done": False}

    def _default_get(url, timeout=None, headers=None, **kw):
        merged = {}
        if headers:
            merged.update(headers)
        if not _bootstrapped["done"]:
            _bootstrapped["done"] = True
            try:
                home = f"{urlparse(url).scheme}://{urlparse(url).netloc}/"
                if url != home:
                    _session.get(home, timeout=min(timeout or 10, 10))
            except Exception:
                pass
        return _session.get(url, timeout=timeout, headers=merged, **kw)

    get = _get or _default_get
    resolve = _resolve or (lambda host: socket.gethostbyname(host))

    def connect(host, port, timeout_s):
        sock = socket.create_connection((host, port), timeout=timeout_s)
        sock.close()

    connect = _connect or connect

    base_url = base_url or DEFAULT_URL
    parsed = urlparse(base_url)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    steps: list[dict] = []
    flags = {"dns_fail": False, "tcp_fail": False, "saw_404": False,
             "saw_5xx": False, "saw_timeout": False, "saw_http": False, "saw_ssl": False}
    form_url = None
    form_info = None

    # 1) DNS -------------------------------------------------------------
    started = time.perf_counter()
    ip = None
    dns_exc = None
    for _dns_try in range(2):  # NIC resolver is occasionally flaky; retry once
        try:
            ip = resolve(host)
            dns_exc = None
            break
        except Exception as exc:  # noqa: BLE001
            dns_exc = exc
            if _dns_try == 0:
                time.sleep(1)
    if ip is not None:
        detail = f"{host} -> {ip}"
        if _get is None:
            try:
                d_ips = doh_ips(host)
            except Exception:  # noqa: BLE001 - best effort
                d_ips = []
            if d_ips:
                detail += f"; DNS-over-HTTPS -> {', '.join(d_ips)}"
                if ip not in d_ips:
                    detail += " (DIFFERENT from system DNS - browser may land elsewhere)"
        steps.append(_step("DNS lookup", "ok", detail, started))
    else:
        flags["dns_fail"] = True
        steps.append(_step("DNS lookup", "fail",
                           f"Could not resolve {host} ({dns_exc.__class__.__name__}). "
                           "Check internet/DNS on this machine.", started))

    # 2) TCP -------------------------------------------------------------
    started = time.perf_counter()
    if flags["dns_fail"]:
        steps.append(_step(f"TCP connect {host}:{port}", "skip", "Skipped — DNS failed.", started))
    else:
        try:
            connect(host, port, timeout)
            steps.append(_step(f"TCP connect {host}:{port}", "ok", "Port reachable.", started))
        except Exception as exc:  # noqa: BLE001
            flags["tcp_fail"] = True
            if "Timeout" in exc.__class__.__name__ or "timed out" in str(exc).lower():
                flags["saw_timeout"] = True
            steps.append(_step(f"TCP connect {host}:{port}", "fail",
                               f"({exc.__class__.__name__}) Connection did not open within "
                               f"{timeout:.0f}s — network/NIC unreachable right now.", started))

    # 3) HTTPS GET variants ----------------------------------------------
    started = time.perf_counter()
    responses = []
    if flags["dns_fail"] or flags["tcp_fail"]:
        steps.append(_step("HTTPS GET portal page", "skip",
                           "Skipped — earlier step failed.", started))
    else:
        for candidate in _candidates(base_url):
            t0 = time.perf_counter()
            try:
                resp = get(candidate, timeout=timeout)
                flags["saw_http"] = True
                responses.append((candidate, resp.status_code))
                if resp.status_code == 404:
                    flags["saw_404"] = True
                if resp.status_code >= 500:
                    flags["saw_5xx"] = True
                if resp.status_code < 400:
                    form_url = getattr(resp, "url", None) or candidate
                    body = resp.text  # force-read body of the working variant
                    try:
                        form_info = discover_form(body, form_url)
                    except Exception as exc:  # noqa: BLE001
                        steps.append(_step("HTTPS GET portal page", "warn",
                                           f"{candidate} -> HTTP {resp.status_code} in "
                                           f"{round((time.perf_counter()-t0)*1000)}ms, but no form "
                                           f"found ({exc.__class__.__name__}).", started))
                    else:
                        steps.append(_step("HTTPS GET portal page", "ok",
                                           f"{candidate} -> HTTP {resp.status_code} "
                                           f"({round((time.perf_counter()-t0)*1000)}ms). "
                                           f"Working URL: {form_url}", started))
                    break
                try:
                    resp.close()
                except Exception:
                    pass
            except Exception as exc:  # noqa: BLE001
                if "Timeout" in exc.__class__.__name__ or "timed out" in str(exc).lower():
                    flags["saw_timeout"] = True
                if "SSL" in exc.__class__.__name__ or "SSL" in str(exc):
                    flags["saw_ssl"] = True
                responses.append((candidate, exc.__class__.__name__))
        if form_info is None and not any(s["name"] == "HTTPS GET portal page" for s in steps):
            detail = "; ".join(f"{u} -> {code}" for u, code in responses) or "no response"
            status = "fail" if flags["saw_timeout"] or flags["saw_404"] or flags["saw_5xx"] else "warn"
            steps.append(_step("HTTPS GET portal page", status, detail + ".", started))

    # 3b) Real browser (Chromium) fallback -------------------------------
    # Confirmed on a user's PC: HTTP (even curl-cffi Chrome impersonation)
    # 404s while a real browser works. Prove/disprove that here by opening
    # the form in actual Chromium and capturing the captcha screenshot.
    # Skipped when tests inject _get without a factory (no real launches).
    browser_used = False
    browser_captcha_size = 0
    captcha_ok = False
    if form_info is None and not flags["dns_fail"] and not flags["tcp_fail"]:
        if _browser_factory is not None or _get is None:
            started_b = time.perf_counter()
            b_exe = None
            bclient = None
            try:
                if _browser_factory is not None:
                    bclient = _browser_factory(base_url, max(30.0, timeout))
                elif browser_available():
                    bclient = BrowserEposClient(base_url=base_url,
                                                timeout=max(30.0, timeout))
                else:
                    bclient = None
                    steps.append(_step(
                        "Real browser (Chromium)", "warn",
                        f"Not installed on this machine yet — {BROWSER_INSTALL_HINT}",
                        started_b))
                if bclient is not None:
                    try:
                        bform = bclient.open_form()
                        burl = getattr(bclient, "form_url", None) or base_url
                        challenge = bclient.fetch_captcha()
                        bsize = len(getattr(challenge, "image_bytes", b"") or b"")
                        form_info = bform
                        form_url = burl
                        browser_used = True
                        browser_captcha_size = bsize
                        captcha_ok = bsize > 0
                        steps.append(_step(
                            "Real browser (Chromium)", "ok",
                            f"Opened the form in Chromium at {burl}; captcha "
                            f"image captured ({bsize} bytes) where HTTP failed. "
                            f"Browser binary: {getattr(bclient, 'executable', None) or 'Playwright bundled Chromium'}.",
                            started_b))
                    finally:
                        try:
                            bclient.close()
                        except Exception:
                            pass
            except Exception as exc:  # noqa: BLE001
                b_exe = getattr(bclient, "executable", None) if bclient is not None else None
                detail = " ".join(f"{exc.__class__.__name__}: {exc}".split())
                steps.append(_step(
                    "Real browser (Chromium)", "fail",
                    f"Chromium could not open the form ({detail[:4000]}). "
                    f"Browser binary: {b_exe or 'Playwright bundled Chromium'}.", started_b))

    # 4) Form fields + 5) Captcha image ----------------------------------
    if form_info is not None:
        started = time.perf_counter()
        has_rc = bool(form_info.rc_field)
        has_captcha_field = bool(form_info.captcha_field)
        ok = has_rc and has_captcha_field
        steps.append(_step("Search form fields", "ok" if ok else "fail",
                           f"RC field: {form_info.rc_field or 'NOT FOUND'}; "
                           f"captcha field: {form_info.captcha_field or 'NOT FOUND'}; "
                           f"submit: {form_info.submit_field or '-'}; "
                           f"hidden fields: {len(form_info.fields)}.", started))
        started = time.perf_counter()
        if browser_used:
            steps.append(_step("Captcha image", "ok" if captcha_ok else "fail",
                               f"Captured as a screenshot inside Chromium "
                               f"({browser_captcha_size} bytes).", started))
        elif form_info.captcha_img_url:
            try:
                resp = get(form_info.captcha_img_url, timeout=timeout,
                           headers={"Referer": form_url})
                size = len(getattr(resp, "content", b"") or b"")
                ctype = (getattr(resp, "headers", {}) or {}).get("Content-Type", "?")
                captcha_ok = resp.status_code < 400 and size > 0
                steps.append(_step("Captcha image", "ok" if captcha_ok else "fail",
                                   f"{form_info.captcha_img_url} -> HTTP {resp.status_code}, "
                                   f"{ctype}, {size} bytes.", started))
                try:
                    resp.close()
                except Exception:
                    pass
            except Exception as exc:  # noqa: BLE001
                steps.append(_step("Captcha image", "fail",
                                   f"({exc.__class__.__name__}) {exc}", started))
        else:
            steps.append(_step("Captcha image", "fail",
                               "No captcha image URL found in the form.", started))

    # Verdict --------------------------------------------------------------
    if form_info is not None and captcha_ok:
        if browser_used:
            verdict, label = "HEALTHY", "Healthy via real browser — ready to check cards"
            guidance = ("Scripted HTTP requests are blocked by NIC (404), but a real "
                        "Chromium browser opened the form and captcha fine. The checker "
                        "will automatically use Chromium for every card (slower; runs in a "
                        "background Chromium, no window opens). Start with the 1 test "
                        "number, then run the whole-file check.")
        else:
            slow = any(s["ms"] > 5000 for s in steps)
            verdict, label = "HEALTHY", "Healthy — ready to check cards"
            guidance = ("Portal, form and captcha all reachable from this machine"
                        + (" (slow answers — a full-file run may take a while)." if slow else ".")
                        + " You can run the whole-file check now.")
    elif form_info is not None:
        verdict, label = "DEGRADED", "Degraded — form found, captcha problem"
        guidance = ("The search form loads but the captcha image could not be fetched. "
                    "Retry check in a few minutes; in Manual mode a captcha fetch failure "
                    "will show as an error per card.")
    elif flags["dns_fail"]:
        verdict, label = "DNS_FAILED", "DNS failed — internet name lookup problem"
        guidance = ("This machine cannot resolve epos.jk.gov.in. Check internet connection "
                    "and DNS; try another network.")
    elif flags["tcp_fail"] and not flags["saw_http"]:
        verdict, label = "UNREACHABLE", "Unreachable — network/portal not answering"
        guidance = ("TCP connection to the portal did not open. The portal may be busy/down "
                    "or your network blocks it. Test https://epos.jk.gov.in/SRC_Trans_Int "
                    "in the browser; retry in a few minutes or on another network.")
    elif flags["saw_404"] and flags["saw_http"]:
        verdict, label = "PATH_NOT_FOUND", "Path not found — portal answered 404"
        guidance = ("NIC answered 404 to HTTP requests on every URL variant (scripted "
                    "clients are treated differently from browsers on this portal). "
                    "See the 'Real browser (Chromium)' step in the report above: if it "
                    "also failed, make sure Chromium is installed (./run.sh installs it "
                    "on first run) and send the Copy-report text below.")
    elif flags["saw_ssl"] and not flags["saw_http"]:
        verdict, label = "TLS_BLOCKED", "TLS blocked — connection cut during handshake"
        guidance = ("TCP connects, but the TLS handshake is cut (SSL error on every variant). "
                    "A firewall/proxy between this machine and NIC is blocking or intercepting "
                    "the connection — hosted previews do this; on a PC, try another network "
                    "and switch off VPN / antivirus HTTPS scanning, then press Check again.")
    elif flags["saw_timeout"]:
        verdict, label = "SLOW_OR_UNREACHABLE", "No answer in time — portal slow/busy"
        guidance = ("The portal did not respond within the health timeout. It is often busy "
                    "in daytime. Wait a few minutes and press Check again, or try another "
                    "network. The checker itself waits 30s per request, so Start may still work.")
    elif flags["saw_5xx"]:
        verdict, label = "PORTAL_ERROR", "Portal server error (5xx)"
        guidance = "NIC returned a server error — portal likely busy/down. Retry in a few minutes."
    else:
        verdict, label = "DEGRADED", "Degraded — unexpected response"
        guidance = "Responses were unexpected. Copy the report below and send it for diagnosis."

    # Fix precedence: 404-on-all-variants should win over generic timeout
    # only when we actually received HTTP responses.
    if (verdict in ("SLOW_OR_UNREACHABLE", "UNREACHABLE") and flags["saw_404"]
            and flags["saw_http"]):
        verdict, label = "PATH_NOT_FOUND", "Path not found — portal answered 404"
        guidance = ("NIC answered 404 to HTTP requests on every URL variant (scripted "
                    "clients are treated differently from browsers on this portal). "
                    "See the 'Real browser (Chromium)' step in the report above: if it "
                    "also failed, make sure Chromium is installed (./run.sh installs it "
                    "on first run) and send the Copy-report text below.")

    report_lines = [f"NIC Site Health — {label}", f"URL checked: {form_url or base_url}",
                    f"HTTP transport: {http_transport}"]
    if browser_used:
        report_lines.append("Browser transport: Chromium (Playwright, real window)")
    for s in steps:
        icon = {"ok": "OK", "fail": "FAIL", "warn": "WARN", "skip": "SKIP"}[s["status"]]
        report_lines.append(f"[{icon}] {s['name']} ({s['ms']}ms) — {s['detail']}")
    report_lines.append(f"Verdict: {verdict}. {guidance}")

    return {
        "verdict": verdict,
        "verdict_label": label,
        "guidance": guidance,
        "form_url": form_url,
        "form_found": form_info is not None,
        "captcha_ok": captcha_ok,
        "browser_used": browser_used,
        "http_transport": http_transport,
        "steps": steps,
        "report": "\n".join(report_lines),
    }
