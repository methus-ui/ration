"""Web UI for the Ration Card Biometric Cross-Check.

Run locally (on a machine where epos.jk.gov.in opens):

    python app.py            # http://localhost:5000

Modes:
  * manual - for each RC number the portal captcha image is shown and
             you type it in (always works, server-validated captcha).
  * text   - auto-submit a fixed captcha text (default 1234); works if
             the deployment does not strictly validate the captcha.
  * ocr    - auto-solve the captcha image with Tesseract (optional).
  * demo   - no network: shows the screenshot example + synthetic
             examples so the cross-check logic can be previewed.
"""

from __future__ import annotations

import base64
import csv
import io
import os
import secrets
import threading
import time
import uuid
import warnings
import zipfile

import requests
from flask import Flask, Response, jsonify, render_template, request

from ration_check.client import BROWSER_HEADERS, DEFAULT_URL, EposClient, EposError, human_delay, make_session
from ration_check.demo import demo_results
from ration_check.extract import extract_from_upload
from ration_check.logic import ParsedResult, evaluate
from ration_check.numbers import parse_rc_numbers
from ration_check.ocr import ocr_available, try_ocr
from ration_check.report import build_report_html, filter_rows
from ration_check.site_health import check_site_health

app = Flask(__name__)

# job_id -> {client, queue, index, results, mode, attempts}
JOBS: dict[str, dict] = {}


def _data_uri(challenge) -> str:
    b64 = base64.b64encode(challenge.image_bytes).decode()
    return f"data:{challenge.content_type};base64,{b64}"


def _random6() -> str:
    """Random 6-digit captcha text for blind/random attempts (the old
    4-char default could fail where any 6-digit code is accepted)."""
    return f"{secrets.randbelow(1_000_000):06d}"


def _placeholder(rc: str, verdict: str, label: str, summary: str, source="live") -> dict:
    result = evaluate(ParsedResult(rc_number=rc, found=False), source=source)
    # Blank the column-gate fields: a captcha failure is NOT a column
    # failure, and "0 members need Atta..." noise misleads the user.
    result.update(verdict=verdict, verdict_label=label, summary=summary,
                  column_status="", missing_columns=[], extra_columns=[],
                  expected_commodities=[])
    return result


def _close_client(client) -> None:
    """Release a real-browser window if this client's transport engaged it."""
    close = getattr(client, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def _register_job(mode: str, queue: list[str], source_rows: dict | None = None) -> str:
    job_id = uuid.uuid4().hex
    JOBS[job_id] = {
        "client": EposClient() if mode != "demo" else None,
        "queue": queue,
        "index": 0,
        "results": [],
        "mode": mode,
        "attempts": 0,
        "status": "queued",  # queued | running | done | error | manual
        "error": None,
        "source_rows": source_rows or {},
    }
    return job_id


def _batch_running() -> bool:
    return any(j.get("status") == "running" for j in JOBS.values())


def _run_job_thread(job_id: str, solver: str, captcha_text: str) -> None:
    """Background whole-queue check (text/ocr); frontend polls progress."""
    job = JOBS[job_id]
    job["status"] = "running"
    try:
        out = _run_auto(job, solver, captcha_text)
        if out.get("error"):
            job["status"] = "error"
            job["error"] = out["error"]
        else:
            job["status"] = "done"
    except Exception as exc:  # noqa: BLE001 - never strand the job in 'running'
        job["status"] = "error"
        job["error"] = f"{exc.__class__.__name__}: {exc}"
    finally:
        _close_client(job.get("client"))


def _job_payload(job: dict, job_id: str) -> dict:
    return {
        "job_id": job_id,
        "status": job.get("status", "queued"),
        "done": job.get("status") == "done",
        "error": job.get("error"),
        "total": len(job["queue"]),
        "done_count": len(job["results"]),
        "current_rc": job.get("current_rc"),
        "results": job["results"],
    }


def _advance(job: dict):
    """Move to the next RC: return dict with next captcha or done flag."""
    if job["index"] >= len(job["queue"]):
        _close_client(job.get("client"))
        return {"done": True, "results": job["results"]}
    rc = job["queue"][job["index"]]
    job["attempts"] = 0
    job["client"].open_form()
    challenge = job["client"].fetch_captcha()
    return {
        "done": False,
        "current_rc": rc,
        "index": job["index"],
        "total": len(job["queue"]),
        "captcha_image": _data_uri(challenge),
        "results": job["results"],
    }


def _run_auto(job: dict, solver: str, captcha_text: str) -> dict:
    """Server-side loop for auto modes over the whole queue.

    Strategy per card: "directpost" first (POST the live form from
    the browser context in a fresh session, bypassing the page's
    JS submit handler and the stored-captcha check -
    PC evidence: clicks never reach the server, page JS intercepts
    and blocks wrong captchas), then OCR the captcha screenshot
    via normal clicks.
    A failing card never aborts the batch: it becomes a
    MANUAL_CHECK placeholder and the next card continues (browser
    relaunched if it died).
    """
    client = job["client"]
    ocr_ok = ocr_available()  # once per batch, not per card/attempt
    for rc in job["queue"]:
        job["current_rc"] = rc
        done = None
        last_error = ""
        # Direct form POST first (bypasses page-JS submit blocking;
        # one fast submit per card). OCR next with several
        # fresh-image attempts (voting reader); without Tesseract,
        # direct twice then fail fast to MANUAL_CHECK.
        if solver == "ocr":
            strategies = ["directpost", "ocr", "ocr", "ocr"] if ocr_ok else ["directpost", "directpost"]
        elif solver == "text" and captcha_text and captcha_text != "1234":
            strategies = ["fixed", "directpost", "ocr", "ocr"] if ocr_ok else ["fixed", "directpost", "directpost"]
        else:
            strategies = ["directpost", "ocr", "ocr", "ocr"] if ocr_ok else ["directpost", "directpost"]
        for strat in strategies:
            try:
                client.open_form()
                if strat == "ocr":
                    challenge = client.fetch_captcha()
                    text = try_ocr(challenge.image_bytes) or ""
                    if not text:
                        last_error = "OCR could not read the captcha image"
                        continue
                elif strat == "fixed":
                    text = captcha_text
                else:  # random / blind: submit a random 6-digit code
                    text = _random6()
                mode = strat if strat in ("blind", "noajax", "nojs", "directpost") else "normal"
                status, parsed = client.submit(rc, text, mode=mode)
            except EposError as exc:
                last_error = str(exc)[:180]
                if "TargetClosed" in str(exc) or "browser has been closed" in str(exc):
                    try:
                        client.close()
                    except Exception:
                        pass
                continue
            if status in ("ok", "not_found"):
                done = evaluate(parsed, source="live")
                break
            last_error = f"captcha not accepted ({strat})"
        if done is None:
            done = _placeholder(
                rc, "MANUAL_CHECK", "Check Manually",
                f"Auto captcha could not be accepted ({last_error}). "
                "Re-run this card in Manual mode and type the captcha "
                "image, or install tesseract "
                "(sudo apt install tesseract-ocr) and use Auto OCR.",
            )
        job["results"].append(done)
        human_delay(0.6)
    job["index"] = len(job["queue"])
    return {"done": True, "results": job["results"]}


@app.errorhandler(EposError)
def _epos_error(exc):
    return jsonify(error=str(exc)), 502


def _app_build() -> str:
    """Short git commit of the running code (shown in the page footer so
    users can tell whether an update actually took effect)."""
    try:
        root = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(root, ".git", "HEAD"), encoding="utf-8") as fh:
            head = fh.read().strip()
        if head.startswith("ref:"):
            ref = head[4:].strip()
            try:
                with open(os.path.join(root, ".git", ref), encoding="utf-8") as fh:
                    return fh.read().strip()[:7] or "unknown"
            except OSError:
                packed = os.path.join(root, ".git", "packed-refs")
                with open(packed, encoding="utf-8") as fh:
                    for line in fh:
                        if line.rstrip().endswith(" " + ref):
                            return line.split()[0][:7]
                return "unknown"
        return head[:7] or "unknown"
    except Exception:
        return "unknown"


@app.get("/")
def index():
    return render_template("index.html", app_build=_app_build())


_PROBE_CACHE: dict = {"at": 0.0, "reachable": False, "detail": ""}


def _probe_hint(exc: Exception | None, detail: str) -> tuple[str, str]:
    """Classify a failed probe into (hint_key, user guidance).

    The hosted preview fails with an SSL EOF (its firewall drops the
    NIC connection), while a PC usually fails with a timeout because
    the NIC portal is slow — the guidance must differ, and on a PC it
    must NOT claim the user is in a preview.
    """
    text = f"{exc.__class__.__name__}: {exc}" if exc is not None else detail
    if any(m in text for m in ("SSLZeroReturnError", "connection has been closed (EOF)",
                               "EOF occurred in violation", "TLS/SSL connection has been closed",
                               "SSL_ERROR_SYSCALL", "SSLError", "curl: (35)")):
        return "blocked_or_hosted", (
            "This usually means the network running this app blocks NIC/government sites "
            "(hosted previews do this). If you are seeing this on the hosted preview, download "
            "the app and run it on your own PC (run.bat on Windows, ./run.sh on Linux). "
            "If you ARE on your own PC: try another network, or switch off VPN / antivirus "
            "HTTPS scanning, then press Retry check."
        )
    if "Timeout" in text or "timed out" in text.lower():
        return "slow_or_busy", (
            "The NIC portal did not respond within 15 seconds — it is often slow or busy, "
            "especially in daytime. This does not necessarily mean checking will fail: the "
            "checker itself waits up to 30 seconds per request. Try: open "
            "https://epos.jk.gov.in/SRC_Trans_Int in your browser tab — if it loads (even "
            "slowly), press Retry check and then Start. If the browser also times out, wait "
            "a few minutes and try again, or try another network."
        )
    if detail == "HTTP 404":
        return "not_found_path", (
            "This quick probe uses scripted HTTP, which NIC answers with 404 "
            "on this portal even though a real browser opens the same URL fine. "
            "That is expected — the actual checking automatically switches to a "
            "real Chromium browser (background) in that case. Press 🏥 Check NIC Site "
            "Health for the step-by-step proof (look for the 'Real browser' step), "
            "or just load 1 test number and press Start."
        )
    if detail.startswith("HTTP 5"):
        return "portal_server_error", (
            "The NIC portal itself returned a server error — it is likely busy/down right "
            "now. Wait a few minutes and press Retry check."
        )
    return "connection_failed", (
        "This machine could not connect to epos.jk.gov.in. Check your internet/DNS, and "
        "test the site in your browser: https://epos.jk.gov.in/SRC_Trans_Int — if the "
        "browser cannot open it either, try another network, then press Retry check."
    )


def _probe_epos(force: bool = False) -> dict:
    """Can THIS machine reach the NIC portal right now? (cached 60s)"""
    now = time.time()
    if not force and now - _PROBE_CACHE["at"] < 60 and _PROBE_CACHE["at"] > 0:
        return {k: _PROBE_CACHE[k] for k in ("reachable", "detail", "hint_key", "hint")}
    url = os.environ.get("EPOS_URL", DEFAULT_URL)
    reachable, detail, hint_key, hint = False, "", "", ""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            # Browser-like probe: homepage first (session cookie), then
            # the form URL — scripted requests without this got HTTP 404
            # where a real browser succeeds.
            session = make_session()
            session.headers.update(BROWSER_HEADERS)
            from urllib.parse import urlparse

            home = f"{urlparse(url).scheme}://{urlparse(url).netloc}/"
            try:
                session.get(home, timeout=10, verify=False)
            except Exception:
                pass
            resp = session.get(url, timeout=15, verify=False)
        # 404 means the server answered but this page path was not found —
        # that is NOT a working portal for our checker.
        reachable = resp.status_code < 500 and resp.status_code != 404
        detail = f"HTTP {resp.status_code}"
        resp.close()
        if not reachable:
            hint_key, hint = _probe_hint(None, detail)
    except Exception as exc:  # noqa: BLE001 - probe must never 500
        detail = exc.__class__.__name__
        hint_key, hint = _probe_hint(exc, detail)
    result = {"reachable": reachable, "detail": detail, "hint_key": hint_key, "hint": hint}
    _PROBE_CACHE.update(at=now, **result)
    return result


@app.get("/api/health")
def health():
    fresh = request.args.get("fresh") in ("1", "true", "yes")
    probe = _probe_epos(force=fresh)
    return jsonify(
        ok=True,
        app_build=_app_build(),
        ocr_available=ocr_available(),
        epos_url=os.environ.get("EPOS_URL", DEFAULT_URL),
        epos_reachable=probe["reachable"],
        epos_probe=probe["detail"],
        epos_hint_key=probe["hint_key"],
        epos_hint=probe["hint"],
    )


@app.get("/api/site-health")
def site_health():
    """Full step-by-step portal diagnostic behind the UI button."""
    return jsonify(check_site_health())


@app.get("/api/download.zip")
def download_zip():
    """Whole app as a ZIP, so the user can run it on their own PC."""
    root = os.path.dirname(os.path.abspath(__file__))
    skip_dirs = {".venv", ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".browser-profile"}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in skip_dirs)
            for filename in sorted(filenames):
                if (
                    filename == "ration-crosscheck.zip"
                    or filename.startswith("captcha_")
                    or filename == "results.csv"
                ):
                    continue
                full = os.path.join(dirpath, filename)
                zf.write(full, os.path.relpath(full, root))
    return Response(
        buf.getvalue(),
        mimetype="application/zip",
        headers={"Content-Disposition": "attachment; filename=ration-crosscheck.zip"},
    )


@app.post("/api/start")
def start():
    payload = request.get_json(silent=True) or {}
    numbers = payload.get("numbers") or []
    if isinstance(numbers, str):
        numbers = parse_rc_numbers(numbers)
    numbers = [str(n).strip() for n in numbers if str(n).strip()]
    mode = payload.get("mode", "manual")
    captcha_text = (payload.get("captcha_text") or "1234").strip() or "1234"

    if mode == "demo":
        rows = demo_results()
        wanted = set(numbers)
        picked = [r for r in rows if not wanted or r["rc_number"] in wanted] or rows
        job_id = _register_job("demo", [r["rc_number"] for r in picked])
        JOBS[job_id]["results"] = picked
        JOBS[job_id]["index"] = len(picked)
        JOBS[job_id]["status"] = "done"
        return jsonify(job_id=job_id, done=True, results=picked)

    if not numbers:
        return jsonify(error="Paste or upload at least one ration card number first."), 400

    if mode in ("text", "ocr", "random") and _batch_running():
        return jsonify(error="Another batch check is already running - wait for it to finish, then start yours."), 409

    job_id = _register_job(mode, numbers)
    job = JOBS[job_id]
    if mode in ("text", "ocr", "random"):
        # Whole-list runs happen in a background thread; the page polls
        # GET /api/jobs/<id> for progress (a 237-card list takes minutes).
        threading.Thread(
            target=_run_job_thread, args=(job_id, mode, captcha_text), daemon=True
        ).start()
        return jsonify(job_id=job_id, pending=True, status="running",
                       total=len(numbers), done_count=0, results=[])
    job["status"] = "manual"
    try:
        out = _advance(job)
        out["job_id"] = job_id
        return jsonify(out)
    except EposError as exc:
        return jsonify(error=str(exc), results=job["results"]), 502


@app.post("/api/upload")
def upload_file():
    """Whole-file flow: upload PDF/TXT/CSV -> extract RC numbers -> check.

    Form fields: file=<upload>, mode=manual|text|ocr|demo, captcha_text.
    manual/demo: extraction only - numbers are returned for the page to
    load into the manual step-by-step flow. text/ocr: extraction plus a
    background batch check; poll /api/jobs/<job_id>, then export the
    result file (CSV/XLSX) from that job.
    """
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return jsonify(error="Choose a file first (PDF index, .txt or .csv)."), 400
    mode = (request.form.get("mode") or "manual").strip()
    captcha_text = (request.form.get("captcha_text") or "1234").strip() or "1234"
    data = upload.read()
    extracted = extract_from_upload(upload.filename, data)
    numbers = extracted["numbers"]
    if not numbers:
        detail = " ".join(extracted["warnings"])
        return jsonify(error=f"No ration card numbers found in '{upload.filename}'. {detail}"), 400

    base = {
        "file_name": upload.filename,
        "count": len(numbers),
        "numbers": numbers,
        "method": extracted["method"],
        "warnings": extracted["warnings"],
        "with_names": len(extracted["source_rows"]),
    }
    if mode not in ("text", "ocr", "random"):
        return jsonify(extracted_only=True, **base)
    if _batch_running():
        return jsonify(error="Another batch check is already running - wait for it to finish, then upload again."), 409
    job_id = _register_job(mode, numbers, source_rows=extracted["source_rows"])
    threading.Thread(
        target=_run_job_thread, args=(job_id, mode, captcha_text), daemon=True
    ).start()
    return jsonify(extracted_only=False, pending=True, job_id=job_id,
                   status="running", total=len(numbers), **base)


@app.get("/api/jobs/<job_id>")
def job_status(job_id: str):
    job = JOBS.get(job_id)
    if job is None:
        return jsonify(error="Session expired - please start again."), 404
    return jsonify(_job_payload(job, job_id))


@app.post("/api/captcha")
def submit_captcha():
    payload = request.get_json(silent=True) or {}
    job = JOBS.get(payload.get("job_id", ""))
    if job is None:
        return jsonify(error="Session expired - please Start again."), 400
    rc = job["queue"][job["index"]]
    captcha_text = (payload.get("captcha_text") or "").strip()
    if not captcha_text:
        return jsonify(error="Type the captcha shown in the image first."), 400
    try:
        status, parsed = job["client"].submit(rc, captcha_text)
        if status == "captcha_failed":
            job["attempts"] += 1
            challenge = job["client"].fetch_captcha()
            return jsonify(
                status="captcha_failed", done=False, current_rc=rc,
                index=job["index"], total=len(job["queue"]),
                captcha_image=_data_uri(challenge), attempts=job["attempts"],
                message="Wrong captcha - type the fresh image shown now.",
                results=job["results"],
            )
        result = evaluate(parsed, source="live")
    except EposError as exc:
        return jsonify(error=str(exc), results=job["results"]), 502

    job["results"].append(result)
    job["index"] += 1
    human_delay(0.5)
    try:
        out = _advance(job)
    except EposError as exc:
        return jsonify(error=str(exc), results=job["results"], done=False), 502
    out.update(status=status, last_result=result)
    return jsonify(out)


@app.post("/api/skip")
def skip():
    payload = request.get_json(silent=True) or {}
    job = JOBS.get(payload.get("job_id", ""))
    if job is None:
        return jsonify(error="Session expired - please Start again."), 400
    rc = job["queue"][job["index"]]
    job["results"].append(_placeholder(
        rc, "MANUAL_CHECK", "Skipped", "Skipped by user - not checked."))
    job["index"] += 1
    try:
        return jsonify(_advance(job))
    except EposError as exc:
        return jsonify(error=str(exc), results=job["results"], done=False), 502


@app.post("/api/refresh")
def refresh():
    payload = request.get_json(silent=True) or {}
    job = JOBS.get(payload.get("job_id", ""))
    if job is None:
        return jsonify(error="Session expired - please Start again."), 400
    try:
        job["client"].open_form()
        challenge = job["client"].fetch_captcha()
    except EposError as exc:
        return jsonify(error=str(exc)), 502
    return jsonify(captcha_image=_data_uri(challenge),
                   current_rc=job["queue"][job["index"]])


def results_to_rows(rows: list[dict], source_rows: dict | None = None):
    """(header, data rows) for the result file; shared by CSV + Excel.

    source_rows (from an uploaded PDF index) adds S.No + Family Head
    columns so the result file ties back to the uploaded whole file.
    """
    commodities: list[str] = []
    for r in rows:
        for c in r.get("commodities", []):
            if c["name"] not in commodities:
                commodities.append(c["name"])
    header = ["RC Number"]
    if source_rows:
        header += ["File S.No", "Family Head (file)"]
    header += ["District", "Taluk", "FPS Id", "Scheme", "Members",
               "Member Names", "Expected Columns", "Column Check", "Missing Columns",
               "Extra Columns", "Auth Status", "Auth Detail", "Verdict", "Summary"]
    for name in commodities:
        header += [f"{name} Entitled (kg)", f"{name} Availed (kg)", f"{name} Status"]
    data = []
    for r in rows:
        src = (source_rows or {}).get(r.get("rc_number") or "", {})
        by_name = {c["name"]: c for c in r.get("commodities", [])}
        row = [r.get("rc_number") or ""]
        if source_rows:
            row += [src.get("s_no", ""), src.get("family_head", "")]
        row += [
            r.get("district") or "", r.get("taluk") or "", r.get("fps_id") or "",
            r.get("scheme") or "", r.get("member_count") or 0,
            "; ".join(m.get("name", "") for m in r.get("members", [])),
            "; ".join(r.get("expected_commodities", [])),
            r.get("column_status") or "", "; ".join(r.get("missing_columns", [])),
            "; ".join(r.get("extra_columns", [])),
            r.get("auth_status") or "", r.get("auth_detail") or "",
            r.get("verdict_label") or "", r.get("summary") or "",
        ]
        for name in commodities:
            c = by_name.get(name)
            row += [c.get("entitled") if c else "", c.get("availed") if c else "",
                    c.get("status") if c else ""]
        data.append(row)
    return header, data


def results_to_csv(rows: list[dict], source_rows: dict | None = None) -> str:
    header, data = results_to_rows(rows, source_rows)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    writer.writerows(data)
    return out.getvalue()


def results_to_xlsx(rows: list[dict], source_rows: dict | None = None) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    header, data = results_to_rows(rows, source_rows)
    wb = Workbook()
    ws = wb.active
    ws.title = "Cross-Check Results"
    ws.append(header)
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="7A4416")
    for row in data:
        ws.append(row)
    ws.freeze_panes = "A2"
    for idx, title in enumerate(header, 1):
        width = max(len(title) + 2, 12)
        for row in data[:200]:
            width = max(width, min(45, len(str(row[idx - 1])) + 2))
        ws.column_dimensions[get_column_letter(idx)].width = width
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _job_for_export():
    job = JOBS.get(request.args.get("job_id", ""))
    if job is None:
        return None, (jsonify(error="No results to export - run a check first."), 400)
    return job, None


def _export_filename(filt: str, ext: str) -> str:
    names = {"success": "done_cards", "pending": "pending_cards",
             "not_done": "not_done_cards", "no_transaction": "no_transaction_cards",
             "manual_check": "check_manually_cards", "failed": "auth_failed_cards",
             "not_found": "not_found_cards"}
    key = (filt or "all").strip().lower()
    if key not in names:
        return {"csv": "ration_crosscheck.csv", "xlsx": "ration_crosscheck.xlsx",
                "html": "ration_report.html"}[ext]
    return f"ration_{names[key]}.{ext}"


@app.get("/api/export.csv")
def export_csv():
    job, error = _job_for_export()
    if error:
        return error
    filt = request.args.get("filter", "all")
    return Response(
        results_to_csv(filter_rows(job["results"], filt),
                       job.get("source_rows") or None),
        mimetype="text/csv",
        headers={"Content-Disposition":
                 f"attachment; filename={_export_filename(filt, 'csv')}"},
    )


@app.get("/api/export.xlsx")
def export_xlsx():
    job, error = _job_for_export()
    if error:
        return error
    filt = request.args.get("filter", "all")
    return Response(
        results_to_xlsx(filter_rows(job["results"], filt),
                        job.get("source_rows") or None),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition":
                 f"attachment; filename={_export_filename(filt, 'xlsx')}"},
    )


@app.get("/api/export.html")
def export_html():
    job, error = _job_for_export()
    if error:
        return error
    filt = request.args.get("filter", "all")
    return Response(
        build_report_html(job["results"], filt),
        mimetype="text/html; charset=utf-8",
        headers={"Content-Disposition":
                 f"attachment; filename={_export_filename(filt, 'html')}"},
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    print(f"Ration Biometric Cross-Check running at http://localhost:{port}")
    app.run(host="0.0.0.0", port=port, threaded=True)
