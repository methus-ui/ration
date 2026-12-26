"""Demo data so the cross-check UI/logic can be previewed offline.

Row 1 is the exact example from the user's screenshot
(RC 011000250386, Budgam / Magam B, December 2026). Rows 2-3 are clearly
labelled synthetic examples demonstrating the >7-member (2-column) rule
and a partial-lifting case. Nothing here is fetched from the portal.
"""

from __future__ import annotations

from .logic import AuthRecord, Member, ParsedResult, Transaction, evaluate


def _six_member_family():  # 8 members for the >7 demo
    names = [
        ("Mohammad Sultan Bhat", "Male"),
        ("Hafeeza Bano", "Female"),
        ("Mohammad Akbar Bhat", "Male"),
        ("Shameema Akhter", "Female"),
        ("Tariq Ahmad Bhat", "Male"),
        ("Rubeena Jan", "Female"),
        ("Asif Ahmad Bhat", "Male"),
        ("Arif Ahmad Bhat", "Male"),
    ]
    return names


def demo_results() -> list[dict]:
    """Return evaluated verdict dicts for the demo cards."""
    results = []

    # --- 1. Screenshot example: 3 members, all 3 commodities, SUCCESS ---
    p1 = ParsedResult(
        rc_number="011000250386", district="Budgam", taluk="Magam B",
        fps_id="100201300032", fps_status="online", scheme="PHH", found=True,
        members=[
            Member("1", "Kulsuma Jan", "01100025038604", "Female", "Active", "seeded", "XXXX-XXXX-6988"),
            Member("2", "Raziya Jan", "01100025038605", "Female", "Active", "seeded", "Not Verified"),
            Member("3", "Abdul Waheed Bhat", "01100025038601", "Male", "Active", "seeded", "XXXX-XXXX-4137"),
        ],
        entitlement={"Atta": 0.75, "PMF Rice": 10.0, "FRice": 14.25},
        authentications=[
            AuthRecord("1", "100201300032", "Fusion", "Abdul Waheed Bhat", "100", "Success", "19-12-2026", "2")
        ],
        transactions=[
            Transaction("1", "Abdul Waheed Bhat", "100201300032", "December", "2026",
                        "19-12-2026", "Bio", {"Atta": 0.75, "PMF Rice": 10.0, "FRice": 14.25})
        ],
    )
    results.append(evaluate(p1, source="demo"))

    # --- 2. Synthetic >7 members: Atta + FRice only (2 confirmations) ---
    names = _six_member_family()
    members2 = [
        Member(str(i + 1), name, f"011000250092{i + 1:02d}", g, "Active", "seeded", "XXXX-XXXX-000" + str(i + 1))
        for i, (name, g) in enumerate(names)
    ]
    p2 = ParsedResult(
        rc_number="011000250092", district="Budgam", taluk="Magam B",
        fps_id="100201300032", fps_status="online", scheme="PHH", found=True,
        members=members2,
        entitlement={"Atta": 2.0, "FRice": 38.0},
        authentications=[
            AuthRecord("1", "100201300032", "Bio", "Mohammad Sultan Bhat", "100", "Success", "18-12-2026", "1")
        ],
        transactions=[
            Transaction("1", "Mohammad Sultan Bhat", "100201300032", "December", "2026",
                        "18-12-2026", "Bio", {"Atta": 2.0, "FRice": 38.0})
        ],
    )
    results.append(evaluate(p2, source="demo"))

    # --- 3. Synthetic partial: biometric OK, PMF Rice not lifted ----------
    members3 = [
        Member("1", "Gh. Mohammad Dar", "01100025010701", "Male", "Active", "seeded", "XXXX-XXXX-2211"),
        Member("2", "Fatima Bano", "01100025010702", "Female", "Active", "seeded", "XXXX-XXXX-3344"),
        Member("3", "Imtiyaz Ahmad Dar", "01100025010703", "Male", "Active", "seeded", "XXXX-XXXX-5566"),
        Member("4", "Nusrat Jan", "01100025010704", "Female", "Active", "seeded", "XXXX-XXXX-7788"),
        Member("5", "Adil Ahmad Dar", "01100025010705", "Male", "Active", "seeded", "Not Verified"),
    ]
    p3 = ParsedResult(
        rc_number="011000250107", district="Budgam", taluk="Magam B",
        fps_id="100201300032", fps_status="online", scheme="PHH", found=True,
        members=members3,
        entitlement={"Atta": 1.25, "PMF Rice": 16.5, "FRice": 23.75},
        authentications=[
            AuthRecord("1", "100201300032", "Bio", "Gh. Mohammad Dar", "100", "Success", "20-12-2026", "1")
        ],
        transactions=[
            Transaction("1", "Gh. Mohammad Dar", "100201300032", "December", "2026",
                        "20-12-2026", "Bio", {"Atta": 1.25, "FRice": 23.75})
        ],
    )
    results.append(evaluate(p3, source="demo"))

    # --- 4. Synthetic NOT DONE: <=7 members but only 2 columns shown -----
    members4 = [
        Member("1", "Bashir Ahmad Lone", "01100025099901", "Male", "Active", "seeded", "XXXX-XXXX-9090"),
        Member("2", "Mubeena Bano", "01100025099902", "Female", "Active", "seeded", "XXXX-XXXX-9191"),
        Member("3", "Showkat Ahmad Lone", "01100025099903", "Male", "Active", "seeded", "XXXX-XXXX-9292"),
        Member("4", "Rizwana Jan", "01100025099904", "Female", "Active", "seeded", "Not Verified"),
    ]
    p4 = ParsedResult(
        rc_number="011000250999", district="Budgam", taluk="Magam B",
        fps_id="100201300032", fps_status="online", scheme="PHH", found=True,
        members=members4,
        # Only Atta + PMF Rice entitled - FRice column missing for a
        # 4-member (<=7) household, which needs all 3 columns.
        entitlement={"Atta": 1.0, "PMF Rice": 13.0},
        authentications=[
            AuthRecord("1", "100201300032", "Bio", "Bashir Ahmad Lone", "100", "Success", "21-12-2026", "1")
        ],
        transactions=[
            Transaction("1", "Bashir Ahmad Lone", "100201300032", "December", "2026",
                        "21-12-2026", "Bio", {"Atta": 1.0, "PMF Rice": 13.0})
        ],
    )
    results.append(evaluate(p4, source="demo"))

    # --- 5. AAY scheme screenshot example: 7 members, SAAY Rice -----------
    aay_names = [
        ("Firdous Ahmad Dar", "Male", "01100025008908", "XXXX-XXXX-1162"),
        ("Tahjid Bashir", "Female", "01100025008906", "XXXX-XXXX-6389"),
        ("Javid Ahmad Dar", "Male", "01100025008905", "XXXX-XXXX-2557"),
        ("Shagufta Nabi", "Female", "01100025008909", "XXXX-XXXX-6229"),
        ("Fareeda Bano", "Female", "01100025008902", "XXXX-XXXX-4140"),
        ("Shabir Ahmad Dar", "Male", "01100025008903", "XXXX-XXXX-4816"),
        ("Bashir Ahmad Dar", "Male", "01100025008901", "XXXX-XXXX-5407"),
    ]
    members5 = [
        Member(str(i + 1), name, mid, g, "Active", "seeded", uid)
        for i, (name, g, mid, uid) in enumerate(aay_names)
    ]
    p5 = ParsedResult(
        rc_number="011000250089", district="Budgam", taluk="Magam B",
        fps_id="100201300032", fps_status="online", scheme="AAY", found=True,
        members=members5,
        entitlement={"Atta": 1.0, "SAAY Rice": 35.0, "FRice": 34.0},
        authentications=[
            AuthRecord("1", "100201300032", "Bio", "Firdous Ahmad Dar", "100", "Success", "25-12-2026", "2")
        ],
        transactions=[
            Transaction("1", "Firdous Ahmad Dar", "100201300032", "December", "2026",
                        "25-12-2026", "Bio", {"Atta": 1.0, "SAAY Rice": 35.0, "FRice": 34.0})
        ],
    )
    results.append(evaluate(p5, source="demo"))
    return results
