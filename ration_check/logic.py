"""Ration-card biometric cross-check rules.

This module is deliberately pure (no network, no HTML): it takes the
structured data parsed from the ePOS result page and decides, for one
ration card, whether the biometric authentication succeeded and whether
the full entitlement was actually lifted.

Rules (as requested by the user, from the J&K ePOS portal layout):

* **NPHH scheme** households (any member count) -> two confirmations:
  ``Atta`` and ``FRice`` only.
* Household with **7 or more members** -> two confirmations are checked:
  ``Atta`` and ``FRice`` (exactly 7 is in this bracket - a completed
  7-member card shows only these two columns).
* Household with **fewer than 7 members** -> three columns are checked:
  ``Atta``, ``PMF Rice`` and ``FRice``.
* **AAY scheme** households with **more than 3 members** -> three columns:
  ``Atta``, ``SAAY Rice`` and ``FRice`` (AAY entitlement columns, confirmed
  from a real portal screenshot: Atta 1 kg, SAAY Rice 35 kg, FRice 34 kg
  for a 7-member AAY card). AAY with **3 or fewer members** -> ``Atta`` and
  ``FRice`` only (confirmed from a real 1-member AAY result: Atta 1 kg,
  FRice 34 kg, Bio Success - a completed card).

The checker always cross-verifies every commodity that the portal shows
in the *Entitlement* table against what appears under *Avail.Commodity*
in the *Transaction Details* table.

Column-shape gate (strict):

* **AAY scheme with exactly its rule columns** (Atta + SAAY Rice + FRice
  when >3 members; Atta + FRice when 3 or fewer) -> column check OK.
  Missing any of those columns -> ``NOT_DONE``.
* **7 or more members, or any-size NPHH, with exactly the 2 columns
  (Atta, FRice)** -> column check OK.
* **PHH fewer than 7 members without all 3 columns (Atta, PMF Rice, FRice)**
  -> verdict ``NOT_DONE`` ("Not Done"), even if the columns that *are*
  present were lifted correctly.
* **An extra column beyond the scheme's expected columns** (e.g. PMF Rice
  on an AAY card, or SAAY Rice on a PHH card) -> column check is not OK;
  a would-be Success is downgraded to "Check Manually" so the entitlement
  type can be verified.

Biometric success is confirmed when the *Authentications* table has a
row with Error Code ``100`` / Error Desc ``Success`` (the transaction's
``Avail. Type`` of ``Bio``/``Fusion`` is used as supporting evidence).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

EPS = 0.001  # tolerance for kg comparisons (portal shows 0.750 etc.)

# Canonical display names for the commodity columns on the portal.
_CANONICAL = {
    "atta": "Atta",
    "pmf rice": "PMF Rice",
    "pmfrice": "PMF Rice",
    "saay rice": "SAAY Rice",
    "saayrice": "SAAY Rice",
    "frice": "FRice",
    "fice": "FRice",
    "f rice": "FRice",
    "rice": "Rice",
}

# Order in which commodities are reported first.
COMMODITY_ORDER = ["Atta", "PMF Rice", "SAAY Rice", "FRice"]


def normalize_commodity(raw: str) -> str:
    """'Atta(December)(Kg)' -> 'Atta'; 'PMF Rice(December)(Kg)' -> 'PMF Rice'."""
    name = (raw or "").split("(")[0].strip()
    key = " ".join(name.lower().split())
    return _CANONICAL.get(key, name.title() if name else name)


def parse_number(text) -> float | None:
    """Parse a portal quantity cell ('0.750', '10.000', '-', '') -> float/None."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    cleaned = str(text).strip().replace(",", "")
    if cleaned in ("", "-", "--", "NA", "N/A"):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def fmt_qty(value: float | None) -> str:
    if value is None:
        return "-"
    return ("%g" % value)


@dataclass
class Member:
    sl_no: str = ""
    name: str = ""
    member_id: str = ""
    gender: str = ""
    status: str = ""
    uid: str = ""
    verification_status: str = ""


@dataclass
class AuthRecord:
    sl_no: str = ""
    fps_id: str = ""
    auth_type: str = ""
    member: str = ""
    error_code: str = ""
    error_desc: str = ""
    date: str = ""
    total_auth: str = ""

    @property
    def is_success(self) -> bool:
        return self.error_code.strip() == "100" or "success" in self.error_desc.lower()


@dataclass
class Transaction:
    sl_no: str = ""
    member: str = ""
    availed_fps: str = ""
    allotted_month: str = ""
    allotted_year: str = ""
    avail_date: str = ""
    avail_type: str = ""
    commodities: dict = field(default_factory=dict)  # canonical name -> kg


@dataclass
class ParsedResult:
    """Everything extracted from one SRC_Trans_Int result page."""

    rc_number: str = ""
    district: str = ""
    taluk: str = ""
    fps_id: str = ""
    fps_status: str = ""
    scheme: str = ""
    members: list = field(default_factory=list)  # list[Member]
    entitlement: dict = field(default_factory=dict)  # canonical name -> kg
    authentications: list = field(default_factory=list)  # list[AuthRecord]
    transactions: list = field(default_factory=list)  # list[Transaction]
    found: bool = False
    captcha_error: bool = False
    page_message: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def _is_nph_scheme(scheme: str = "") -> bool:
    """NPHH/NPH (portal short name varies) is the 2-column scheme."""
    return (scheme or "").strip().upper() in ("NPH", "NPHH")


def expected_commodities(member_count: int, scheme: str = "") -> list[str]:
    """Required portal columns for a household (scheme + member count).

    * AAY scheme, more than 3 members -> Atta + SAAY Rice + FRice (3)
    * AAY scheme, 3 or fewer members   -> Atta + FRice (2)
    * NPHH/NPH, any member count       -> Atta + FRice (2)
    * PHH/other, 7 or more members     -> Atta + FRice (2)
    * PHH/other, fewer than 7 members  -> Atta + PMF Rice + FRice (3)
    """
    if (scheme or "").strip().upper() == "AAY":
        if member_count > 3:
            return ["Atta", "SAAY Rice", "FRice"]
        return ["Atta", "FRice"]
    if _is_nph_scheme(scheme):
        return ["Atta", "FRice"]
    if member_count >= 7:
        return ["Atta", "FRice"]
    return ["Atta", "PMF Rice", "FRice"]


def _availed_totals(transactions) -> dict:
    totals: dict[str, float] = {}
    for txn in transactions:
        for name, qty in (txn.commodities or {}).items():
            value = parse_number(qty)
            if value is None:
                continue
            key = normalize_commodity(name)
            totals[key] = totals.get(key, 0.0) + value
    return totals


def evaluate(parsed: ParsedResult, source: str = "live") -> dict:
    """Cross-check one parsed card and return a JSON-friendly verdict dict."""
    member_count = len(parsed.members or [])
    entitlement = {
        normalize_commodity(k): v
        for k, v in (parsed.entitlement or {}).items()
        if parse_number(v) is not None
    }
    availed = _availed_totals(parsed.transactions or [])
    scheme = (parsed.scheme or "").strip().upper()
    # SAAY Rice is AAY-specific: if a result omits/misreads the Scheme
    # field but shows SAAY Rice, judge it by the AAY rule.
    if scheme != "PHH" and ("SAAY Rice" in entitlement or "SAAY Rice" in availed):
        scheme = "AAY"
    expected = expected_commodities(member_count, scheme)

    # Ordered union: rule commodities first, then any extra entitled ones.
    ordered = list(expected)
    for name in COMMODITY_ORDER:
        if name not in ordered:
            ordered.append(name)
    for name in list(entitlement) + list(availed):
        if name not in ordered:
            ordered.append(name)

    commodities = []
    for name in ordered:
        entitled = entitlement.get(name)
        lifted = availed.get(name, 0.0)
        in_expected = name in expected
        if entitled is None:
            if name in availed:
                status = "AVAILED_NO_ENTITLEMENT"
            elif in_expected:
                status = "NOT_ENTITLED"
            else:
                continue  # not expected, not entitled, not availed: ignore
        elif lifted >= entitled - EPS:
            status = "FULL"
        elif lifted > EPS:
            status = "SHORT"
        else:
            status = "MISSING"
        commodities.append(
            {
                "name": name,
                "entitled": entitled,
                "availed": round(lifted, 3),
                "shortfall": round(entitled - lifted, 3) if entitled is not None else None,
                "status": status,
                "expected_by_rule": in_expected,
            }
        )

    # Zero-quantity entitlement rows (0.000 kg) are shown by the portal
    # but are not liftable entitlement: 0/0 must not count as a passed
    # lifting check (card 011000250114 shows Atta/FRice 0.000, no PMF).
    entitled_checks = [
        c for c in commodities
        if c["entitled"] is not None and c["entitled"] > EPS
    ]
    missing_expected = [
        c["name"] for c in commodities if c["status"] == "NOT_ENTITLED" and c["expected_by_rule"]
    ]
    # Strict column-shape gate: which required columns does the portal show?
    entitled_names = set(entitlement)
    extra_entitled = [name for name in entitlement if name not in expected]
    present_columns = [c for c in expected if c in entitled_names]
    missing_columns = list(missing_expected)
    extra_columns = list(extra_entitled)
    if not missing_columns and not extra_columns:
        column_status = "OK"
    elif missing_columns:
        column_status = "MISSING"
    else:
        column_status = "EXTRA"
    column_ok = not missing_columns
    all_full = bool(entitled_checks) and all(c["status"] == "FULL" for c in entitled_checks)
    any_lifted = any(v > EPS for v in availed.values())
    has_transaction = bool(parsed.transactions)

    auths = parsed.authentications or []
    success_auths = [a for a in auths if a.is_success]
    auth_success = bool(success_auths)
    bio_types = {"bio", "fusion", "eye", "face", "iris"}
    txn_bio = any(
        (t.avail_type or "").strip().lower() in bio_types for t in (parsed.transactions or [])
    )
    if auth_success:
        a = success_auths[0]
        auth_status = "SUCCESS"
        auth_detail = (
            f"Biometric success - {a.member or '?'} via {a.auth_type or 'Bio'}"
            f" on {a.date or '?'} (FPS {a.fps_id or '?'}, Error {a.error_code or '100'} Success)"
        )
    elif auths:
        a = auths[0]
        auth_status = "FAILED"
        auth_detail = (
            f"Authentication not successful - {a.member or '?'}: "
            f"Error {a.error_code} {a.error_desc} on {a.date or '?'}"
        )
    elif txn_bio:
        auth_status = "SUCCESS"
        auth_detail = "Transaction Avail. Type is Bio (no separate authentication row shown)"
    else:
        auth_status = "NONE"
        auth_detail = "No biometric authentication record for this month"

    # ---- Final verdict -------------------------------------------------
    if not parsed.found and member_count == 0 and not entitlement:
        verdict, label = "NOT_FOUND", "Not Found"
        summary = "No member/entitlement record found for this ration card number. Check the number (keep leading zero)."
    elif not has_transaction and not auth_success and not any_lifted and not auths:
        # Nothing availed/authenticated this month: the meaningful
        # verdict is No Transaction, even if the portal entitlement
        # columns are incomplete or zero (e.g. RC 011000250114).
        verdict, label = "NO_TRANSACTION", "No Transaction"
        summary = "Biometric authentication / lifting not done this month - ration not availed yet."
    elif missing_columns and (entitlement or member_count > 0):
        # Strict gate: all columns required by the applicable scheme
        # rule must be shown. Missing a required column => Not Done,
        # regardless of auth/lifting for present columns.
        verdict, label = "NOT_DONE", "Not Done"
        summary = (
            f"Not Done: {member_count} members, but portal entitlement does not show "
            f"the required {len(expected)} column(s) ({', '.join(expected)}). "
            f"Missing column(s): {', '.join(missing_columns)}. "
            "This card fails the column check."
        )
    elif auth_success and all_full and extra_columns:
        # The portal should show exactly the scheme's expected columns.
        # An extra entitled column means the shape is not the expected
        # one - do not call it a clean success.
        verdict, label = "MANUAL_CHECK", "Check Manually"
        summary = (
            f"Biometric succeeded and shown commodities fully lifted, but column shape "
            f"is not OK for {member_count} members ({scheme or 'scheme not shown'}): "
            f"expected exactly {', '.join(expected)}; portal also shows {', '.join(extra_columns)}. "
            "Verify entitlement/scheme type manually."
        )
    elif auth_success and all_full:
        verdict, label = "SUCCESS", "Biometric Success"
        lifted = ", ".join(
            f"{c['name']} {fmt_qty(c['availed'])}/{fmt_qty(c['entitled'])} kg"
            for c in entitled_checks
        )
        summary = f"Biometric succeeded and full entitlement lifted ({lifted})."
    elif auth_success and entitled_checks:
        verdict, label = "PARTIAL", "Partial"
        pending = ", ".join(
            f"{c['name']} ({fmt_qty(c['availed'])}/{fmt_qty(c['entitled'])} kg)"
            for c in entitled_checks
            if c["status"] != "FULL"
        )
        summary = f"Biometric succeeded, but commodity pending/short: {pending}."
    elif has_transaction and any_lifted and not auths:
        verdict, label = "MANUAL_CHECK", "Check Manually"
        summary = "Ration lifted shown, but no successful biometric authentication row - verify at FPS."
    elif auths and not auth_success:
        verdict, label = "FAILED", "Auth Failed"
        summary = "Biometric authentication failed / not successful this month."
    elif entitled_checks and all_full and not extra_columns:
        verdict, label = "SUCCESS", "Biometric Success"
        summary = "Full entitlement lifted."
    else:
        verdict, label = "MANUAL_CHECK", "Check Manually"
        summary = "Data incomplete - please verify on the portal."

    if missing_expected and verdict != "NOT_DONE":
        summary += (
            " Note: portal entitlement has no " + ", ".join(missing_expected)
            + " column for this household size."
        )
    if extra_entitled and verdict != "MANUAL_CHECK":
        summary += (
            " Note: portal also shows " + ", ".join(extra_entitled)
            + " entitlement beyond the " + str(member_count)
            + "-member rule - checked anyway."
        )
    elif extra_entitled and verdict == "MANUAL_CHECK":
        summary += " Extra column(s): " + ", ".join(extra_entitled) + "."

    if scheme == "AAY":
        household_rule = (
            f"{member_count} members, AAY scheme (>3): check Atta + SAAY Rice + FRice (3 confirmations)"
            if member_count > 3 else
            f"{member_count} members, AAY scheme (3 or fewer): check Atta + FRice (2 confirmations)"
        )
    elif _is_nph_scheme(scheme):
        household_rule = f"{member_count} members, NPHH/NPH scheme (any size): check Atta + FRice (2 confirmations)"
    elif member_count >= 7:
        household_rule = f"{member_count} members (7 or more): check Atta + FRice (2 confirmations)"
    else:
        household_rule = f"{member_count} members (fewer than 7): check Atta + PMF Rice + FRice (3 confirmations)"

    return {
        "rc_number": parsed.rc_number,
        "source": source,
        "district": parsed.district,
        "taluk": parsed.taluk,
        "fps_id": parsed.fps_id,
        "fps_status": parsed.fps_status,
        "scheme": scheme,
        "member_count": member_count,
        "members": [asdict(m) if not isinstance(m, dict) else m for m in (parsed.members or [])],
        "household_rule": household_rule,
        "expected_commodities": expected,
        "entitlement": {k: round(float(v), 3) for k, v in entitlement.items()},
        "availed": {k: round(float(v), 3) for k, v in availed.items()},
        "commodities": commodities,
        "missing_expected": missing_expected,
        "extra_entitled": extra_entitled,
        "present_columns": present_columns,
        "missing_columns": missing_columns,
        "extra_columns": extra_columns,
        "column_status": column_status,
        "column_ok": column_ok,
        "authentications": [
            asdict(a) if not isinstance(a, dict) else a for a in auths
        ],
        "transactions": [
            asdict(t) if not isinstance(t, dict) else t for t in (parsed.transactions or [])
        ],
        "auth_success": auth_success or txn_bio,
        "auth_status": auth_status,
        "auth_detail": auth_detail,
        "verdict": verdict,
        "verdict_label": label,
        "summary": summary,
    }
