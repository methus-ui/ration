"""Parse a SRC_Trans_Int result page into a ParsedResult.

The NIC portal markup is not under our control, so this parser is
header-driven rather than class-driven: it walks every table, looks at
its header row(s), and maps columns by header text. That keeps it
working when the portal changes colours/styles, and it copes with the
two-row header used by the Transaction Details table
(``Avail.Commodity`` spanning Atta / PMF Rice / FRice).
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup

from .logic import (
    AuthRecord,
    Member,
    ParsedResult,
    Transaction,
    normalize_commodity,
    parse_number,
)

CAPTCHA_ERROR_PHRASES = (
    "invalid captcha",
    "wrong captcha",
    "captcha is invalid",
    "enter correct captcha",
    "incorrect captcha",
    "please enter valid captcha",
    "captcha does not match",
    "captcha mismatch",
)

NOT_FOUND_PHRASES = (
    "no record found",
    "record not found",
    "no data found",
    "ration card not found",
    "invalid ration card",
    "no such ration card",
    "not available",
)


def _clean(text: str) -> str:
    return " ".join((text or "").split())


def _cell_text(cell) -> str:
    return _clean(cell.get_text(" ", strip=True))


def _safe_int(value, default=1) -> int:
    try:
        return int(str(value).strip().strip('"\''))
    except Exception:
        m = re.search(r"\d+", str(value or ""))
        return int(m.group()) if m else default


def _table_rows(table):
    """Return (header_rows, data_rows); each cell is (text, colspan)."""
    header_rows, data_rows = [], []
    for tr in table.find_all("tr"):
        cells = tr.find_all(["th", "td"], recursive=False)
        if not cells:
            continue
        parsed = [(_cell_text(c), _safe_int(c.get("colspan")), c.name) for c in cells]
        texts = [t for t, _, _ in parsed if t]
        if not texts:
            continue
        is_header = any(kind == "th" for _, _, kind in parsed)
        if is_header and not data_rows:
            header_rows.append(parsed)
        elif header_rows:
            # Expand colspan in data rows (rare) by repeating first value.
            expanded = []
            for text, span, _ in parsed:
                expanded.extend([text] + [""] * (span - 1))
            data_rows.append(expanded)
        # Rows before the header row (e.g. the District/Taluk banner row
        # spanning the Member Details table) are meta, not data: skip.
    return header_rows, data_rows


def _flatten_headers(header_rows) -> list[str]:
    """Combine 1-2 header rows into one label per data column.

    Handles the grouped header: row1 [..., 'Avail.Commodity'(colspan=3)],
    row2 ['Atta', 'PMF Rice', 'FRice'] -> [..., 'Atta', 'PMF Rice', 'FRice'].
    """
    if not header_rows:
        return []
    if len(header_rows) == 1:
        labels = []
        for text, span, _ in header_rows[0]:
            labels.extend([text] * span)
        return labels
    first, second = header_rows[0], header_rows[1]
    labels: list[str] = []
    second_idx = 0
    for text, span, _ in first:
        if span > 1 and second_idx < len(second):
            for _i in range(span):
                if second_idx < len(second):
                    labels.append(second[second_idx][0] or text)
                    second_idx += 1
                else:
                    labels.append(text)
        elif not text and second_idx < len(second):
            labels.append(second[second_idx][0])
            second_idx += 1
        else:
            labels.append(text)
    # Any leftover sub-headers (shouldn't happen) are appended.
    while second_idx < len(second):
        labels.append(second[second_idx][0])
        second_idx += 1
    return labels


def _index(headers, *needles) -> int | None:
    """Index of first header containing any needle (lowercase compare)."""
    lowered = [h.lower() for h in headers]
    for needle in needles:
        for i, h in enumerate(lowered):
            if needle in h:
                return i
    return None


def _get(row, idx, default=""):
    if idx is None or idx >= len(row):
        return default
    return row[idx].strip()


def _parse_members(headers, rows, result: ParsedResult):
    i_member = _index(headers, "member id")
    # plain "Member" column: header exactly 'member'
    i_name = next((i for i, h in enumerate(headers) if h.strip().lower() == "member"), None)
    if i_name is None:
        i_name = _index(headers, "member")
    for row in rows:
        if not any(row):
            continue
        result.members.append(
            Member(
                sl_no=_get(row, _index(headers, "sl.no", "slno", "s.no")),
                name=_get(row, i_name),
                member_id=_get(row, i_member),
                gender=_get(row, _index(headers, "gender")),
                status=_get(row, _index(headers, "status")),
                uid=_get(row, _index(headers, "uid")),
                verification_status=_get(row, _index(headers, "verification")),
            )
        )


def _parse_entitlement(headers, rows, result: ParsedResult):
    for row in rows:
        if not any(row):
            continue
        for idx, header in enumerate(headers):
            qty = parse_number(_get(row, idx))
            if qty is not None and header:
                result.entitlement[normalize_commodity(header)] = qty


def _parse_authentications(headers, rows, result: ParsedResult):
    for row in rows:
        if not any(row):
            continue
        result.authentications.append(
            AuthRecord(
                sl_no=_get(row, _index(headers, "sl.no", "slno")),
                fps_id=_get(row, _index(headers, "fps id", "fpsid")),
                auth_type=_get(row, _index(headers, "auth type")),
                member=_get(row, _index(headers, "member")),
                error_code=_get(row, _index(headers, "error code")),
                error_desc=_get(row, _index(headers, "error desc", "error des")),
                date=_get(row, _index(headers, "date")),
                total_auth=_get(row, _index(headers, "total auth")),
            )
        )


# Commodity sub-columns inside the transaction table.
_TXN_FIXED_HEADERS = (
    "sl.no", "slno", "member", "availed fps", "allotted month",
    "allotted year", "avail. date", "avail date", "avail.date",
    "avail. type", "avail type", "avail.type", "fps",
)


def _parse_transactions(headers, rows, result: ParsedResult):
    lowered = [h.lower() for h in headers]
    for row in rows:
        if not any(row):
            continue
        commodities = {}
        for idx, header in enumerate(lowered):
            if any(header.startswith(fixed) or header == fixed for fixed in _TXN_FIXED_HEADERS):
                continue
            if header in ("", "avail.commodity", "avail commodity"):
                continue
            qty = parse_number(_get(row, idx))
            if qty is not None:
                commodities[normalize_commodity(header)] = qty
        result.transactions.append(
            Transaction(
                sl_no=_get(row, _index(headers, "sl.no", "slno", "s.no")),
                member=_get(row, next((i for i, h in enumerate(headers) if h.strip().lower() == "member"), None)),
                availed_fps=_get(row, _index(headers, "availed fps")),
                allotted_month=_get(row, _index(headers, "allotted month")),
                allotted_year=_get(row, _index(headers, "allotted year")),
                avail_date=_get(row, _index(headers, "avail. date", "avail date")),
                avail_type=_get(row, _index(headers, "avail. type", "avail type")),
                commodities=commodities,
            )
        )


def _extract_meta(page_text: str, result: ParsedResult):
    patterns = {
        "district": r"District\s*:\s*([A-Za-z][A-Za-z .]*?)(?=\s+Taluk\b|$)",
        "taluk": r"Taluk\s*:\s*([A-Za-z][A-Za-z .]*?)(?=\s+FPS\s*Id\b|$)",
        "fps_id": r"FPS\s*Id\s*:\s*(\d+)",
        "fps_status": r"\(\s*Status\s*:\s*([A-Za-z]+)\s*\)",
        "scheme": r"Scheme\s*:\s*([A-Za-z0-9]+)",
    }
    for field_name, pattern in patterns.items():
        m = re.search(pattern, page_text, re.IGNORECASE)
        if m:
            setattr(result, field_name, m.group(1).strip(" :"))
    m = re.search(r"(?:Entitlement for RC|RC\s*No\.?|Ration Card(?:\s*No\.?)?)\s*:?\s*(\d{6,})", page_text, re.IGNORECASE)
    if m:
        result.rc_number = m.group(1)


def parse_result_html(html: str, rc_number_hint: str = "") -> ParsedResult:
    """Parse a successful (or failed) SRC_Trans_Int response page."""
    result = ParsedResult(rc_number=rc_number_hint or "")
    if not html:
        result.page_message = "Empty response from portal"
        return result

    soup = BeautifulSoup(html, "lxml") if _has_lxml() else BeautifulSoup(html, "html.parser")
    page_text = _clean(soup.get_text(" "))
    lowered_text = page_text.lower()

    result.captcha_error = any(p in lowered_text for p in CAPTCHA_ERROR_PHRASES)

    for table in soup.find_all("table"):
        header_rows, data_rows = _table_rows(table)
        if not header_rows or not data_rows:
            continue
        headers = _flatten_headers(header_rows)
        joined = " | ".join(h.lower() for h in headers)
        if "member id" in joined:
            _parse_members(headers, data_rows, result)
        elif "auth type" in joined and "error code" in joined:
            _parse_authentications(headers, data_rows, result)
        elif "availed fps" in joined or "allotted month" in joined:
            _parse_transactions(headers, data_rows, result)
        elif "(kg)" in joined or ("atta" in joined and "rice" in joined):
            _parse_entitlement(headers, data_rows, result)

    _extract_meta(page_text, result)
    if rc_number_hint and not result.rc_number:
        result.rc_number = rc_number_hint
    result.found = bool(result.members or result.entitlement or result.transactions)

    if result.captcha_error:
        # A captcha-error page bounces back to the form with no result tables.
        result.found = False
        result.page_message = "Invalid captcha - please enter the captcha shown in the image."
    elif not result.found:
        if any(p in lowered_text for p in NOT_FOUND_PHRASES):
            result.page_message = "No record found for this ration card number on the portal."
        elif "captcha" in lowered_text:
            result.captcha_error = True
            result.page_message = "Captcha not accepted - please try again with the fresh captcha image."
        else:
            result.page_message = "No member/entitlement details returned by the portal for this number."
    return result


def _has_lxml() -> bool:
    try:
        import lxml  # noqa: F401
        return True
    except Exception:
        return False
