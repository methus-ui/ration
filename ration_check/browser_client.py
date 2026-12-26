"""Real-browser (Chromium) transport for the ePOS portal.

Why this exists: on a user's PC the bare URL
``https://epos.jk.gov.in/SRC_Trans_Int`` opens fine in a real browser,
but every scripted HTTP variant returned HTTP 404 -- even with
homepage session cookies, a full Chrome header set and curl-cffi
TLS/HTTP2 impersonation (site-health confirmed all of these on a real
PC). NIC's front server is evidently distinguishing real browsers by
more than transport fingerprint. The reliable fix is to *be* a real
browser: drive an actual Chromium window with Playwright, exactly
like the screenshot that works, then parse the resulting page with
the same parser the HTTP client uses.

Interface-compatible with ``EposClient`` (``open_form`` /
``fetch_captcha`` / ``submit`` / ``close``), so the web UI, CLI and
batch jobs can use either transport transparently.

Threading: Playwright's async API objects are bound to the event loop
that created them, while Flask may call us from several request
threads. All browser work therefore runs on one dedicated background
thread with its own event loop; public methods are safe to call from
any thread and block until the browser finishes.

Automation masking: launches with ``--disable-blink-features=
AutomationControlled`` and removes ``navigator.webdriver`` so the page
sees an ordinary Chromium. Runs headless by default (invisible);
``EPOS_BROWSER_HEADLESS=0`` shows a window for debugging.
"""

from __future__ import annotations

import asyncio
import calendar
import datetime
import glob
import html
import json
import os
import re
import socket
import threading
import uuid

from .client import (
    USER_AGENT,
    CaptchaChallenge,
    EposError,
    FormInfo,
    candidate_urls,
    discover_form,
)
from .logic import AuthRecord, Member, ParsedResult, Transaction, normalize_commodity
from .parser import parse_result_html

INSTALL_HINT = (
    "Real-browser mode needs Playwright's Chromium. Run ./run.sh on Linux "
    "(it installs Python packages AND downloads Chromium, one-time) or: "
    "pip install -r requirements.txt && python -m playwright install chromium"
)

_LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    # NIC certs/front-end can trip newer Chromium TLS/cert handling;
    # the user's own browser evidently sails through, so match that.
    "--ignore-certificate-errors",
    "--disable-features=PostQuantumKyber",
]

# Where a system Chrome/Chromium may already live (user's working
# browser binary can be driven directly, no download needed).
_SYSTEM_BROWSERS = [
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/microsoft-edge",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]

_USER_AGENT = USER_AGENT


def _playwright_browsers_dir() -> str:
    env = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if env:
        return os.path.expanduser(env)
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local")
        return os.path.join(base, "ms-playwright")
    if _is_darwin():
        return os.path.expanduser("~/Library/Caches/ms-playwright")
    return os.path.expanduser("~/.cache/ms-playwright")


def _is_darwin() -> bool:
    return os.uname().sysname == "Darwin" if hasattr(os, "uname") else False


def find_chromium_executable() -> str | None:
    """Existing Chrome/Chromium binary: env override, then a system
    browser, then Playwright's downloaded builds. None if absent."""
    override = os.environ.get("EPOS_BROWSER_EXECUTABLE", "").strip()
    if override and os.path.exists(override):
        return override
    for path in _SYSTEM_BROWSERS:
        if os.path.exists(path):
            return path
    root = _playwright_browsers_dir()
    patterns = [
        "chromium-*/chrome-linux/chrome",
        "chromium_headless_shell-*/chrome-linux/headless_shell",
        "chromium-*/chrome-win/chrome.exe",
        "chromium_headless_shell-*/chrome-win/headless_shell.exe",
        "chromium-*/chrome-mac/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "chromium_headless_shell-*/chrome-mac/headless_shell",
    ]
    for pattern in patterns:
        hits = sorted(glob.glob(os.path.join(root, pattern)), reverse=True)
        if hits:
            return hits[0]
    return None


def parse_doh_answers(payload) -> list[str]:
    """IPv4 answers from a DNS-over-HTTPS JSON response."""
    ips: list[str] = []
    if not isinstance(payload, dict):
        return ips
    for ans in payload.get("Answer") or []:
        if isinstance(ans, dict) and ans.get("type") == 1 and ans.get("data"):
            ips.append(str(ans["data"]))
    return ips


def doh_ips(hostname: str, timeout: float = 3.0) -> list[str]:
    """Resolve via public DNS-over-HTTPS (best effort, [] on failure).

    Browsers may use DoH (Chrome upgrades to Cloudflare/Google when the
    system resolver participates) while system DNS returns a different
    answer — e.g. a different NIC point of presence. Comparing the two
    tells us whether the user's browser might be landing elsewhere.
    """
    import json
    import urllib.parse
    import urllib.request

    quoted = urllib.parse.quote(hostname)
    for url in (
        f"https://cloudflare-dns.com/dns-query?name={quoted}&type=A",
        f"https://dns.google/resolve?name={quoted}&type=A",
    ):
        try:
            req = urllib.request.Request(
                url, headers={"Accept": "application/dns-json",
                              "User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8", "ignore"))
            ips = parse_doh_answers(payload)
            if ips:
                return ips
        except Exception:  # noqa: BLE001 - best effort only
            continue
    return []


def find_doh_ip(hostname: str) -> str | None:
    """First DoH IPv4 that differs from the system-DNS answer, or None."""
    try:
        system_ip = socket.gethostbyname(hostname)
    except Exception:  # noqa: BLE001
        system_ip = None
    for ip in doh_ips(hostname):
        if ip != system_ip:
            return ip
    return None


def playwright_package_available() -> bool:
    try:
        import playwright.async_api  # noqa: F401

        return True
    except Exception:
        return False


def browser_available() -> bool:
    """Playwright package importable AND a Chromium binary present."""
    return playwright_package_available() and find_chromium_executable() is not None


def want_headless() -> bool:
    """Headless by default: invisible, cannot be closed mid-check by
    the user (headed windows kept getting closed -> TargetClosedError,
    and flipping tabs annoyed users). EPOS_BROWSER_HEADLESS=0 forces a
    visible window (debugging); =1 forces headless."""
    env = os.environ.get("EPOS_BROWSER_HEADLESS", "").strip().lower()
    if env in ("0", "false", "no", "off"):
        return False
    return True


def should_retry_headless(exc: Exception, headless: bool) -> bool:
    """Window closed mid-check while headed -> retry once headless."""
    return (not headless) and "TargetClosedError" in str(exc)


def summarize_attempts(attempts: list[str]) -> str:
    """Compact attempt log for error messages: collapse repeated
    TargetClosed candidate lines, keep early homepage diagnostics."""
    out: list[str] = []
    closed = 0
    for line in attempts:
        if "TargetClosedError" in line and "Page.goto" in line:
            closed += 1
            continue
        out.append(line)
    if closed:
        out.append(f"({closed} candidate URLs -> TargetClosedError: browser closed)")
    if len(out) > 14:
        out = out[:10] + ["..."] + out[-3:]
    return " | ".join(out) or "none recorded"


def name_selector(field_name: str) -> str:
    """CSS selector for an input by its exact name attribute."""
    escaped = field_name.replace("\\", "\\\\").replace('"', '\\"')
    return f'[name="{escaped}"]'


def attr_selector(attr: str, value: str) -> str:
    """CSS selector for an element by an exact attribute value."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'[{attr}="{escaped}"]'


def _embedded_captcha_candidates(html: str) -> list[str]:
    """Quoted 4-8 char tokens near 'captcha' in page HTML/scripts.

    Diagnostic: some portals embed the expected captcha in a JS
    variable; if found, the terminal prints them for inspection.
    """
    found: list[str] = []
    for m in re.finditer(r"(?i)captcha", html or ""):
        snippet = html[max(0, m.start() - 40): m.end() + 120]
        for tok in re.findall(r"['\"]([A-Za-z0-9]{4,8})['\"]", snippet):
            if tok.lower() != "captcha" and tok not in found:
                found.append(tok)
    return found[:8]


def _sdms_endpoint(url: str) -> str:
    """Spring submit endpoint seen in PC XHR logs during real submits."""
    try:
        from urllib.parse import urlparse

        parsed = urlparse(url or "")
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}/Epos_Spring/sdms/SRC_Trans_Int"
    except Exception:
        pass
    return ""


def _direct_payload(rc_number: str, month: str, year: str,
                    captcha: str, salt: str) -> dict:
    """Exact Beneficiary JSON shape captured from portal JS (PC):
    {"month":"12","year":"2026","src_no":"011000250089",
     "captcha":"ae05T0","salt":"<uuid>"} - RC key is src_no."""
    payload = {"month": month, "year": year, "src_no": rc_number,
               "captcha": captcha}
    if salt:
        payload["salt"] = salt
    return payload


_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def _hunt_salt(html: str) -> str:
    """UUID salt embedded near 'salt' in page scripts/inputs, if any."""
    text = html or ""
    for m in re.finditer(r"(?i)salt", text):
        um = _UUID_RE.search(text[m.start(): m.start() + 160])
        if um:
            return um.group(0)
    m = re.search(r"name=[\"']salt[\"'][^>]*value=[\"']([^\"']+)[\"']",
                  text, re.I)
    if m:
        return m.group(1)
    m = re.search(r"value=[\"']([^\"']+)[\"'][^>]*name=[\"']salt[\"']",
                  text, re.I)
    if m:
        return m.group(1)
    return ""


def _html_fragments(text: str) -> list[str]:
    """String values inside a JSON response that look like HTML."""
    frags: list[str] = []
    stripped = (text or "").strip()
    if not (stripped.startswith("{") or stripped.startswith("[")):
        return frags
    try:
        obj = json.loads(stripped)
    except Exception:
        return frags
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, str):
            if "<" in cur and ">" in cur:
                frags.append(cur)
        elif isinstance(cur, dict):
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return frags


def _compact_key(key) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key).lower())


def _pick_str(d: dict, needles) -> str:
    lowered = {_compact_key(k): v for k, v in d.items()}
    compact_needles = [_compact_key(n) for n in needles]
    for nn in compact_needles:  # exact key first
        if nn in lowered:
            v = lowered[nn]
            if v is not None and str(v).strip() != "":
                return str(v)
    for nn in compact_needles:  # then substring keys
        for lk, v in lowered.items():
            if nn and nn in lk and v is not None and str(v).strip() != "":
                return str(v)
    return ""


def _num_from(value):
    """First number in a value ('1.000 Kg' -> 1.0); None if absent."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", str(value or ""))
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except Exception:
        return None


def _pick_num(d: dict, needles):
    return _num_from(_pick_str(d, needles))


def _commodity_from_key(key: str) -> str:
    c = _compact_key(key)
    if "saay" in c:
        return "SAAY Rice"
    if "pmf" in c:
        return "PMF Rice"
    if "frice" in c:
        return "FRice"
    if "atta" in c:
        return "Atta"
    return ""


def _commodities_from_dict(d: dict) -> dict:
    """{commodity: kg} from {atta: 1}, {attaQty: "1.000 Kg"}, nested
    {atta: {qty: 1}}, or pair rows {commodity: Atta, qty: 1}.

    Quantity-flavoured keys (attaQty, availQty...) win over plain
    commodity keys. The pair fallback must never read ids (fpsId!)
    as quantities.
    """
    out: dict[str, float] = {}
    qty_tokens = ("qty", "quantity", "amount", "kg", "avail", "entitl", "lift")
    flat: list[tuple[str, str, object]] = []  # (own key, effective key, value)

    def _walk(dd: dict, parent_key: str = "") -> None:
        for k, v in dd.items():
            if isinstance(v, dict):
                _walk(v, parent_key or str(k))
            else:
                flat.append((str(k), parent_key or str(k), v))

    _walk(d)
    for want_qty in (True, False):
        for own_key, eff_key, v in flat:
            canon = _commodity_from_key(eff_key) or _commodity_from_key(own_key)
            if not canon or canon in out:
                continue
            ck = _compact_key(eff_key) + _compact_key(own_key)
            if want_qty != any(t in ck for t in qty_tokens):
                continue
            num = _num_from(v)
            if num is not None:
                out[canon] = num
    if not out:
        name_val = _pick_str(d, ("commodityname", "commodity", "itemname", "item"))
        canon = _commodity_from_key(name_val)
        if not canon and name_val:
            norm = normalize_commodity(name_val)
            if norm in ("Atta", "PMF Rice", "SAAY Rice", "FRice"):
                canon = norm
        if not canon:
            for v in d.values():
                if isinstance(v, str):
                    c = _commodity_from_key(v)
                    if c:
                        canon = c
                        break
        qty = _pick_num(d, ("quantity", "qty", "amount", "kg", "value",
                            "entitlement", "availqty"))
        if canon and qty is None:
            for k2, v2 in d.items():
                ck = _compact_key(k2)
                if any(x in ck for x in ("fps", "member", "beneficiary",
                                         "year", "month", "total", "slno", "serial")):
                    continue
                if not any(t in ck for t in qty_tokens + ("value",)):
                    continue
                qty = _num_from(v2)
                if qty is not None:
                    break
        if canon and qty is not None:
            out[canon] = qty
    return out


_CANONICAL_COMMODITIES = ("Atta", "PMF Rice", "SAAY Rice", "FRice")


def _compact_scalar_map(d: dict) -> dict:
    return {_compact_key(k): v for k, v in d.items()
            if not isinstance(v, (dict, list))}


def _num_by_compact_keys(d: dict, keys):
    """Number at the first present compact key (exact keys only)."""
    m = _compact_scalar_map(d)
    for key in keys:
        ck = _compact_key(key)
        if ck in m:
            num = _num_from(m[ck])
            if num is not None:
                return num
    return None


def _commodity_name_from_entry(d: dict) -> str:
    """Canonical commodity named by a portal row (comm_name_eng /
    comm_short / comm_name_en ...), '' when the row names none."""
    m = _compact_scalar_map(d)
    for key in ("commnameeng", "commshort", "commnameen",
                "commoditynameeng", "commoditynameen", "commodityname",
                "commname", "commodity", "itemname", "item"):
        val = m.get(key)
        if isinstance(val, str) and val.strip():
            canon = _commodity_from_key(val)
            if canon:
                return canon
            norm = normalize_commodity(val)
            if norm in _CANONICAL_COMMODITIES:
                return norm
    for v in d.values():
        if isinstance(v, str):
            norm = normalize_commodity(v)
            if norm in _CANONICAL_COMMODITIES:
                return norm
    return ""


def _entitlement_entry(d: dict):
    """(canonical, entitled_kg, balance_kg) for an entitlement row.

    Portal rows look like {comm_name_eng: "Atta", allocation_qty:
    "1.000", bal_quantity_entitled: "0.000"} - entitled is the
    allocation, never the (post-lifting) balance.
    """
    canon = _commodity_name_from_entry(d)
    if not canon:
        return "", None, None
    entitled = _num_by_compact_keys(d, (
        "allocationqty", "allotqty", "allomtqty", "allocationquantity",
        "allottedqty", "entitledqty", "entitlementqty", "qty", "quantity",
        "amount"))
    bal = _num_by_compact_keys(d, (
        "balquantityentitled", "balquantity", "balqtyentitled", "balqty",
        "balancequantity", "balanceqty", "remainingqty", "remainingquantity"))
    return canon, entitled, bal


def _transaction_commodities(t: dict, entitled_availed: dict) -> dict:
    """Availed kg per commodity for one transaction row.

    Portal rows nest commodities under commoditylist[] with
    comm_short names and mostly-null sale fields; the reliable
    availed figure is allocation - balance from the entitlement
    rows (entitled_availed). Sale/allot fields are fallbacks.
    """
    commodities: dict[str, float] = {}
    nested: list[dict] = []
    for k, v in t.items():
        ck = _compact_key(k)
        if isinstance(v, list) and ("commodity" in ck or ck in ("commlist", "commodities")):
            nested.extend(x for x in v if isinstance(x, dict))
        elif isinstance(v, dict) and "commodity" in ck:
            nested.append(v)
    for entry in nested:
        canon = _commodity_name_from_entry(entry)
        if not canon:
            continue
        if canon in entitled_availed:
            commodities[canon] = entitled_availed[canon]
            continue
        qty = _num_by_compact_keys(entry, (
            "availedqty", "availqty", "availedquantity", "availquantity",
            "saleqty", "salequantity", "soldqty", "qty1", "recqty"))
        if qty is None:
            qty = _num_by_compact_keys(entry, (
                "allotqty", "allomtqty", "allocationqty", "allottedqty",
                "entitledqty"))
        if qty is not None:
            commodities[canon] = qty
    if not nested:
        commodities.update(_commodities_from_dict(t))
    for canon, qty in entitled_availed.items():
        commodities.setdefault(canon, qty)
    return commodities


def _find_dict_list(obj: dict, *needles) -> list[dict]:
    for k, v in obj.items():
        lk = _compact_key(k)
        if any(n in lk for n in needles):
            if isinstance(v, list):
                return [x for x in v if isinstance(x, dict)]
            if isinstance(v, dict):
                return [v]
            return []
    return []


def _collect_strings(value, out: list[str]) -> None:
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, dict):
        for v in value.values():
            _collect_strings(v, out)
    elif isinstance(value, list):
        for v in value:
            _collect_strings(v, out)


def _clean_text(text: str) -> str:
    """Unescape entities (&nbsp; etc.), strip tags, collapse whitespace."""
    return " ".join(re.sub(r"<[^>]+>", " ", html.unescape(text or "")).split())


def _find_scheme(obj, headings_text: str, whole_text: str) -> str:
    """Scheme token from cleaned heading text, explicit keys, or payload.

    Headings may carry &nbsp; entities or nested lists/dicts; callers
    pass tag-stripped, unescaped text. Order: heading "Scheme : X"
    first (authoritative portal label), then any explicit *scheme*
    key in the payload, then the same search over all strings.
    """
    def _from_text(text: str) -> str:
        m = re.search(r"(?i)scheme\s*[:\-]?\s*([A-Za-z][A-Za-z0-9]*)", text or "")
        if m and m.group(1).upper() not in ("NBSP", "NULL", "NONE"):
            return m.group(1).upper()
        return ""

    found = _from_text(headings_text)
    if found:
        return found
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            for k, v in cur.items():
                if "scheme" in _compact_key(k) and isinstance(v, str) and v.strip():
                    tok = re.sub(r"[^A-Za-z0-9]", "", v).upper()
                    if tok and tok not in ("NBSP", "NULL", "NONE", "NA"):
                        return tok
                stack.append(v)
        elif isinstance(cur, list):
            stack.extend(cur)
    return _from_text(whole_text)


def _parse_sdms_json(obj: dict, rc_number: str):
    """Parse a Beneficiary JSON reply -> (ParsedResult, outcome).

    outcome: "ok" (parsed results), "notfound" (respcode 204 /
    "No data found"), "unparsed" (success-shaped reply whose inner
    shape we could not map yet - caller prints it verbatim).
    """
    respcode = str(obj.get("respcode", "")).strip()
    respmsg = str(obj.get("respmsg", "") or "")
    member_dicts = _find_dict_list(obj, "memberlist")
    entitlement_dicts = _find_dict_list(obj, "entitlementlist")
    auth_dicts = _find_dict_list(obj, "authenticationslist", "authenticationlist", "authlist")
    trans_dicts = _find_dict_list(obj, "translist", "transactionlist")
    if respcode == "204" or (not any([member_dicts, entitlement_dicts])
                             and "no data" in respmsg.lower()):
        return ParsedResult(rc_number=rc_number, found=False), "notfound"

    heading_parts: list[str] = []
    for k, v in obj.items():
        if "heading" in str(k).lower():
            _collect_strings(v, heading_parts)
    headings = " ".join(_clean_text(part) for part in heading_parts)
    all_parts: list[str] = []
    _collect_strings(obj, all_parts)
    whole = " ".join(_clean_text(part) for part in all_parts)
    scheme = _find_scheme(obj, headings, whole)

    def _rx(pattern):
        m = re.search(pattern, headings, re.I)
        return m.group(1).strip() if m else ""

    members = []
    for m in member_dicts:
        name = _pick_str(m, ("membernameen", "membername", "member", "name"))
        member_id = _pick_str(m, ("memberid", "beneficiaryid", "id"))
        if not name and not member_id:
            continue
        members.append(Member(
            sl_no=_pick_str(m, ("slno", "sno")) or str(len(members) + 1),
            name=name, member_id=member_id,
            gender=_pick_str(m, ("gendertypegttypeid", "gender", "sex")),
            status=_pick_str(m, ("status", "active")),
            uid=_pick_str(m, ("uid", "aadhaar")),
            verification_status=_pick_str(m, ("kycuid", "verificationstatus", "verification", "verif")),
        ))
    entitlement: dict[str, float] = {}
    entitled_availed: dict[str, float] = {}
    for d in entitlement_dicts:
        canon, entitled_qty, bal_qty = _entitlement_entry(d)
        if canon and entitled_qty is not None:
            entitlement[canon] = entitled_qty
            if bal_qty is not None:
                entitled_availed[canon] = max(0.0, entitled_qty - bal_qty)
        else:
            entitlement.update(_commodities_from_dict(d))
    if not entitlement and heading_parts:
        try:
            hp = parse_result_html(" ".join(heading_parts),
                                   rc_number_hint=rc_number)
            if hp.entitlement:
                entitlement = dict(hp.entitlement)
        except Exception:
            pass
    authentications = []
    for a in auth_dicts:
        authentications.append(AuthRecord(
            sl_no=_pick_str(a, ("slno", "sno")) or str(len(authentications) + 1),
            fps_id=_pick_str(a, ("fpsid", "fps")),
            auth_type=_pick_str(a, ("authtype", "type", "authmode", "mode")),
            member=_pick_str(a, ("membernameen", "membername", "member")),
            error_code=_pick_str(a, ("responsecode", "errorcode", "code")),
            error_desc=_pick_str(a, ("errordesc", "errormessage", "error", "desc", "result")),
            date=_pick_str(a, ("authtime", "authdatetime", "transactiondate", "authdate", "availdate", "datetime", "date", "time", "timestamp")),
            total_auth=_pick_str(a, ("totalauth", "total")),
        ))
    transactions = []
    for t in trans_dicts:
        commodities = _transaction_commodities(t, entitled_availed)
        member_name = _pick_str(t, ("availedmembername", "membernameen", "membername", "member"))
        if not commodities and not member_name:
            continue
        transactions.append(Transaction(
            sl_no=_pick_str(t, ("slno", "sno")) or str(len(transactions) + 1),
            member=member_name,
            availed_fps=_pick_str(t, ("portfpsid", "fpsid", "fps")),
            allotted_month=_pick_str(t, ("allottedmonth", "month")),
            allotted_year=_pick_str(t, ("allottedyear", "year")),
            avail_date=_pick_str(t, ("availdate", "authtime", "transactiondate", "authdate", "datetime", "date")),
            avail_type=_pick_str(t, ("transstatus", "availtype", "authtype", "type", "status")),
            commodities=commodities,
        ))
    parsed = ParsedResult(
        rc_number=rc_number,
        district=_rx(r"District\s*:\s*([A-Za-z][A-Za-z ]*?)(?=Taluk|FPS|Scheme|$)") or (
            _pick_str(member_dicts[0], ("distnameen", "distname", "district"))
            if member_dicts else ""),
        taluk=_rx(r"Taluk\s*:\s*([A-Za-z][A-Za-z ]*?)(?=FPS|Scheme|$)") or (
            _pick_str(member_dicts[0], ("afsonameen", "afsoname", "taluk"))
            if member_dicts else ""),
        fps_id=_rx(r"FPS\s*Id\s*:\s*(\d+)") or (
            _pick_str(member_dicts[0], ("fpsid", "fps")) if member_dicts else ""
        ) or (authentications[0].fps_id if authentications else "") or (
            transactions[0].availed_fps if transactions else ""),
        fps_status=_rx(r"Status\s*:\s*(\w+)"),
        scheme=scheme,
        found=bool(members or entitlement),
        members=members, entitlement=entitlement,
        authentications=authentications, transactions=transactions,
    )
    if not parsed.found:
        return parsed, "unparsed"
    return parsed, "ok"


def _parse_direct_response(text: str, rc_number: str):
    """Parse a directpost response -> (ParsedResult, outcome).

    outcome: "ok", "notfound", "unparsed" (JSON success we could not
    map yet), or "captcha". Handles raw HTML, HTML inside JSON, and
    the portal's Beneficiary JSON (beneficary*List fields).
    """
    stripped = (text or "").strip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            obj = json.loads(stripped)
        except Exception:
            obj = None
        if isinstance(obj, dict) and any(
                "respcode" in _compact_key(k)
                or "beneficary" in _compact_key(k)
                or "beneficiary" in _compact_key(k) for k in obj):
            return _parse_sdms_json(obj, rc_number)

    def _try_parse(chunk: str):
        try:
            return parse_result_html(chunk, rc_number_hint=rc_number)
        except Exception:
            return None

    parsed = _try_parse(text)
    if parsed is not None and parsed.found:
        return parsed, "ok"
    for frag in _html_fragments(text):
        other = _try_parse(frag)
        if other is None:
            continue
        if other.found:
            return other, "ok"
        if other.captcha_error:
            parsed = other
    if parsed is None:
        parsed = _try_parse("") or parse_result_html(
            "", rc_number_hint=rc_number)
    return parsed, ("captcha" if parsed.captcha_error else "notfound")


async def _page_fps_id(page) -> str:
    """FPS Id shown on the form page (for payload variants that need it)."""
    try:
        value = await page.evaluate(
            """() => { const m = document.body.innerText.match(/FPS\\s*Id\\s*:\\s*(\\d+)/i);
              return m ? m[1] : ''; }""")
        return str(value or "")
    except Exception:
        return ""


async def _page_month_year(page):
    """Month/year for the Beneficiary query: the current month.

    The on-page selects are populated asynchronously (putMonths /
    putYears XHRs) and a reload leaves January selected, which made
    directpost query January and always get "No data found". The
    app checks the current month - the portal's own default - so
    use today's date deterministically.
    """
    today = datetime.date.today()
    return str(today.month), str(today.year)


class BrowserEposClient:
    """Drives a real Chromium through the same form the HTTP client uses."""

    def __init__(self, base_url: str | None = None, timeout: float = 30.0,
                 headless: bool | None = None):
        from .client import DEFAULT_URL

        self.base_url = base_url or os.environ.get("EPOS_URL", DEFAULT_URL)
        self.timeout = float(timeout)
        self.headless = want_headless() if headless is None else bool(headless)
        self.form = None
        self.form_url: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None
        self._xhr_log: list[str] = []  # xhr/fetch seen on the current submit
        self._sdms_sample_printed = False
        self._started = False
        self._net_log: list[str] = []  # response/requestfailed diagnostics
        self.executable: str | None = None  # browser binary actually used
        self._extra_launch_args: list[str] = []  # e.g. DoH host-resolver MAP
        self._submit_text = ""  # button text when submit has no name/id (SPA)

    # -- dedicated loop thread -------------------------------------------
    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
            self._thread = threading.Thread(
                target=self._loop.run_forever, name="epos-browser", daemon=True
            )
            self._thread.start()
        return self._loop

    def _call(self, coro, timeout_s: float | None = None):
        loop = self._ensure_loop()
        if not self._started:
            fut = asyncio.run_coroutine_threadsafe(self._start(), loop)
            try:
                fut.result(timeout=(timeout_s or self.timeout) + 30)
            except Exception as exc:  # noqa: BLE001
                raise self._wrap_error(exc, starting=True) from exc
            self._started = True
        fut = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return fut.result(timeout=(timeout_s or self.timeout) + 30)
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, EposError):
                raise
            raise self._wrap_error(exc) from exc

    @staticmethod
    def _wrap_error(exc: Exception, starting: bool = False) -> EposError:
        text = f"{exc.__class__.__name__}: {exc}"
        if starting and ("Executable doesn't exist" in text or "playwright" in text.lower()
                         or "ModuleNotFound" in exc.__class__.__name__
                         or "No module named 'playwright'" in text):
            return EposError(f"Could not start the real browser. {INSTALL_HINT}. ({text[:200]})")
        if "Timeout" in exc.__class__.__name__ or "timeout" in text.lower():
            return EposError(
                "The real browser timed out waiting for the NIC portal — it is often "
                "slow/busy. Wait a few minutes and try again. "
                f"({exc.__class__.__name__})"
            )
        return EposError(f"Real-browser check failed ({text[:300]}). {INSTALL_HINT}")

    def _profile_dir(self) -> str | None:
        """Persistent profile dir (cookies survive between runs, like
        the user's own browser). None when ephemeral is requested."""
        if os.environ.get("EPOS_BROWSER_EPHEMERAL", "").strip().lower() \
                in ("1", "true", "yes", "on"):
            return None
        override = os.environ.get("EPOS_BROWSER_PROFILE", "").strip()
        if override:
            return override
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        return os.path.join(root, ".browser-profile")

    async def _start(self):
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        exe = os.environ.get("EPOS_BROWSER_EXECUTABLE", "").strip() \
            or find_chromium_executable()
        self.executable = exe or None
        ctx_kwargs: dict = {
            "user_agent": _USER_AGENT,
            "locale": "en-IN",
            "viewport": {"width": 1366, "height": 850},
            "ignore_https_errors": True,
        }
        launch_kwargs: dict = {"args": list(_LAUNCH_ARGS) + list(self._extra_launch_args)}
        if exe:
            launch_kwargs["executable_path"] = exe

        # Try, in order: preferred display mode with persistent profile,
        # then ephemeral, then headless ephemeral. Persistent first so
        # portal cookies persist across runs (fresh ephemeral profiles
        # navigating straight to the form URL got 404/error where the
        # user's warmed-up real browser works).
        attempts: list[tuple[bool, bool]] = []
        for cand in ((self.headless, True), (self.headless, False), (True, False)):
            if cand not in attempts:
                attempts.append(cand)
        profile = self._profile_dir()
        last_exc: Exception | None = None
        used_persistent = False
        for headless, persistent in attempts:
            try:
                if persistent and profile:
                    os.makedirs(profile, exist_ok=True)
                    self._context = await self._pw.chromium.launch_persistent_context(
                        profile, headless=headless, **launch_kwargs, **ctx_kwargs)
                    self._browser = None
                    used_persistent = True
                else:
                    self._browser = await self._pw.chromium.launch(
                        headless=headless, **launch_kwargs)
                    self._context = await self._browser.new_context(**ctx_kwargs)
                    used_persistent = False
                self.headless = headless
                break
            except Exception as exc:  # noqa: BLE001 - try next launch mode
                last_exc = exc
                self._context = None
                self._browser = None
        else:
            raise last_exc if last_exc is not None else RuntimeError("browser launch failed")
        _ = used_persistent  # profile persistence is best-effort; ephemeral is fine
        await self._context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', "
            "{get: () => undefined, configurable: true});"
        )
        pages = self._context.pages
        self._page = pages[0] if pages else await self._context.new_page()
        try:
            self._page.on("response", self._on_response)
            self._page.on("request", self._on_request)
        except Exception:
            pass
        self._page.set_default_timeout(int(self.timeout * 1000))

        async def _accept_dialog(dialog):
            try:
                await dialog.accept()
            except Exception:
                pass

        def _on_response(resp):
            try:
                self._net_log.append(f"RESP {resp.status} {resp.url}")
            except Exception:
                pass
            del self._net_log[:-30]

        def _on_request_failed(req):
            try:
                self._net_log.append(f"FAIL {req.url} {req.failure}")
            except Exception:
                pass
            del self._net_log[:-30]

        self._page.on("dialog", _accept_dialog)
        self._page.on("response", _on_response)
        self._page.on("requestfailed", _on_request_failed)

    async def _shutdown(self):
        for closable in (self._context, self._browser):
            try:
                if closable is not None:
                    await closable.close()
            except Exception:
                pass
        try:
            if self._pw is not None:
                await self._pw.stop()
        except Exception:
            pass
        self._context = self._browser = self._pw = self._page = None

    def close(self) -> None:
        if self._loop is None:
            return
        try:
            if self._started:
                fut = asyncio.run_coroutine_threadsafe(
                    self._shutdown(), self._loop)
                fut.result(timeout=15)
        except Exception:
            pass
        try:
            self._loop.call_soon_threadsafe(self._loop.stop)
            if self._thread is not None:
                self._thread.join(timeout=5)
        except Exception:
            pass
        self._loop = None
        self._thread = None
        self._started = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    # -- form flow (mirror EposClient) ------------------------------------
    def open_form(self):
        try:
            self.form = self._call(self._open_form(), timeout_s=self.timeout * 3)
            return self.form
        except EposError as first:
            # Headed window was closed mid-check (users see a flipping
            # window and close it): relaunch headless and retry once.
            if should_retry_headless(first, self.headless):
                try:
                    self._call(self._shutdown())
                except Exception:
                    pass
                self._started = False
                self.headless = True
                try:
                    self.form = self._call(self._open_form(), timeout_s=self.timeout * 3)
                    return self.form
                except EposError as second:
                    raise EposError(
                        f"First attempt: {first}. Retried headless after the "
                        f"window closed; also failed: {second}"
                    ) from second
            # Maybe the user's browser lands on a different server via
            # DNS-over-HTTPS than system DNS does. If DoH answers with a
            # different IP, relaunch Chrome with that IP pinned for the
            # portal host (SNI/Host stay epos.jk.gov.in) and retry once.
            from urllib.parse import urlparse

            host = urlparse(self.base_url).hostname or ""
            doh_ip = find_doh_ip(host) if host else None
            if not doh_ip:
                raise
            try:
                self._call(self._shutdown())
            except Exception:
                pass
            self._started = False
            self._extra_launch_args = [
                f"--host-resolver-rules=MAP {host} {doh_ip}"]
            try:
                self.form = self._call(self._open_form(), timeout_s=self.timeout * 3)
                return self.form
            except EposError as second:
                raise EposError(
                    f"Standard DNS route failed ({first}). Retried with "
                    f"DNS-over-HTTPS IP {doh_ip} for {host}; also failed: {second}"
                ) from second

    async def _spa_scan(self):
        """Visible controls on a (React/SPA) page that has no classic form."""
        try:
            data = await self._page.evaluate("""() => {
              const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
              const inputs = [...document.querySelectorAll('input')].filter(vis).map(e => ({
                name: e.name || '', id: e.id || '', type: e.type || 'text',
                placeholder: e.placeholder || '',
                label: ((e.closest('label')?.innerText || '') + ' ' +
                  (e.id ? (document.querySelector('label[for="' + e.id + '"]')?.innerText || '') : '') + ' ' +
                  (e.parentElement?.innerText || '')).trim().slice(0, 60)
              }));
              const selects = [...document.querySelectorAll('select')].filter(vis)
                .map(e => ({name: e.name || '', id: e.id || ''}));
              const buttons = [...document.querySelectorAll('button, input[type=submit], input[type=button]')]
                .filter(vis).map(e => ({name: e.name || '', id: e.id || '',
                  text: (e.innerText || e.value || '').trim().slice(0, 40)}));
              const imgs = [...document.querySelectorAll('img')].filter(vis).slice(0, 10)
                .map(e => (e.getAttribute('src') || '') + '|' + (e.id || '') + '|' + (e.alt || ''));
              return {inputs, selects, buttons, imgs, title: document.title,
                      url: location.href,
                      text: (document.body?.innerText || '').slice(0, 1500)};
            }""")
        except Exception:
            return None
        return data if isinstance(data, dict) else None

    def _spa_form_from_scan(self, data, url):
        from urllib.parse import urlparse as _up

        if _up(url).path in ("", "/"):
            return None  # homepage guard: homepage widgets are not the form
        def blob(i):
            return " ".join(str(i.get(k) or "")
                            for k in ("name", "id", "type", "placeholder", "label")).lower()
        skip_types = ("hidden", "submit", "button", "checkbox", "radio", "file")
        rc = None
        captcha = None
        for inp in data.get("inputs") or []:
            b = blob(inp)
            if (inp.get("type") or "text").lower() in skip_types:
                continue
            if captcha is None and "captcha" in b:
                captcha = inp
            elif rc is None and any(k in b for k in (
                    "ration", "rc_no", "rcno", "rc number", "rcnumber", "card")):
                rc = inp
        if rc is None and captcha is not None:
            for inp in data.get("inputs") or []:
                if inp is not captcha and \
                        (inp.get("type") or "text").lower() not in skip_types:
                    rc = inp
                    break
        if rc is None:
            return None
        submit_btn = None
        for btn in data.get("buttons") or []:
            if any(k in (btn.get("text") or "").lower()
                   for k in ("submit", "search", "show", "view", "get", "find")):
                submit_btn = btn
                break
        if submit_btn is None and (data.get("buttons") or []):
            submit_btn = data["buttons"][0]
        form = FormInfo(
            action_url=url, method="POST",
            rc_field=rc.get("name") or rc.get("id") or "",
            captcha_field=(captcha.get("name") or captcha.get("id") or "") if captcha else "",
            submit_field=(submit_btn.get("name") or submit_btn.get("id") or "") if submit_btn else "",
            submit_value="",
        )
        self._submit_text = ""
        if submit_btn and not form.submit_field:
            self._submit_text = submit_btn.get("text") or ""
        return form

    async def _field_locator(self, field_name):
        """Locator for a field by name, falling back to id (SPA inputs)."""
        loc = self._page.locator(name_selector(field_name))
        try:
            if await loc.count() > 0:
                return loc.first
        except Exception:
            pass
        return self._page.locator(attr_selector("id", field_name)).first

    async def _try_discover(self, attempts=None, snapshot=False):
        """Form at the browser's current page, or None.

        Classic JSP form first; then SPA controls (new SMART-PDS portal
        pages may have no <form> and no captcha). Sets form/form_url.
        """
        try:
            html = await self._page.content()
        except Exception:
            return None
        url = self._page.url or self.base_url
        try:
            form = discover_form(html, url)
        except EposError:
            form = None
        if form is not None and (form.rc_field or form.captcha_field):
            self.form = form
            self.form_url = url
            return form
        data = await self._spa_scan()
        if data is not None:
            form = self._spa_form_from_scan(data, url)
            if form is not None:
                self.form = form
                self.form_url = url
                if attempts is not None:
                    attempts.append(
                        f"SPA form found at {url}: rc={form.rc_field} "
                        f"captcha={form.captcha_field or '-'} "
                        f"submit={form.submit_field or self._submit_text or '-'}")
                return form
            if snapshot and attempts is not None and any(
                    data.get(k) for k in ("inputs", "selects", "buttons")):
                controls = {k: data.get(k) for k in ("inputs", "selects", "buttons")}
                attempts.append(f"page controls at {url}: {str(controls)[:700]}")
        return None

    async def _goto_and_discover(self, url, attempts: list[str], label: str):
        """Navigate to url and look for the form; record outcome in attempts."""
        status = None
        try:
            resp = await self._page.goto(
                url, wait_until="commit",
                timeout=int(min(self.timeout, 15.0) * 1000))
            status = resp.status if resp is not None else None
        except Exception as exc:  # noqa: BLE001
            form = await self._try_discover(attempts, snapshot=True)
            if form is not None:
                attempts.append(f"{label} -> goto raised ({exc.__class__.__name__}) "
                                f"but form found at {self._page.url}")
                return form
            attempts.append(f"{label} -> {exc.__class__.__name__}: {str(exc)[:140]}")
            return None
        try:
            await self._page.wait_for_load_state("domcontentloaded", timeout=4000)
        except Exception:
            pass
        try:
            await self._page.wait_for_timeout(400)
        except Exception:
            pass
        form = await self._try_discover(attempts, snapshot=True)
        if form is not None:
            attempts.append(f"{label} -> form opened (HTTP {status}) at {self._page.url}")
            return form
        attempts.append(f"{label} -> HTTP {status} no form (landed {self._page.url})")
        return None

    async def _try_homepage_menu(self, attempts: list[str]):
        """On the (new SMART-PDS) homepage: find the Beneficiary entry.

        The homepage is a React SPA whose menus load asynchronously from
        an API (observed: /Epos_Spring/demo/get_Public_Menus). Searching
        for link text immediately after DOMContentLoaded misses them, so:
        wait for the text to become visible, snapshot the DOM, follow
        matching anchors, parse the menus API payload structurally,
        click matching text, and finally JS-click the deepest element
        whose own text matches (SPA menu items are often <li>/<div>
        click handlers, not <a> tags).
        """
        from urllib.parse import urlparse

        form = await self._try_discover()
        if form is not None:
            return form
        parsed = urlparse(self.base_url)
        origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else ""
        home = f"{origin}/" if origin else None
        keys = ("benef", "src_trans", "trans_int", "src_int",
                "ration card", "rc detail", "rcdetail")
        seen: set[str] = set()

        async def _follow(url, label):
            if not url or url in seen:
                return None
            seen.add(url)
            return await self._goto_and_discover(url, attempts, label)

        def _resolve(raw):
            raw = str(raw).strip().strip(",;:\"'")
            if not raw:
                return ""
            if raw.startswith("http"):
                return raw
            if raw.startswith("/"):
                return f"{origin}{raw}"
            return f"{origin}/{raw.lstrip('/')}"

        async def _back_home():
            if not home:
                return
            try:
                await self._page.goto(home, wait_until="commit",
                                      timeout=int(self.timeout * 1000))
                try:
                    await self._page.wait_for_load_state("networkidle", timeout=8000)
                except Exception:
                    pass
                try:
                    await self._page.locator("text=/beneficiary/i").first.wait_for(
                        state="visible", timeout=5000)
                except Exception:
                    pass
            except Exception:
                pass

        # Wait until the SPA actually renders its menu text.
        try:
            await self._page.locator("text=/beneficiary/i").first.wait_for(
                state="visible", timeout=8000)
            attempts.append("homepage menu text 'Beneficiary' became visible")
        except Exception as exc:  # noqa: BLE001
            attempts.append(f"homepage menu text wait -> {exc.__class__.__name__}")

        # Snapshot what the automation sees (diagnostics for the report).
        snap_links: list[tuple[str, str]] = []
        try:
            snap = await self._page.evaluate("""() => {
              const anchors = [...document.querySelectorAll('a[href]')].slice(0, 40)
                .map(a => [a.getAttribute('href') || '', (a.innerText || '').trim().slice(0, 40)]);
              const benef = [...document.querySelectorAll('*')]
                .filter(e => /beneficiary/i.test(e.innerText || '') && (e.innerText || '').trim().length < 80)
                .slice(0, 8)
                .map(e => e.tagName + ':' + (e.innerText || '').trim().slice(0, 60));
              const matches = [...document.querySelectorAll('a[href]')]
                .map(a => [a.getAttribute('href') || '', (a.innerText || '').trim().slice(0, 40)])
                .filter(pair => /benef|src_|trans_int|rc/i.test(pair[0] + ' ' + pair[1]));
              return {title: document.title, url: location.href, anchors: anchors, benef: benef, matches: matches.slice(0, 30)};
            }""")
            if isinstance(snap, dict):
                attempts.append("homepage snapshot: " + str(snap)[:900])
                for pair in snap.get("matches") or []:
                    try:
                        snap_links.append((str(pair[0]), str(pair[1])))
                    except Exception:
                        continue
                for pair in snap.get("anchors") or []:
                    try:
                        snap_links.append((str(pair[0]), str(pair[1])))
                    except Exception:
                        continue
        except Exception as exc:  # noqa: BLE001
            attempts.append(f"homepage snapshot failed -> {exc.__class__.__name__}")

        # 1) Anchors (hrefs may be relative like "SRC_Trans_Int").
        for href, text in snap_links:
            if not any(k in f"{href} {text}".lower() for k in keys):
                continue
            form = await _follow(_resolve(href), f"homepage link '{text[:40]}' ({href})")
            if form is not None:
                return form

        # 2) Menus API: structural extraction of every string value.
        try:
            menus = await self._page.evaluate("""async () => {
              const strs = []; const objs = [];
              const walk = (o) => {
                if (Array.isArray(o)) { o.forEach(walk); }
                else if (o && typeof o === 'object') {
                  const vals = Object.values(o).filter(v => typeof v === 'string');
                  if (vals.length) objs.push(vals.slice(0, 6));
                  Object.values(o).forEach(walk);
                } else if (typeof o === 'string') { strs.push(o); }
              };
              for (const u of ['/Epos_Spring/demo/get_Public_Menus', '/Epos_Spring/demo/get_Public_Side_Menus']) {
                try { walk(await (await fetch(u)).json().catch(() => null)); } catch (e) {}
              }
              return {objs: objs.slice(0, 30),
                      benefObjs: objs.filter(v => v.some(x => /benef/i.test(x))).slice(0, 10),
                      strs: strs.filter(s => /benef|src_|trans_int|\\.jsp/i.test(s)).slice(0, 30)};
            }""")
        except Exception:
            menus = None
        if isinstance(menus, dict):
            attempts.append("menus API sample: " + str(menus.get("objs") or [])[:500])
            if menus.get("benefObjs"):
                attempts.append("menus Beneficiary entries: "
                                + str(menus["benefObjs"])[:700])
                for vals in menus["benefObjs"]:
                    for raw in vals:
                        if any(k in str(raw).lower() for k in keys):
                            form = await _follow(_resolve(raw),
                                                 f"menus Beneficiary value ({raw})")
                            if form is not None:
                                return form
            for vals in menus.get("objs") or []:
                for raw in vals:
                    if any(k in str(raw).lower() for k in keys):
                        form = await _follow(_resolve(raw), f"menus API value ({raw})")
                        if form is not None:
                            return form
            for raw in menus.get("strs") or []:
                form = await _follow(_resolve(raw), f"menus API string ({raw})")
                if form is not None:
                    return form

        # 3) Click visible matching text (fresh homepage first).
        await _back_home()
        for sel in (
            'a:has-text("Beneficiary")',
            'button:has-text("Beneficiary")',
            '[role="menuitem"]:has-text("Beneficiary")',
            "text=/beneficiary/i",
            "text=/rc details/i",
        ):
            try:
                loc = self._page.locator(sel)
                await loc.first.wait_for(state="visible", timeout=3000)
                await loc.first.click()
            except Exception:  # noqa: BLE001 - not present/visible: next selector
                continue
            try:
                await self._page.wait_for_timeout(1500)
            except Exception:
                pass
            form = await self._try_discover()
            if form is not None:
                attempts.append(f"homepage menu '{sel}' -> form opened")
                return form
            attempts.append(
                f"homepage menu '{sel}' -> clicked, landed {self._page.url} (no form)")

        # 4) JS click on the deepest element whose own text matches.
        if home and (self._page.url or "").rstrip("/") != home.rstrip("/"):
            await _back_home()
        try:
            clicked = await self._page.evaluate("""() => {
              const els = [...document.querySelectorAll('*')]
                .filter(e => /beneficiary/i.test(e.innerText || '') && (e.innerText || '').trim().length < 60);
              els.sort((a, b) => (a.innerText.trim().length - b.innerText.trim().length));
              const el = els[0];
              if (!el) return 'notfound';
              const target = el.closest('a,button,li,[role="menuitem"]') || el;
              target.click();
              return target.tagName + ' :: ' + (target.getAttribute('href') || target.href || '');
            }""")
            attempts.append(f"homepage JS click -> {clicked}")
            if clicked and clicked != "notfound":
                try:
                    await self._page.wait_for_timeout(2000)
                except Exception:
                    pass
                form = await self._try_discover()
                if form is not None:
                    attempts.append("homepage JS click -> form opened")
                    return form
        except Exception as exc:  # noqa: BLE001
            attempts.append(f"homepage JS click failed -> {exc.__class__.__name__}")

        attempts.append("homepage menu -> no Beneficiary link/form found")
        return None

    async def _open_form(self):
        from urllib.parse import urlparse

        timeout_ms = int(self.timeout * 1000)
        attempts: list[str] = []
        parsed = urlparse(self.base_url)
        home = f"{parsed.scheme}://{parsed.netloc}/" if parsed.netloc else None

        # Already on a form page (after a captcha error, or a classic
        # results page still showing the form): reuse it as-is.
        form = await self._try_discover()
        if form is not None:
            return form

        # Fast path (card 2..N): the form URL that worked last time,
        # directly — skips the homepage/menu dance on every card. Falls
        # through to the full flow below if it no longer opens.
        if self.form_url:
            fast_attempts: list[str] = []
            form = await self._goto_and_discover(
                self.form_url, fast_attempts, "known form URL")
            if form is not None:
                return form
            attempts.extend(fast_attempts)

        # Homepage first: like a real browsing session. A fresh browser
        # profile going straight to the form URL got 404/errors where the
        # user's warmed-up browser (homepage cookies already set) works.
        # JS on the homepage may set the session/anti-bot cookies.
        home_ok = False
        if home:
            try:
                await self._page.goto(home, wait_until="commit", timeout=timeout_ms)
                try:
                    # SPA homepage loads menus via API after first paint;
                    # wait for network to settle or we search too early.
                    await self._page.wait_for_load_state(
                        "networkidle", timeout=min(timeout_ms, 8000))
                except Exception:
                    pass
                await self._page.wait_for_timeout(800)
                home_ok = True
            except Exception as exc:  # noqa: BLE001 - homepage is best-effort
                attempts.append(f"homepage -> {exc.__class__.__name__}: {str(exc)[:140]}")

        # In-portal navigation: some portals only serve the form after
        # arriving via their own menu (session established by clicks),
        # while direct-URL navigation 404s. Try that route first.
        if home and home_ok:
            form = await self._try_homepage_menu(attempts)
            if form is not None:
                return form

        for candidate in candidate_urls(self.base_url):
            goto_kwargs = {"wait_until": "commit", "timeout": timeout_ms}
            if home:
                goto_kwargs["referer"] = home
            try:
                resp = await self._page.goto(candidate, **goto_kwargs)
            except Exception as exc:  # noqa: BLE001
                # The browser may still have landed on the form (redirects
                # can abort goto with ERR_ABORTED) — salvage-check the page.
                try:
                    await self._page.wait_for_timeout(600)
                except Exception:
                    pass
                form = await self._try_discover()
                if form is not None:
                    attempts.append(f"{candidate} -> goto raised ({exc.__class__.__name__}) "
                                    "but form was on the landed page")
                    return form
                attempts.append(f"{candidate} -> {exc.__class__.__name__}: {str(exc)[:180]}")
                continue
            status = resp.status if resp is not None else None
            url = self._page.url or candidate
            try:
                await self._page.wait_for_load_state(
                    "domcontentloaded", timeout=min(timeout_ms, 10000))
            except Exception:
                pass
            if status is not None and status >= 400:
                attempts.append(f"{candidate} -> HTTP {status} (landed {url})")
                continue
            form = await self._try_discover()
            if form is not None:
                return form
            attempts.append(f"{candidate} -> HTTP {status} but no form found (landed {url})")

        net_tail = "; ".join(self._net_log[-6:])
        closed_note = (
            " NOTE: the Chromium window was closed before the check finished "
            "(TargetClosedError) - please leave the Chromium window open until "
            "the Site Health report appears; it closes by itself."
            if any("TargetClosedError" in a for a in attempts) else "")
        raise EposError(
            "The real Chromium browser could not open the Beneficiary Details "
            f"form. Attempts: {summarize_attempts(attempts)}"
            + (f" | Browser net log: {net_tail}" if net_tail else "")
            + f". Test {self.base_url} in your own browser. {INSTALL_HINT}"
            + closed_note
        )

    async def _captcha_locator(self):
        page = self._page
        selectors = [
            'img[src*="captcha" i]',
            'img[id*="captcha" i]',
            'img[alt*="captcha" i]',
        ]
        if self.form is not None and self.form.captcha_img_url:
            key = self.form.captcha_img_url.split("?")[0].rstrip("/").split("/")[-1]
            if key:
                selectors.insert(0, f'img[src*="{key}"]')
        # The SPA may render the captcha image a few seconds after the
        # form inputs appear; wait for it instead of failing instantly.
        try:
            await page.locator(", ".join(selectors)).first.wait_for(
                state="visible", timeout=8000)
        except Exception:
            pass
        for sel in selectors:
            loc = page.locator(sel)
            try:
                if await loc.count() > 0:
                    return loc.first
            except Exception:
                continue
        # Fallback: tag the img/canvas nearest the captcha input,
        # polling briefly while it renders.
        field = self.form.captcha_field if self.form else ""
        for _ in range(10):
            try:
                tagged = await page.evaluate("""([field]) => {
                    const inp = document.querySelector('[name="' + field + '"]')
                        || document.getElementById(field);
                    const media = [...document.querySelectorAll('img, canvas')];
                    let hit = media.find(i => /captcha/i.test(
                        (i.getAttribute('src') || '') + ' ' + i.id + ' ' +
                        (i.alt || '') + ' ' + (i.className || '')));
                    if (!hit && inp) {
                        let el = inp;
                        for (let d = 0; d < 8 && el && !hit; d++) {
                            el = el.parentElement;
                            if (el) hit = el.querySelector('img, canvas');
                        }
                    }
                    document.querySelectorAll('[data-epos-captcha]').forEach(e =>
                        e.removeAttribute('data-epos-captcha'));
                    if (hit) hit.setAttribute('data-epos-captcha', '1');
                    return !!hit;
                }""", [field])
            except Exception:
                tagged = False
            if tagged:
                loc = page.locator('[data-epos-captcha="1"]')
                try:
                    if await loc.count() > 0:
                        return loc.first
                except Exception:
                    pass
            try:
                await page.wait_for_timeout(700)
            except Exception:
                pass
        return None


    def _on_request(self, request):
        try:
            if "sdms" in request.url and request.method == "POST":
                data = request.post_data or ""
                if data:
                    self._last_sdms_post = data
                    print(f"[browser] sdms POSTDATA: {data[:600]}", flush=True)
        except Exception:
            pass

    def _on_response(self, response):
        try:
            req = response.request
            if req.resource_type in ("xhr", "fetch"):
                entry = f"{response.status} {response.url}"[:180]
                if "sdms" in response.url:
                    try:
                        entry += f" POSTDATA={(req.post_data or '')[:500]}"
                    except Exception:
                        pass
                self._xhr_log.append(entry)
        except Exception:
            pass

    async def _submit_direct(self, page, form, rc_number: str,
                             captcha_text: str):
        """POST the exact Beneficiary JSON the page JS sends, fresh session.

        Captured shape (PC 19:28): {"month":"12","year":"2026",
        "src_no":"<RC>","captcha":"<text>","salt":"<uuid>"} to
        /Epos_Spring/sdms/SRC_Trans_Int. Salt tries: hunted from the
        page (if embedded), a generated UUID, then omitted. Cookies
        are cleared first so this session never fetched a captcha
        image (the user's everyday-browser state).

        Returns (status, ParsedResult) like _submit.
        """
        month, year = await _page_month_year(page)
        hunted = ""
        try:
            hunted = _hunt_salt(await page.content())
        except Exception:
            pass
        print(f"[browser] directpost: month={month} year={year} "
              f"hunted_salt={hunted or '(none)'}", flush=True)
        try:
            await self._context.clear_cookies()
            print("[browser] directpost: cookies cleared (fresh session)",
                  flush=True)
        except Exception:
            pass
        url = _sdms_endpoint(form.action_url or page.url)
        salts: list[str] = []
        if hunted:
            salts.append(hunted)
        salts.append(str(uuid.uuid4()))
        salts.append("")
        saw_captcha_error = saw_notfound200 = saw_http_error = False
        last_parsed = None
        seen_salts: set[str] = set()
        for salt in salts:
            if salt in seen_salts:
                continue
            seen_salts.add(salt)
            payload = _direct_payload(rc_number, month, year,
                                      captcha_text, salt)
            print(f"[browser] directpost try: {url} payload={payload}",
                  flush=True)
            try:
                resp = await self._context.request.post(
                    url, data=json.dumps(payload),
                    headers={"Content-Type": "application/json",
                             "X-Requested-With": "XMLHttpRequest",
                             "Referer": page.url},
                    timeout=15000)
                text = await resp.text()
                status_code = resp.status
            except Exception as exc:
                print(f"[browser] directpost ERROR {url}: {exc}", flush=True)
                saw_http_error = True
                continue
            parsed, outcome = _parse_direct_response(text, rc_number)
            print(f"[browser] directpost outcome: url={url} "
                  f"status={status_code} outcome={outcome} "
                  f"found={parsed.found} captcha_error={parsed.captcha_error}",
                  flush=True)
            if outcome == "ok":
                if not getattr(self, "_sdms_sample_printed", False):
                    self._sdms_sample_printed = True
                    excerpt = text[:1500]
                    try:
                        obj = json.loads(text)
                        if isinstance(obj, dict):
                            parts = []
                            for kk, vv in obj.items():
                                lk = _compact_key(kk)
                                if any(n in lk for n in (
                                        "entitlementlist", "translist",
                                        "authenticationslist", "memberlist")):
                                    parts.append(f"{kk}={json.dumps(vv)[:1200]}")
                            if parts:
                                excerpt = " | ".join(parts)
                    except Exception:
                        pass
                    print(f"[browser] sdms sample excerpts (send this): "
                          f"{excerpt}", flush=True)
                return "ok", parsed
            snippet = " ".join(re.sub(r"<[^>]+>", " ", text).split())[:300]
            if outcome == "unparsed":
                # Success-shaped reply in an unmapped shape: print it
                # verbatim (one paste maps it exactly), then fall back
                # to the DOM/OCR path for this card.
                print(f"[browser] directpost UNPARSED JSON payload: "
                      f"{text[:4000]}", flush=True)
                saw_captcha_error = True
                last_parsed = parsed
                break
            if outcome == "captcha" or parsed.captcha_error:
                saw_captcha_error = True
            elif status_code >= 400:
                saw_http_error = True
            else:
                saw_notfound200 = True
            print(f"[browser] directpost rejected snippet: {snippet!r}",
                  flush=True)
            last_parsed = parsed
            if saw_captcha_error:
                break  # definitive: same code against other salts too
        # Refresh the on-page form so a following OCR attempt
        # screenshots an image matching the current session.
        try:
            await page.goto(page.url, wait_until="domcontentloaded",
                            timeout=8000)
        except Exception:
            pass
        if last_parsed is None:
            last_parsed = parse_result_html("", rc_number_hint=rc_number)
        if saw_captcha_error or (saw_http_error and not saw_notfound200):
            return "captcha_failed", last_parsed
        return "not_found", last_parsed

    def fetch_captcha(self) -> CaptchaChallenge:
        return self._call(self._fetch_captcha())

    async def _fetch_captcha(self):
        if self.form is None:
            await self._open_form()
        loc = await self._captcha_locator()
        if loc is None:
            raise EposError(
                "No captcha image found on the portal form in the browser. "
                "The portal layout may have changed — open SRC_Trans_Int in "
                "your browser and send a screenshot."
            )
        await loc.scroll_into_view_if_needed()
        image = await loc.screenshot()
        return CaptchaChallenge(image_bytes=image, content_type="image/png")

    def submit(self, rc_number: str, captcha_text: str, blind: bool = False,
               mode: str | None = None):
        mode = mode or ("blind" if blind else "normal")
        return self._call(self._submit(rc_number, captcha_text, mode),
                          timeout_s=self.timeout * 2)

    async def _submit(self, rc_number: str, captcha_text: str, mode: str = "normal"):
        if self.form is None:
            await self._open_form()
        page = self._page
        form = self.form
        self._xhr_log = []
        blocked_xhr: list[str] = []
        _block = None
        if mode == "noajax":
            # Block xhr/fetch for this submit: if the portal validates
            # the captcha via an AJAX call that fails open, the plain
            # form post then goes through (as in the user's browser).
            async def _block_route(route):
                try:
                    if route.request.resource_type in ("xhr", "fetch"):
                        blocked_xhr.append(route.request.url[:180])
                        await route.abort()
                    else:
                        await route.continue_()
                except Exception:
                    pass
            try:
                await page.route("**/*", _block_route)
                _block = _block_route
            except Exception:
                mode = "normal"
        if mode == "blind":
            # Fresh-session submit: drop the session cookie so this POST
            # creates a server session that never fetched a captcha
            # image. In the user's own (long-lived) browser the portal
            # accepts any code this way (screenshot proof: random
            # 999999 typed against image "njjo!5" still showed results).
            try:
                await self._context.clear_cookies()
            except Exception:
                pass
            print("[browser] blind submit: cookies cleared, submitting "
                  "without a captcha image fetch", flush=True)
        if mode == "directpost":
            # Bypass the page's Submit button entirely: on this portal
            # page JS intercepts the click and blocks wrong captchas
            # before any POST (PC evidence: input retained, no
            # navigation, no verify XHR). Serialize the live form and
            # POST it from the browser context (same cookies/session).
            return await self._submit_direct(page, form, rc_number, captcha_text)
        if form.rc_field:
            await (await self._field_locator(form.rc_field)).fill(rc_number)
        if form.captcha_field:
            await (await self._field_locator(form.captcha_field)).fill(captcha_text)
        try:
            await page.wait_for_timeout(300)
        except Exception:
            pass
        filled_debug = ""
        try:
            filled_debug = await page.evaluate(
                """([rcf, capf]) => {
                  const get = f => document.querySelector('[name="' + f + '"]')
                    || document.getElementById(f);
                  const rcEl = rcf ? get(rcf) : null;
                  const capEl = capf ? get(capf) : null;
                  return 'rc=' + (rcEl ? rcEl.value : '?') +
                    ' captchaLen=' + (capEl ? (capEl.value || '').length : '?');
                }""", [form.rc_field or "", form.captcha_field or ""])
        except Exception:
            pass
        # Month/Year selects keep the page's pre-selected values (the
        # current month, as in a normal browser visit).
        submit_loc = None
        if form.submit_field:
            submit_loc = await self._field_locator(form.submit_field)
        if submit_loc is None and getattr(self, "_submit_text", ""):
            submit_loc = page.get_by_text(self._submit_text).first
        if submit_loc is None:
            # Prefer real buttons: bare <button>Submit</button> has no
            # name/type for discover_form to find, and get_by_text can
            # match a large ancestor container instead of the button.
            wanted = []
            if getattr(self, "_submit_text", ""):
                wanted.append(self._submit_text)
            wanted += ["Submit", "Search"]
            for txt in wanted:
                try:
                    cand = page.locator(f'button:has-text("{txt}")').first
                    if await cand.count() > 0:
                        submit_loc = cand
                        break
                    cand2 = page.locator(
                        f'input[type="submit"][value*="{txt}" i], '
                        f'input[type="button"][value*="{txt}" i]').first
                    if await cand2.count() > 0:
                        submit_loc = cand2
                        break
                except Exception:
                    continue
            if submit_loc is None:
                try:
                    cand = page.get_by_text(wanted[0]).first
                    if await cand.count() > 0:
                        submit_loc = cand
                except Exception:
                    pass
        if submit_loc is None:
            submit_loc = page.locator(
                'input[type="submit"], button[type="submit"], button').first
        cdp = None
        if mode == "nojs":
            # Disable page JS right before submitting: portals that
            # validate only in JS (AJAX/inline check) then submit the
            # plain form and the server renders results. Fills are
            # already done; Enter triggers native implicit submission.
            try:
                if form.captcha_field:
                    await (await self._field_locator(form.captcha_field)).focus()
            except Exception:
                pass
            try:
                cdp = await page.context.new_cdp_session(page)
                await cdp.send("Emulation.setScriptExecutionDisabled",
                               {"value": True})
                print("[browser] nojs submit: page scripts disabled, "
                      "pressing Enter to submit the plain form", flush=True)
            except Exception:
                cdp = None
        try:
            # SPA submits often do not navigate at all: don't wait the
            # full timeout for a navigation that may never happen.
            async with page.expect_navigation(
                    wait_until="domcontentloaded",
                    timeout=min(5000, int(self.timeout * 1000))):
                if mode == "nojs" and cdp is not None:
                    await page.keyboard.press("Enter")
                else:
                    await submit_loc.click()
        except Exception:
            # Postback may not navigate (same-page update); give it a moment.
            try:
                await page.wait_for_load_state("domcontentloaded",
                                               timeout=int(self.timeout * 1000))
            except Exception:
                pass
            await page.wait_for_timeout(1000)
        html = await page.content()
        parsed = parse_result_html(html, rc_number_hint=rc_number)
        if _block is not None:
            try:
                await page.unroute("**/*", _block)
            except Exception:
                pass
        if mode == "nojs" and cdp is not None:
            # Fallback: Enter may not submit this form - raw CDP mouse
            # click on the Submit button (locator clicks need JS).
            if not parsed.found:
                try:
                    box = await submit_loc.bounding_box()
                    if box:
                        x = box["x"] + box["width"] / 2
                        y = box["y"] + box["height"] / 2
                        for evt in ("mousePressed", "mouseReleased"):
                            await cdp.send("Input.dispatchMouseEvent", {
                                "type": evt, "x": x, "y": y,
                                "button": "left", "clickCount": 1})
                        await page.wait_for_timeout(1800)
                        html = await page.content()
                        parsed = parse_result_html(html, rc_number_hint=rc_number)
                        print("[browser] nojs submit: CDP mouse-click "
                              "fallback used", flush=True)
                except Exception:
                    pass
            try:
                await cdp.send("Emulation.setScriptExecutionDisabled",
                               {"value": False})
                await cdp.detach()
            except Exception:
                pass
            cdp = None
        if mode != "normal":
            print(f"[browser] {mode} submit outcome: found={parsed.found} "
                  f"captcha_error={parsed.captcha_error} "
                  f"xhr={self._xhr_log[-4:]} blocked={blocked_xhr[-4:]}",
                  flush=True)
        if parsed.captcha_error:
            try:
                dbg = await page.evaluate("""() => ({
                  url: location.href,
                  inputs: [...document.querySelectorAll('input')].slice(0, 10)
                    .map(e => (e.name || e.id || e.type) + '=' +
                      (/captcha/i.test(e.name + e.id)
                        ? '<len ' + (e.value || '').length + '>'
                        : (e.value || '').slice(0, 20))),
                  text: (document.body?.innerText || '').slice(0, 250)
                })""")
                print(f"[browser] captcha rejected on submit (mode={mode}) "
                      f"(filled before submit: {filled_debug}) "
                      f"xhr={self._xhr_log[-5:]} blocked={blocked_xhr[-5:]}: {dbg}",
                      flush=True)
            except Exception:
                pass
            try:
                await self._try_discover()
            except Exception:
                pass
            return "captcha_failed", parsed
        if not parsed.found:
            return "not_found", parsed
        return "ok", parsed
