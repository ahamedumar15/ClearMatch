"""Officer-facing case work: the queue, the side-by-side comparison, what would resolve a case, the FIU draft."""
from datetime import datetime, timedelta, timezone

import pytest

from clearmatch import cases, db, tools
from clearmatch.matching import field_comparison

pytestmark = pytest.mark.usefixtures("fresh_db")

ENTRY = {"primary_name": "Arkadi Petrovich Volkanov", "aliases": ["Arkady Volkanov", "Arkadi Volkanoff"],
         "dob": "1971-08-22", "nationality": "Russian Federation", "id_numbers": ["N4471932"],
         "list_name": "UN Security Council Consolidated List", "reference": "SYN-PF-2026-014"}


def _screened(run_id="RUN-20261021-100000-abcd") -> dict:
    db.execute("INSERT INTO runs (run_id, status, started_at, notice_file) VALUES (?,?,?,?)",
               (run_id, "COMPLETED", db.now(), "fiu_2026_014_volkanov.txt"))
    entry_id = tools.update_watchlist(dict(ENTRY), "fiu_2026_014_volkanov.txt", run_id)
    return {a["customer_id"]: a for a in tools.rescreen_customers(entry_id, run_id)["alerts"]}


def _ago(minutes: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="milliseconds")


# ---------------------------------------------------------------- queue

def test_queue_holds_only_alerts_waiting_for_an_officer():
    alerts = _screened()
    db.update_alert(alerts["C00288"]["alert_id"], decision="RECOMMEND_FREEZE", status="PENDING_APPROVAL")
    db.update_alert(alerts["C00166"]["alert_id"], decision="ESCALATE", status="ESCALATED")
    db.update_alert(alerts["C00037"]["alert_id"], decision="CLEAR", status="CLEARED")
    assert {c["customer_id"] for c in cases.officer_queue()} == {"C00288", "C00166"}


def test_freeze_recommendations_come_first_then_the_longest_waiting():
    alerts = _screened()
    db.update_alert(alerts["C00166"]["alert_id"], decision="ESCALATE", status="ESCALATED", decided_at=_ago(300))
    db.update_alert(alerts["C00037"]["alert_id"], decision="ESCALATE", status="ESCALATED", decided_at=_ago(30))
    db.update_alert(alerts["C00288"]["alert_id"], decision="RECOMMEND_FREEZE", status="PENDING_APPROVAL",
                    decided_at=_ago(5), submitted_at=_ago(5))
    assert [c["customer_id"] for c in cases.officer_queue()] == ["C00288", "C00166", "C00037"]


def test_queue_entries_carry_what_the_officer_needs_to_triage():
    alerts = _screened()
    db.update_alert(alerts["C00288"]["alert_id"], decision="RECOMMEND_FREEZE", status="PENDING_APPROVAL",
                    risk_score=95, decided_at=_ago(90), submitted_at=_ago(90))
    item = cases.officer_queue()[0]
    assert item["designated_name"] == "Arkadi Petrovich Volkanov"
    assert item["reference"] == "SYN-PF-2026-014"
    assert item["notice_file"] == "fiu_2026_014_volkanov.txt"
    assert 89 <= item["waiting_minutes"] <= 91


# ---------------------------------------------------------------- side-by-side comparison

def _customer(**kw):
    base = {"full_name": "Arkadi Volkanoff", "dob": "1971-08-22", "nationality": "Russian",
            "passport_no": "N4471932", "nic": ""}
    return {**base, **kw}


def test_comparison_lists_each_field_with_both_values_and_a_result():
    rows = {r["field"]: r for r in field_comparison(_customer(), ENTRY, name_score=100.0)}
    assert list(rows) == ["Name", "Date of birth", "ID numbers", "Nationality"]
    assert rows["Date of birth"] == {"field": "Date of birth", "customer": "1971-08-22", "designated": "1971-08-22",
                                     "result": "match"}
    assert rows["ID numbers"]["result"] == "match"
    assert rows["Nationality"]["designated"] == "Russian Federation"


def test_comparison_shows_near_and_missing_values():
    rows = {r["field"]: r for r in field_comparison(_customer(dob="1971-08-21", passport_no=""), ENTRY,
                                                    name_score=93.0)}
    assert rows["Date of birth"]["result"] == "partial"
    assert rows["ID numbers"]["customer"] == ""
    assert rows["ID numbers"]["result"] == "missing"
    assert rows["Name"]["result"] == "similar"


# ---------------------------------------------------------------- what would resolve the case

def test_missing_customer_dob_and_id_ask_for_an_identity_document():
    hints = cases.resolution_hints(_customer(dob="", passport_no=""), ENTRY)
    assert any("date of birth" in h for h in hints)
    assert any("passport or NIC" in h for h in hints)


def test_near_dob_asks_to_confirm_the_exact_date():
    hints = cases.resolution_hints(_customer(dob="1971-08-21", passport_no="R0000001"), ENTRY)
    assert any("close to" in h for h in hints)


def test_designation_without_a_dob_says_so():
    hints = cases.resolution_hints(_customer(), {**ENTRY, "dob": ""})
    assert any("designation gives no date of birth" in h for h in hints)


def test_no_hints_when_identifiers_are_conclusive():
    assert cases.resolution_hints(_customer(), ENTRY) == []


# ---------------------------------------------------------------- FIU report draft

def test_report_draft_exists_only_for_approved_freezes():
    alerts = _screened()
    alert_id = alerts["C00288"]["alert_id"]
    db.update_alert(alert_id, decision="RECOMMEND_FREEZE", status="PENDING_APPROVAL", reason="DOB and passport match",
                    evidence='["DOB: customer 1971-08-22 vs entry 1971-08-22 (match)"]')
    assert cases.fiu_report_draft(alert_id) is None
    cases.officer_decide(alert_id, "approve_freeze", officer="S. Fernando", note="Confirmed with branch")
    draft = cases.fiu_report_draft(alert_id)
    for expected in ("DRAFT", "SYN-PF-2026-014", "Arkadi Petrovich Volkanov", "C00288", "Arkadi Volkanoff",
                     "N4471932", "S. Fernando", "Confirmed with branch", "DOB and passport match"):
        assert expected in draft
