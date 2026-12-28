"""Filtered downloads + grouped HTML report (shop-friendly lists)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import JOBS, app
from ration_check.report import build_report_html, filter_rows


def _row(rc, verdict, label, members=None, commodities=None):
    return {
        "rc_number": rc, "verdict": verdict, "verdict_label": label,
        "district": "Budgam", "taluk": "Magam B", "fps_id": "100201300032",
        "scheme": "PHH", "member_count": len(members or []),
        "summary": "summary text", "auth_detail": "Biometric success - X via Bio",
        "household_rule": "3 members (fewer than 7): check Atta + PMF Rice + FRice",
        "members": members or [],
        "commodities": commodities or [
            {"name": "Atta", "entitled": 0.75, "availed": 0.75, "status": "FULL"},
            {"name": "FRice", "entitled": 14.25, "availed": 14.25, "status": "FULL"}],
    }


ROWS = [
    _row("011000250001", "SUCCESS", "Biometric Success", members=[
        {"name": "Ghulam <b>Test</b>", "member_id": "01100025000101",
         "gender": "Male", "verification_status": "XXXX-XXXX-0001",
         "status": "Active"}]),
    _row("011000250002", "PARTIAL", "Partial", commodities=[
        {"name": "Atta", "entitled": 1.25, "availed": 1.25, "status": "FULL"},
        {"name": "PMF Rice", "entitled": 16.5, "availed": 0.0, "status": "MISSING"}]),
    _row("011000250003", "NOT_DONE", "Not Done"),
    _row("011000250004", "NO_TRANSACTION", "No Transaction", commodities=[]),
]


def test_filter_rows_by_status():
    assert [r["rc_number"] for r in filter_rows(ROWS, "success")] == ["011000250001"]
    assert [r["rc_number"] for r in filter_rows(ROWS, "pending")] == ["011000250002"]
    assert [r["rc_number"] for r in filter_rows(ROWS, "not_done")] == ["011000250003"]
    assert [r["rc_number"] for r in filter_rows(ROWS, "no_transaction")] == ["011000250004"]
    assert len(filter_rows(ROWS, "all")) == 4
    assert len(filter_rows(ROWS, "unknown-thing")) == 4


def test_html_report_grouped_with_members_and_escaped():
    page = build_report_html(ROWS, "all", generated_at="26-12-2026 09:00 PM")
    assert "Done (1)" in page and "Pending (1)" in page
    assert "Not Done (1)" in page and "No Transaction (1)" in page
    assert "011000250001" in page and "Ghulam" in page
    assert "<b>Test</b>" not in page  # member name is escaped
    assert "&lt;b&gt;Test&lt;/b&gt;" in page
    assert "Members (1)" in page and "XXXX-XXXX-0001" in page
    assert 'width:100%' in page  # commodity progress bar


def test_html_report_filtered_only_pending():
    page = build_report_html(ROWS, "pending", generated_at="x")
    assert "011000250002" in page
    assert "011000250001" not in page
    assert "Pending cards only" in page


def test_export_endpoints_filter_and_html():
    JOBS["report-job"] = {"results": ROWS, "source_rows": {}}
    client = app.test_client()
    resp = client.get("/api/export.html?job_id=report-job&filter=pending")
    assert resp.status_code == 200
    assert "text/html" in resp.content_type
    assert "pending_cards.html" in resp.headers["Content-Disposition"]
    body = resp.get_data(as_text=True)
    assert "011000250002" in body and "011000250001" not in body
    resp = client.get("/api/export.csv?job_id=report-job&filter=no_transaction")
    assert resp.status_code == 200
    assert "no_transaction_cards.csv" in resp.headers["Content-Disposition"]
    text = resp.get_data(as_text=True)
    assert "011000250004" in text and "011000250001" not in text


def test_apply_overrides_changes_verdict_permanently():
    from ration_check.report import apply_overrides

    rows = apply_overrides(ROWS, {"011000250004": "SUCCESS",
                                   "011000250002": "BOGUS"})
    by_rc = {r["rc_number"]: r for r in rows}
    assert by_rc["011000250004"]["verdict"] == "SUCCESS"
    assert by_rc["011000250004"]["manual_override"] is True
    assert "manually by shop" in by_rc["011000250004"]["summary"]
    assert by_rc["011000250002"]["verdict"] == "PARTIAL"  # bogus ignored
    # Filtered downloads now see the corrected card under Done.
    assert "011000250004" in [r["rc_number"] for r in filter_rows(rows, "success")]


def test_html_report_has_persistent_status_editor():
    page = build_report_html(ROWS, "all", generated_at="x")
    assert "verdict-editor" in page and "Change status" in page
    assert "report-verdict-overrides" in page  # localStorage key
    assert "localStorage.setItem" in page
