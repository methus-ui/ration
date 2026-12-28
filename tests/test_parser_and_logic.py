"""Offline tests: screenshot fixture parsing + cross-check rules."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ration_check.client import discover_form
from ration_check.logic import (
    AuthRecord, Member, ParsedResult, Transaction, evaluate, expected_commodities,
)
from ration_check.parser import parse_result_html

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def _load(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as fh:
        return fh.read()


# ---------------------------------------------------------------- parser
def test_parse_screenshot_page():
    parsed = parse_result_html(_load("sample_result.html"), rc_number_hint="011000250386")
    assert parsed.found
    assert parsed.rc_number == "011000250386"
    assert parsed.district == "Budgam"
    assert parsed.taluk == "Magam B"
    assert parsed.fps_id == "100201300032"
    assert parsed.fps_status == "online"
    assert parsed.scheme == "PHH"

    assert [m.name for m in parsed.members] == [
        "Kulsuma Jan", "Raziya Jan", "Abdul Waheed Bhat",
    ]
    assert parsed.members[0].member_id == "01100025038604"
    assert parsed.members[1].verification_status == "Not Verified"

    assert parsed.entitlement == {"Atta": 0.75, "PMF Rice": 10.0, "FRice": 14.25}

    assert len(parsed.authentications) == 1
    auth = parsed.authentications[0]
    assert auth.error_code == "100" and auth.error_desc == "Success"
    assert auth.member == "Abdul Waheed Bhat" and auth.auth_type == "Fusion"

    assert len(parsed.transactions) == 1
    txn = parsed.transactions[0]
    assert txn.member == "Abdul Waheed Bhat"
    assert txn.avail_type == "Bio"
    assert txn.commodities == {"Atta": 0.75, "PMF Rice": 10.0, "FRice": 14.25}


def test_captcha_error_page():
    html = "<html><body>Invalid Captcha. Please enter correct captcha.</body></html>"
    parsed = parse_result_html(html, rc_number_hint="011000250386")
    assert parsed.captcha_error
    assert not parsed.found


# ------------------------------------------------------------------ rules
def test_member_count_rule():
    assert expected_commodities(3) == ["Atta", "PMF Rice", "FRice"]
    assert expected_commodities(6) == ["Atta", "PMF Rice", "FRice"]
    # Exactly 7 falls in the 2-column bracket (user correction,
    # card 011000247016: completed 7-member card shows Atta + FRice).
    assert expected_commodities(7) == ["Atta", "FRice"]
    assert expected_commodities(8) == ["Atta", "FRice"]


def test_screenshot_card_is_success():
    parsed = parse_result_html(_load("sample_result.html"))
    verdict = evaluate(parsed)
    assert verdict["member_count"] == 3
    assert verdict["expected_commodities"] == ["Atta", "PMF Rice", "FRice"]
    assert verdict["auth_success"] is True
    assert verdict["auth_status"] == "SUCCESS"
    assert verdict["verdict"] == "SUCCESS"
    assert {c["name"]: c["status"] for c in verdict["commodities"]} == {
        "Atta": "FULL", "PMF Rice": "FULL", "FRice": "FULL",
    }


def _many_members(n):
    return [Member(str(i + 1), f"Member {i+1}", f"M{i+1}", "Male", "Active", "seeded", "XXXX-XXXX-0001")
            for i in range(n)]


def test_over_seven_members_checks_two_columns():
    parsed = ParsedResult(
        rc_number="011000250092", found=True, members=_many_members(8),
        entitlement={"Atta": 2.0, "FRice": 38.0},
        authentications=[AuthRecord("1", "100201300032", "Bio", "Member 1", "100", "Success", "18-12-2026", "1")],
        transactions=[Transaction("1", "Member 1", "100201300032", "December", "2026",
                                  "18-12-2026", "Bio", {"Atta": 2.0, "FRice": 38.0})],
    )
    verdict = evaluate(parsed)
    assert verdict["expected_commodities"] == ["Atta", "FRice"]
    assert verdict["verdict"] == "SUCCESS"


def test_partial_when_one_commodity_missing():
    parsed = ParsedResult(
        rc_number="011000250107", found=True, members=_many_members(5),
        entitlement={"Atta": 1.25, "PMF Rice": 16.5, "FRice": 23.75},
        authentications=[AuthRecord("1", "F1", "Bio", "Member 1", "100", "Success", "20-12-2026", "1")],
        transactions=[Transaction("1", "Member 1", "F1", "December", "2026",
                                  "20-12-2026", "Bio", {"Atta": 1.25, "FRice": 23.75})],
    )
    verdict = evaluate(parsed)
    assert verdict["verdict"] == "PARTIAL"
    pmf = next(c for c in verdict["commodities"] if c["name"] == "PMF Rice")
    assert pmf["status"] == "MISSING" and pmf["shortfall"] == 16.5
    assert "PMF Rice" in verdict["summary"]


def test_no_transaction_and_auth_failed():
    base = dict(rc_number="011000250001", found=True, members=_many_members(4),
                entitlement={"Atta": 1.0, "PMF Rice": 8.0, "FRice": 19.0})
    pending = evaluate(ParsedResult(**base))
    assert pending["verdict"] == "NO_TRANSACTION"
    assert pending["auth_status"] == "NONE"

    failed = evaluate(ParsedResult(
        authentications=[AuthRecord("1", "F1", "Bio", "Member 1", "102", "Fingerprint mismatch", "01-12-2026", "1")],
        **base,
    ))
    assert failed["verdict"] == "FAILED"
    assert failed["auth_success"] is False


def test_short_quantity_is_partial():
    parsed = ParsedResult(
        rc_number="011000250002", found=True, members=_many_members(3),
        entitlement={"Atta": 0.75, "PMF Rice": 10.0, "FRice": 14.25},
        authentications=[AuthRecord("1", "F1", "Bio", "Member 1", "100", "Success", "19-12-2026", "1")],
        transactions=[Transaction("1", "Member 1", "F1", "December", "2026",
                                  "19-12-2026", "Bio", {"Atta": 0.75, "PMF Rice": 4.0, "FRice": 14.25})],
    )
    verdict = evaluate(parsed)
    pmf = next(c for c in verdict["commodities"] if c["name"] == "PMF Rice")
    assert pmf["status"] == "SHORT"
    assert verdict["verdict"] == "PARTIAL"


def test_not_done_when_le7_missing_a_column():
    # 4 members (<7) but portal shows only Atta + PMF Rice (no FRice):
    # strict gate -> NOT DONE even though auth succeeded and both shown
    # commodities were fully lifted.
    parsed = ParsedResult(
        rc_number="011000250999", found=True, members=_many_members(4),
        entitlement={"Atta": 1.0, "PMF Rice": 13.0},
        authentications=[AuthRecord("1", "F1", "Bio", "Member 1", "100", "Success", "21-12-2026", "1")],
        transactions=[Transaction("1", "Member 1", "F1", "December", "2026",
                                  "21-12-2026", "Bio", {"Atta": 1.0, "PMF Rice": 13.0})],
    )
    verdict = evaluate(parsed)
    assert verdict["verdict"] == "NOT_DONE"
    assert verdict["column_status"] == "MISSING"
    assert verdict["column_ok"] is False
    assert verdict["missing_columns"] == ["FRice"]
    assert "Not Done" in verdict["summary"]


def test_over7_with_extra_column_is_not_a_clean_success():
    # 8 members (>7) must show exactly Atta + FRice. Showing PMF Rice
    # too means the shape is not OK -> Check Manually, not SUCCESS.
    parsed = ParsedResult(
        rc_number="011000250092", found=True, members=_many_members(8),
        entitlement={"Atta": 2.0, "PMF Rice": 20.0, "FRice": 38.0},
        authentications=[AuthRecord("1", "F1", "Bio", "Member 1", "100", "Success", "18-12-2026", "1")],
        transactions=[Transaction("1", "Member 1", "F1", "December", "2026",
                                  "18-12-2026", "Bio", {"Atta": 2.0, "PMF Rice": 20.0, "FRice": 38.0})],
    )
    verdict = evaluate(parsed)
    assert verdict["verdict"] == "MANUAL_CHECK"
    assert verdict["column_status"] == "EXTRA"
    assert verdict["extra_columns"] == ["PMF Rice"]
    assert verdict["column_ok"] is True  # required columns present, shape extra


def test_column_ok_when_shape_matches_rule():
    parsed = ParsedResult(
        rc_number="011000250001", found=True, members=_many_members(8),
        entitlement={"Atta": 2.0, "FRice": 38.0},
        authentications=[AuthRecord("1", "F1", "Bio", "Member 1", "100", "Success", "18-12-2026", "1")],
        transactions=[Transaction("1", "Member 1", "F1", "December", "2026",
                                  "18-12-2026", "Bio", {"Atta": 2.0, "FRice": 38.0})],
    )
    verdict = evaluate(parsed)
    assert verdict["column_status"] == "OK"
    assert verdict["verdict"] == "SUCCESS"


# ----------------------------------------------------------------- client
def test_form_discovery():
    info = discover_form(_load("form_page.html"), "https://epos.jk.gov.in/SRC_Trans_Int")
    assert info.rc_field == "ctl00_MainContent_txtRCNo"
    assert info.captcha_field == "ctl00_MainContent_txtCaptcha"
    assert info.captcha_img_url == "https://epos.jk.gov.in/captcha_image.aspx"
    assert info.fields["__VIEWSTATE"] == "abc123"
    assert info.submit_field == "ctl00_MainContent_btnSubmit"


# ---------------------------------------------------------------- AAY scheme
def test_parse_aay_screenshot_page_and_success():
    parsed = parse_result_html(_load("aay_result.html"), rc_number_hint="011000250089")
    assert parsed.found
    assert parsed.scheme == "AAY"
    assert len(parsed.members) == 7
    assert parsed.entitlement == {"Atta": 1.0, "SAAY Rice": 35.0, "FRice": 34.0}
    assert parsed.transactions[0].commodities == {"Atta": 1.0, "SAAY Rice": 35.0, "FRice": 34.0}

    result = evaluate(parsed, source="live")
    assert result["expected_commodities"] == ["Atta", "SAAY Rice", "FRice"]
    assert result["column_status"] == "OK"
    assert result["verdict"] == "SUCCESS"


def test_expected_commodities_aay_rule():
    assert expected_commodities(7, "AAY") == ["Atta", "SAAY Rice", "FRice"]
    assert expected_commodities(4, "AAY") == ["Atta", "SAAY Rice", "FRice"]
    assert expected_commodities(3, "AAY") == ["Atta", "FRice"]
    assert expected_commodities(2, "AAY") == ["Atta", "FRice"]
    assert expected_commodities(1, "AAY") == ["Atta", "FRice"]
    assert expected_commodities(8, "AAY") == ["Atta", "SAAY Rice", "FRice"]
    # PHH rules unchanged
    assert expected_commodities(7, "PHH") == ["Atta", "FRice"]
    assert expected_commodities(6, "PHH") == ["Atta", "PMF Rice", "FRice"]
    assert expected_commodities(8, "PHH") == ["Atta", "FRice"]
    assert expected_commodities(5) == ["Atta", "PMF Rice", "FRice"]


def test_aay_missing_saay_column_is_not_done():
    members = [
        Member(str(i), f"Member {i}", f"011000250555{i:02d}", "Male", "Active", "seeded", "XXXX")
        for i in range(1, 6)
    ]
    parsed = ParsedResult(
        rc_number="011000250555", scheme="AAY", found=True, members=members,
        entitlement={"Atta": 1.0, "FRice": 34.0},  # SAAY Rice column missing
        authentications=[AuthRecord("1", "100201300032", "Bio", "Member 1", "100", "Success", "25-12-2026", "1")],
        transactions=[Transaction("1", "Member 1", "100201300032", "December", "2026",
                                  "25-12-2026", "Bio", {"Atta": 1.0, "FRice": 34.0})],
    )
    result = evaluate(parsed, source="live")
    assert result["missing_columns"] == ["SAAY Rice"]
    assert result["verdict"] == "NOT_DONE"


def _aay_parsed(member_count, scheme="AAY", with_saay=True, rc="011000250777"):
    members = [
        Member(str(i), f"Member {i}", f"{rc}{i:02d}", "Male", "Active", "seeded", "XXXX")
        for i in range(1, member_count + 1)
    ]
    entitlement = {"Atta": 1.0, "FRice": 34.0}
    commodities = {"Atta": 1.0, "FRice": 34.0}
    if with_saay:
        entitlement = {"Atta": 1.0, "SAAY Rice": 35.0, "FRice": 34.0}
        commodities = {"Atta": 1.0, "SAAY Rice": 35.0, "FRice": 34.0}
    return ParsedResult(
        rc_number=rc, scheme=scheme, found=True, members=members,
        entitlement=entitlement,
        authentications=[AuthRecord("1", "100201300032", "Bio", "Member 1", "100", "Success", "25-12-2026", "1")],
        transactions=[Transaction("1", "Member 1", "100201300032", "December", "2026",
                                  "25-12-2026", "Bio", commodities)],
    )


def test_aay_small_households_complete_are_success():
    # Regression (user screenshot RC 011000250081): a 1-member AAY card
    # is DONE with only Atta + FRice columns. Small AAY households must
    # reach SUCCESS when those two are fully lifted - SAAY Rice is only
    # expected when the AAY household has more than 3 members.
    for count in (1, 2, 3):
        result = evaluate(_aay_parsed(count, with_saay=False), source="live")
        assert result["expected_commodities"] == ["Atta", "FRice"]
        assert result["column_status"] == "OK"
        assert result["extra_columns"] == []
        assert result["verdict"] == "SUCCESS"
        assert "3 or fewer" in result["household_rule"]


def test_aay_small_household_missing_frice_is_not_done():
    parsed = _aay_parsed(2, with_saay=False)
    parsed.entitlement = {"Atta": 1.0}
    parsed.transactions[0].commodities = {"Atta": 1.0}
    result = evaluate(parsed, source="live")
    assert result["missing_columns"] == ["FRice"]
    assert result["verdict"] == "NOT_DONE"


def test_aay_inferred_from_saay_column_when_scheme_blank():
    result = evaluate(_aay_parsed(4, scheme=""), source="live")
    assert result["scheme"] == "AAY"
    assert result["expected_commodities"] == ["Atta", "SAAY Rice", "FRice"]
    assert result["verdict"] == "SUCCESS"


def test_no_transaction_beats_column_gate():
    # Card 011000250114 shape: PHH <=7, 0.000 entitlement rows and no
    # PMF column, but NO transaction/authentication at all. Verdict must
    # be No Transaction, not Not Done.
    members = [Member("1", "Member 1", "01100025011401", "Male", "Active", "seeded", "XXXX")]
    parsed = ParsedResult(
        rc_number="011000250114", scheme="PHH", found=True, members=members,
        entitlement={"Atta": 0.0, "FRice": 0.0},
        authentications=[], transactions=[],
    )
    result = evaluate(parsed, source="live")
    assert result["verdict"] == "NO_TRANSACTION"
    assert result["column_status"] == "MISSING"  # data kept; UI hides the line


def test_column_gate_still_applies_when_lifting_done():
    # Same missing-PMF shape, but Bio success + full lifting of the
    # shown columns: the strict column gate still yields Not Done.
    members = [Member("1", "Member 1", "01100025011501", "Male", "Active", "seeded", "XXXX")]
    parsed = ParsedResult(
        rc_number="011000250115", scheme="PHH", found=True, members=members,
        entitlement={"Atta": 1.0, "FRice": 20.0},
        authentications=[AuthRecord("1", "100201300032", "Bio", "Member 1", "100", "Success", "20-12-2026", "1")],
        transactions=[Transaction("1", "Member 1", "100201300032", "December", "2026",
                                  "20-12-2026", "Bio", {"Atta": 1.0, "FRice": 20.0})],
    )
    result = evaluate(parsed, source="live")
    assert result["missing_columns"] == ["PMF Rice"]
    assert result["verdict"] == "NOT_DONE"


def test_zero_entitlement_is_not_success():
    # All-zero entitlement must not become a false Biometric Success.
    members = [Member("1", "Member 1", "01100025011601", "Male", "Active", "seeded", "XXXX")]
    parsed = ParsedResult(
        rc_number="011000250116", scheme="PHH", found=True, members=members,
        entitlement={"Atta": 0.0, "PMF Rice": 0.0, "FRice": 0.0},
        authentications=[AuthRecord("1", "100201300032", "Bio", "Member 1", "100", "Success", "20-12-2026", "1")],
        transactions=[Transaction("1", "Member 1", "100201300032", "December", "2026",
                                  "20-12-2026", "Bio", {})],
    )
    result = evaluate(parsed, source="live")
    assert result["verdict"] != "SUCCESS"


def test_seven_member_completed_card_is_success():
    # User correction (RC 011000247016): a completed 7-member card
    # showing Atta + FRice only must be Done - exactly 7 is in the
    # 2-column bracket, for both PHH and NPHH.
    for scheme in ("PHH", "NPHH"):
        parsed = ParsedResult(
            rc_number="011000247016", scheme=scheme, found=True,
            members=_many_members(7),
            entitlement={"Atta": 1.75, "FRice": 35.0},
            authentications=[AuthRecord("1", "100201300032", "Bio", "Member 1", "100", "Success", "20-12-2026", "1")],
            transactions=[Transaction("1", "Member 1", "100201300032", "December", "2026",
                                      "20-12-2026", "Bio", {"Atta": 1.75, "FRice": 35.0})],
        )
        result = evaluate(parsed)
        assert result["expected_commodities"] == ["Atta", "FRice"]
        assert result["column_status"] == "OK"
        assert result["verdict"] == "SUCCESS"


def test_nphh_any_size_atta_frice_only():
    # NPHH: Atta + FRice at every household size - never PMF Rice.
    for scheme in ("NPHH", "NPH"):  # portal short name is NPH
        for count in (0, 1, 3, 6, 7, 20):
            assert expected_commodities(count, scheme) == ["Atta", "FRice"]
    parsed = ParsedResult(
        rc_number="011000247017", scheme="NPHH", found=True,
        members=_many_members(3),
        entitlement={"Atta": 0.75, "FRice": 20.0},
        authentications=[AuthRecord("1", "100201300032", "Bio", "Member 1", "100", "Success", "20-12-2026", "1")],
        transactions=[Transaction("1", "Member 1", "100201300032", "December", "2026",
                                  "20-12-2026", "Bio", {"Atta": 0.75, "FRice": 20.0})],
    )
    result = evaluate(parsed)
    assert result["verdict"] == "SUCCESS"
    assert "NPHH" in result["household_rule"]


def test_nph_scheme_spelling_two_columns_done():
    # Screenshot RC 011000244556: portal scheme is "NPH" (not NPHH),
    # 2 members, Atta 0.5 + FRice 9.5 fully lifted, Bio success.
    # Must be Done with the 2 columns at any member count.
    parsed = ParsedResult(
        rc_number="011000244556", scheme="NPH", found=True,
        members=_many_members(2),
        entitlement={"Atta": 0.5, "FRice": 9.5},
        authentications=[AuthRecord("1", "100201300032", "Otpa", "Member 1", "100", "Success", "24-12-2026", "1")],
        transactions=[Transaction("1", "Member 1", "100201300032", "December", "2026",
                                  "24-12-2026", "Bio", {"Atta": 0.5, "FRice": 9.5})],
    )
    result = evaluate(parsed)
    assert result["expected_commodities"] == ["Atta", "FRice"]
    assert result["column_status"] == "OK"
    assert result["verdict"] == "SUCCESS"
    assert "NPH" in result["household_rule"]
