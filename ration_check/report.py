"""Shop-friendly downloadable reports.

Filtered result lists (Done / Pending / Not Done / No Transaction ...)
for CSV/XLSX export, plus a standalone, nicely styled HTML report
that a Fair Price Shop user can open in any browser, print, or keep
with the monthly register. Member details sit in a tidy expandable
table inside each card - visible when needed, never messy.
"""

from __future__ import annotations

import html as _html
from datetime import datetime

# (filter key, display title, verdict, subtitle) - display order.
SECTIONS = [
    ("success", "Done", "SUCCESS", "Ration fully lifted this month"),
    ("pending", "Pending", "PARTIAL", "Biometric OK, but some commodity is pending / short"),
    ("not_done", "Not Done", "NOT_DONE", "Required column check failed"),
    ("no_transaction", "No Transaction", "NO_TRANSACTION", "Not availed yet this month"),
    ("manual_check", "Check Manually", "MANUAL_CHECK", "Please verify at FPS / on the portal"),
    ("failed", "Auth Failed", "FAILED", "Biometric authentication failed"),
    ("not_found", "Not Found", "NOT_FOUND", "No record for this RC number"),
]

FILTER_VERDICTS = {key: (verdict,) for key, _t, verdict, _s in SECTIONS}
FILTER_VERDICTS["all"] = None
VERDICT_TITLES = {verdict: title for _k, title, verdict, _s in SECTIONS}

_STATUS_LABELS = {
    "FULL": ("Full", "full"),
    "SHORT": ("Short", "short"),
    "MISSING": ("Not lifted", "missing"),
    "NOT_ENTITLED": ("No entitlement", "none"),
    "AVAILED_NO_ENTITLEMENT": ("Availed", "short"),
}


def filter_rows(rows: list[dict], filt: str = "all") -> list[dict]:
    """Rows for one status group ('success', 'pending', 'not_done',
    'no_transaction', 'manual_check', 'failed', 'not_found', 'all')."""
    key = (filt or "all").strip().lower()
    verdicts = FILTER_VERDICTS.get(key)
    if verdicts is None:  # 'all' or unknown -> everything
        return list(rows or [])
    return [r for r in (rows or [])
            if (r.get("verdict") or "MANUAL_CHECK") in verdicts]


VALID_VERDICTS = set(VERDICT_TITLES)


def apply_overrides(rows: list[dict], overrides: dict | None) -> list[dict]:
    """Shop-corrected verdicts: {rc_number: verdict} wins permanently.

    Used for downloads/report generation so a manually corrected
    card (e.g. No Transaction -> Done) is exported under its
    corrected status, with a note in the summary.
    """
    if not overrides:
        return list(rows or [])
    out = []
    for r in rows or []:
        v = overrides.get(r.get("rc_number") or "")
        if v in VALID_VERDICTS:
            r2 = dict(r)
            r2["verdict"] = v
            r2["verdict_label"] = VERDICT_TITLES[v]
            r2["summary"] = (r2.get("summary") or "") + " (Status changed manually by shop.)"
            r2["manual_override"] = True
            out.append(r2)
        else:
            out.append(r)
    return out


def _esc(value) -> str:
    return _html.escape("" if value is None else str(value), quote=True)


def _fmt(value) -> str:
    if value is None:
        return "-"
    try:
        return "%g" % float(value)
    except (TypeError, ValueError):
        return str(value)


def _pct(commodity: dict):
    try:
        entitled = float(commodity.get("entitled"))
        availed = float(commodity.get("availed") or 0)
    except (TypeError, ValueError):
        return None
    if entitled <= 0:
        return None
    return max(0, min(100, round(availed / entitled * 100)))


def _card_html(row: dict) -> str:
    verdict = row.get("verdict") or "MANUAL_CHECK"
    title = row.get("verdict_label") or VERDICT_TITLES.get(verdict, verdict)
    meta = " · ".join(str(x) for x in [
        row.get("district"), row.get("taluk"),
        f"FPS {row['fps_id']}" if row.get("fps_id") else "",
        row.get("scheme"),
        f"{row.get('member_count') or 0} member(s)",
    ] if x)
    comm_rows = []
    for c in row.get("commodities") or []:
        status = c.get("status") or ""
        label, cls = _STATUS_LABELS.get(status, (status, "none"))
        pct = _pct(c)
        bar = (f'<div class="bar"><i style="width:{pct}%"></i></div>'
               f'<span class="pct">{pct}%</span>') if pct is not None else ""
        comm_rows.append(
            f"<tr><td>{_esc(c.get('name'))}</td>"
            f"<td class='num'>{_fmt(c.get('entitled'))}</td>"
            f"<td class='num'>{_fmt(c.get('availed'))}{bar}</td>"
            f"<td class='st-{cls}'>{_esc(label)}</td></tr>")
    comm_table = (
        "<table><thead><tr><th>Commodity</th><th class='num'>Entitled (kg)</th>"
        "<th class='num'>Availed (kg)</th><th>Status</th></tr></thead>"
        f"<tbody>{''.join(comm_rows)}</tbody></table>") if comm_rows else ""
    members = row.get("members") or []
    member_rows = []
    for i, m in enumerate(members, 1):
        if isinstance(m, dict):
            name = m.get("name") or ""
            mid = m.get("member_id") or ""
            gender = m.get("gender") or ""
            aadhaar = m.get("verification_status") or m.get("uid") or ""
            status = m.get("status") or ""
        else:
            name, mid, gender, aadhaar, status = str(m), "", "", "", ""
        member_rows.append(
            f"<tr><td>{i}</td><td>{_esc(name)}</td><td>{_esc(mid)}</td>"
            f"<td>{_esc(gender)}</td><td>{_esc(aadhaar)}</td>"
            f"<td>{_esc(status)}</td></tr>")
    member_block = ""
    if members:
        member_block = (
            f"<details><summary>Members ({len(members)}) — tap to view</summary>"
            "<table class='members'><thead><tr><th>#</th><th>Name</th>"
            "<th>Member ID</th><th>Gender</th><th>Aadhaar</th><th>Status</th>"
            "</tr></thead>"
            f"<tbody>{''.join(member_rows)}</tbody></table></details>")
    opts = "".join(
        f'<option value="{v}"{" selected" if v == verdict else ""}>{_esc(t)}</option>'
        for _k, t, v, _s in SECTIONS)
    editor = (f'<label class="edit-status">Change status '
              f'<select class="verdict-editor" data-rc="{_esc(row.get("rc_number"))}">'
              f"{opts}</select></label>")
    rule = row.get("household_rule") or ""
    return f"""<article class="card">
      <div class="card-head"><span class="rc">{_esc(row.get('rc_number'))}</span>
        <span class="pill v-{verdict.lower()}">{_esc(title)}</span>{editor}</div>
      <p class="meta">{_esc(meta)}</p>
      <p class="summary"><strong>{_esc(row.get('summary'))}</strong></p>
      <p class="auth">{_esc(row.get('auth_detail'))}</p>
      {f'<p class="rule">{_esc(rule)}</p>' if rule else ''}
      {comm_table}
      {member_block}
    </article>"""


_CSS = """
body{margin:0;background:#edf1f4;color:#101c26;font-family:system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif}
.wrap{max-width:1000px;margin:0 auto;padding:20px 16px 40px}
h1{font-size:1.45rem;margin:6px 0 4px}
.sub{color:#5b6b7a;margin:0 0 16px;font-size:.95rem}
.toc{display:flex;flex-wrap:wrap;gap:9px;margin:14px 0 22px}
.toc a{text-decoration:none;font-weight:700;font-size:.9rem;padding:9px 14px;border-radius:10px;border:1px solid #dde4ea;background:#fff;color:#101c26}
.toc a b{font-size:1.1rem;margin-left:5px}
.toc .s-success{border-left:6px solid #15803d}.toc .s-pending{border-left:6px solid #b45309}
.toc .s-not_done{border-left:6px solid #9d174d}.toc .s-no_transaction{border-left:6px solid #c2410c}
.toc .s-manual_check{border-left:6px solid #b45309}.toc .s-failed{border-left:6px solid #b3261e}
.toc .s-not_found{border-left:6px solid #64748b}
section{margin-bottom:30px}
section>h2{font-size:1.25rem;margin:0 0 2px}
section>.sec-sub{color:#5b6b7a;margin:0 0 14px;font-size:.92rem}
.sec-success{border-left:6px solid #15803d;padding-left:12px}
.sec-pending,.sec-manual_check{border-left:6px solid #b45309;padding-left:12px}
.sec-not_done{border-left:6px solid #9d174d;padding-left:12px}
.sec-no_transaction{border-left:6px solid #c2410c;padding-left:12px}
.sec-failed{border-left:6px solid #b3261e;padding-left:12px}
.sec-not_found{border-left:6px solid #64748b;padding-left:12px}
.card{background:#fff;border:1px solid #dde4ea;border-radius:12px;padding:15px 17px;margin-bottom:13px;box-shadow:0 1px 3px rgba(16,28,38,.07)}
.card-head{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.rc{font-weight:800;font-size:1.08rem;letter-spacing:.8px;font-family:ui-monospace,Consolas,monospace}
.pill{margin-left:auto;font-weight:800;font-size:.78rem;padding:4px 12px;border-radius:99px;color:#fff;background:#64748b}
.pill.v-success{background:#15803d}.pill.v-partial,.pill.v-manual_check{background:#b45309}
.pill.v-not_done{background:#9d174d}.pill.v-no_transaction{background:#c2410c}.pill.v-failed{background:#b3261e}
.meta{color:#5b6b7a;font-size:.88rem;margin:4px 0 8px}
.summary{margin:0 0 6px}
.auth{color:#41546a;font-size:.9rem;margin:0 0 6px}
.rule{color:#5b6b7a;font-size:.85rem;font-style:italic;margin:0 0 8px}
table{border-collapse:collapse;width:100%;font-size:.92rem;margin:8px 0 6px}
th{background:#04402f;color:#fff;text-align:left;padding:7px 10px;font-size:.82rem}
td{border-bottom:1px solid #e8edf1;padding:6px 10px}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.bar{height:6px;background:#e6ecef;border-radius:99px;margin-top:4px;min-width:90px}
.bar i{display:block;height:100%;background:#15803d;border-radius:99px}
.pct{font-size:.75rem;color:#5b6b7a}
.st-full{color:#15803d;font-weight:700}.st-short{color:#b45309;font-weight:700}
.st-missing{color:#b3261e;font-weight:700}.st-none{color:#5b6b7a}
details summary{cursor:pointer;color:#065f46;font-weight:700;font-size:.92rem;padding:6px 0}
.members td,.members th{font-size:.88rem}
.empty{color:#5b6b7a;background:#fff;border:1px dashed #c4ced6;border-radius:12px;padding:16px}
.edit-status{font-size:.82rem;color:#5b6b7a;display:flex;gap:6px;align-items:center;font-weight:600}
.verdict-editor{font:inherit;font-size:.85rem;padding:6px 8px;border:1px solid #c4ced6;border-radius:8px;background:#fff;color:#101c26}
@media print{body{background:#fff}.card{break-inside:avoid;box-shadow:none}.edit-status{display:none}}
@media (max-width:620px){.wrap{padding:14px 10px 30px}.pill{margin-left:0}table{font-size:.86rem}}
"""



_REPORT_SCRIPT = """
<script>
(function () {
  var KEY = "fps-epos-register:report-verdict-overrides:v1";
  function load() { try { return JSON.parse(localStorage.getItem(KEY) || "{}"); } catch (e) { return {}; } }
  function save(m) { try { localStorage.setItem(KEY, JSON.stringify(m)); } catch (e) {} }
  var saved = load();
  document.querySelectorAll(".verdict-editor").forEach(function (sel) {
    var rc = sel.getAttribute("data-rc");
    function apply(v) {
      var card = sel.closest(".card");
      if (!card) return;
      var pill = card.querySelector(".pill");
      if (pill) {
        pill.textContent = sel.options[sel.selectedIndex].textContent;
        pill.className = "pill v-" + v.toLowerCase();
      }
    }
    if (rc && saved[rc]) { sel.value = saved[rc]; apply(saved[rc]); }
    sel.addEventListener("change", function () {
      if (rc) { saved[rc] = sel.value; save(saved); }
      apply(sel.value);
    });
  });
})();
</script>
"""

def build_report_html(rows: list[dict], filt: str = "all",
                      generated_at: str | None = None) -> str:
    """Standalone grouped HTML report (Done / Pending / Not Done ...)."""
    key = (filt or "all").strip().lower()
    selected = [s for s in SECTIONS if key == "all" or s[0] == key]
    if not selected:  # unknown filter -> full report
        selected = list(SECTIONS)
        key = "all"
    filtered = filter_rows(rows, key)
    when = generated_at or datetime.now().strftime("%d-%m-%Y %I:%M %p")
    filter_note = ""
    if key != "all":
        title = next(t for k, t, _v, _s in SECTIONS if k == key)
        filter_note = f" — {title} cards only"
    toc = []
    sections_html = []
    for sec_key, title, verdict, subtitle in selected:
        sec_rows = [r for r in filtered
                    if (r.get("verdict") or "MANUAL_CHECK") == verdict]
        toc.append(f'<a class="s-{sec_key}" href="#sec-{sec_key}">'
                   f"{_esc(title)}<b>{len(sec_rows)}</b></a>")
        cards = "".join(_card_html(r) for r in sec_rows) or \
            '<p class="empty">No cards in this list.</p>'
        sections_html.append(
            f'<section id="sec-{sec_key}"><h2 class="sec-{sec_key}">'
            f"{_esc(title)} ({len(sec_rows)})</h2>"
            f'<p class="sec-sub">{_esc(subtitle)}</p>{cards}</section>')
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Biometric Cross-Check Report — Fair Price Shop</title>
<style>{_CSS}</style>
</head>
<body>
<div class="wrap">
  <h1>Fair Price Shop — Biometric Cross-Check Report</h1>
  <p class="sub">J&amp;K ePOS (SRC_Trans_Int) · Generated {when} ·
    Total cards: {len(filtered)}{filter_note}<br>Shop tip: use <b>Change status</b> on any card to correct it (for example No Transaction to Done). Your change is saved in this browser and stays when you reopen this file.</p>
  <nav class="toc">{''.join(toc)}</nav>
  {''.join(sections_html)}
  <p class="sub">This is a local helper report. Please match with the portal
    record before any final decision.</p>
</div>
</body>
</html>
"""
    return page.replace("</body>", _REPORT_SCRIPT + "\n</body>", 1)
