"""Whole-file upload -> extract -> result-file pipeline tests (no network)."""
import io
import os
import sys
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import app, results_to_csv, results_to_xlsx
from ration_check.extract import extract_from_upload, numbers_from_text
from ration_check.logic import evaluate
from ration_check.parser import parse_result_html


def _sample_rows():
    path = os.path.join(os.path.dirname(__file__), "fixtures", "sample_result.html")
    with open(path, encoding="utf-8") as fh:
        return [evaluate(parse_result_html(fh.read()), source="live")]


def test_extract_txt_numbers_only():
    out = extract_from_upload("list.txt", b"011000250075\n011000250076\n011000250075\n")
    assert out["numbers"] == ["011000250075", "011000250076"]
    assert out["method"] == "text-numbers"


def test_extract_csv_rc_column():
    data = b"S.No,Ration Card No.,Family Head\n1,011000250075,ABDUL RASHID MIR\n2,011000250076,BASHIR AHMAD DAR\n"
    out = extract_from_upload("index.csv", data)
    assert out["numbers"] == ["011000250075", "011000250076"]
    assert out["method"] == "csv-column"


def test_extract_index_rows_from_text():
    text = "1 011000250075 ABDUL RASHID MIR\n2 011000250076 GHULAM MOHAMMAD GANIE\n"
    out = numbers_from_text(text)
    assert out["numbers"] == ["011000250075", "011000250076"]
    assert out["source_rows"]["011000250075"]["family_head"] == "ABDUL RASHID MIR"


def test_result_csv_includes_file_columns():
    rows = _sample_rows()
    source = {"011000250386": {"s_no": 7, "family_head": "ABDUL WAHEED BHAT", "pdf_page": 1}}
    csv_text = results_to_csv(rows, source)
    header = csv_text.splitlines()[0]
    assert "File S.No" in header and "Family Head (file)" in header
    assert "ABDUL WAHEED BHAT" in csv_text


def test_result_xlsx_bytes():
    data = results_to_xlsx(_sample_rows())
    assert data[:2] == b"PK"  # zip container
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert "xl/workbook.xml" in zf.namelist()


def test_upload_endpoint_manual_extract_only():
    client = app.test_client()
    resp = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"011000250075\n011000250076\n"), "list.txt"),
              "mode": "manual"},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["extracted_only"] is True
    assert body["count"] == 2
    assert body["numbers"] == ["011000250075", "011000250076"]


def test_upload_endpoint_no_numbers_is_400():
    client = app.test_client()
    resp = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"no numbers here"), "empty.txt"), "mode": "manual"},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400
    assert "No ration card numbers found" in resp.get_json()["error"]


def test_job_status_unknown_is_404():
    client = app.test_client()
    assert client.get("/api/jobs/does-not-exist").status_code == 404


def test_health_reports_probe_hint(monkeypatch):
    import app as app_module

    monkeypatch.setattr(
        app_module, "_probe_epos",
        lambda force=False: {"reachable": False, "detail": "ConnectTimeout",
                             "hint_key": "slow_or_busy", "hint": "portal slow, retry"},
    )
    body = app_module.app.test_client().get("/api/health?fresh=1").get_json()
    assert body["epos_reachable"] is False
    assert body["epos_probe"] == "ConnectTimeout"
    assert body["epos_hint_key"] == "slow_or_busy"
    assert "slow" in body["epos_hint"]


def test_probe_hint_classifies_404():
    import app as app_module

    key, hint = app_module._probe_hint(None, "HTTP 404")
    assert key == "not_found_path"
    assert "browser" in hint.lower()


def test_probe_hint_classifies_timeout():
    import app as app_module

    key, hint = app_module._probe_hint(_TimeoutLike(), "ConnectTimeout")
    assert key == "slow_or_busy"


class _TimeoutLike(Exception):
    pass


def test_job_export_xlsx_endpoint():
    import app as app_module

    app_module.JOBS["export-test"] = {"results": _sample_rows(), "source_rows": {}}
    client = app.test_client()
    resp = client.get("/api/export.xlsx?job_id=export-test")
    assert resp.status_code == 200
    assert resp.data[:2] == b"PK"
