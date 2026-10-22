"""Compliance Officer case work: the queue, decisions, what would resolve a case, and the FIU report draft.

Everything here acts for a named human. The agent's tools live in tools.py and cannot reach these functions.
"""
import json
import os
from datetime import datetime, timezone

from . import db
from .graph import service as graph
from .matching import compare_identifiers

# action -> (statuses it may act on, resulting status, note required)
OFFICER_ACTIONS = {
    "approve_freeze": (("PENDING_APPROVAL",), "FREEZE_APPROVED", False),
    "reject_freeze": (("PENDING_APPROVAL",), "FREEZE_REJECTED", True),
    "confirm_clear": (("ESCALATED", "INFO_REQUESTED"), "CLEARED_BY_OFFICER", True),
    "freeze": (("ESCALATED", "INFO_REQUESTED"), "FREEZE_APPROVED", True),
    "request_info": (("ESCALATED",), "INFO_REQUESTED", True),
}
AWAITING_OFFICER = ("PENDING_APPROVAL", "ESCALATED", "INFO_REQUESTED")
_PRIORITY = {status: rank for rank, status in enumerate(AWAITING_OFFICER)}


# ---------------------------------------------------------------- decisions

def officer_decide(alert_id: str, action: str, *, officer: str, note: str) -> dict:
    """Record a named officer's decision. Refused if the alert has moved on since the officer loaded it."""
    if action not in OFFICER_ACTIONS:
        raise ValueError(f"action must be one of {list(OFFICER_ACTIONS)}")
    allowed, new_status, note_required = OFFICER_ACTIONS[action]
    officer, note = (officer or "").strip(), (note or "").strip()
    if not officer:
        raise ValueError("A named officer must make this decision")
    if note_required and not note:
        raise ValueError("A note is required for this decision")
    alert = db.fetch_one("SELECT run_id, customer_id FROM alerts WHERE alert_id = ?", (alert_id,))
    if not alert:
        raise ValueError(f"Unknown alert_id {alert_id}")
    if not db.update_alert_if(alert_id, allowed, status=new_status, approver=officer, approval_note=note,
                              approved_at=db.now()):
        raise ValueError(f"{alert_id} is no longer awaiting this decision; reload to see its current status")
    db.audit(alert["run_id"], officer, f"officer_{action}", {"note": note, "status": new_status}, alert_id=alert_id)
    graph.alert_decided(alert_id, officer)
    if new_status == "FREEZE_APPROVED":
        db.execute("UPDATE customers SET account_status = 'Frozen' WHERE customer_id = ?", (alert["customer_id"],))
        db.audit(alert["run_id"], officer, "account_frozen", {"customer_id": alert["customer_id"]}, alert_id=alert_id)
    return {"ok": True, "status": new_status}


# ---------------------------------------------------------------- queue

def officer_queue() -> list[dict]:
    """Every alert waiting for an officer, across all runs: freeze recommendations first, then oldest first."""
    marks = ",".join("?" * len(AWAITING_OFFICER))
    rows = db.fetch_all(
        "SELECT a.alert_id, a.run_id, a.customer_id, a.customer_name, a.match_score, a.decision, a.status, "
        "a.risk_score, a.reason, COALESCE(a.submitted_at, a.decided_at, a.created_at) AS waiting_since, "
        "w.primary_name AS designated_name, w.reference, r.notice_file "
        "FROM alerts a LEFT JOIN watchlist w ON w.entry_id = a.entry_id LEFT JOIN runs r ON r.run_id = a.run_id "
        f"WHERE a.status IN ({marks})", AWAITING_OFFICER)
    now = datetime.now(timezone.utc)
    for r in rows:
        since = datetime.fromisoformat(r["waiting_since"]) if r["waiting_since"] else now
        r["waiting_minutes"] = int((now - since).total_seconds() // 60)
    return sorted(rows, key=lambda r: (_PRIORITY[r["status"]], -r["waiting_minutes"], r["alert_id"]))


# ---------------------------------------------------------------- what would resolve a case

def resolution_hints(customer: dict, entry: dict) -> list[str]:
    """What the officer could obtain to settle an alert, from which identifiers are missing or only close."""
    cmp = compare_identifiers(customer, entry)
    has_customer_id = bool(customer.get("passport_no") or customer.get("nic"))
    hints = []
    if cmp["dob"] == "missing":
        hints.append("The designation gives no date of birth; rely on ID numbers and nationality." if not entry.get("dob")
                     else "Obtain the customer's date of birth from an identity document.")
    elif cmp["dob"] == "partial":
        hints.append("The customer's date of birth is close to the designated person's; confirm the exact date "
                     "from an identity document.")
    if cmp["id"] == "missing":
        hints.append("The designation lists no ID numbers; compare date of birth and nationality." if not entry.get("id_numbers")
                     else "Obtain the customer's passport or NIC number." if not has_customer_id
                     else "Obtain a copy of the customer's passport to compare with the designated person's.")
    if cmp["nationality"] == "missing" and customer.get("nationality") == "":
        hints.append("Record the customer's nationality.")
    return hints


# ---------------------------------------------------------------- FIU report draft

def fiu_report_draft(alert_id: str) -> str | None:
    """A plain-text draft of the report to the FIU for an approved freeze, or None if no freeze was approved."""
    a = db.fetch_one("SELECT * FROM alerts WHERE alert_id = ?", (alert_id,))
    if not a or a["status"] != "FREEZE_APPROVED":
        return None
    c = db.fetch_one("SELECT * FROM customers WHERE customer_id = ?", (a["customer_id"],))
    w = db.fetch_one("SELECT * FROM watchlist WHERE entry_id = ?", (a["entry_id"],))
    run = db.fetch_one("SELECT notice_file FROM runs WHERE run_id = ?", (a["run_id"],)) or {}
    institution = os.environ.get("CLEARMATCH_INSTITUTION", "[Reporting institution]")
    evidence = "\n".join(f"  - {e}" for e in json.loads(a["evidence"] or "[]")) or "  - (none recorded)"
    return f"""DRAFT - REVIEW BEFORE SUBMISSION TO THE FINANCIAL INTELLIGENCE UNIT

Report of funds frozen under a targeted financial sanctions designation
Reporting institution: {institution}
Prepared: {db.now()}

1. Designation
  Designated person: {w['primary_name']}
  Also known as: {", ".join(json.loads(w['aliases'] or "[]")) or "-"}
  Date of birth: {w['dob'] or "-"}
  Nationality: {w['nationality'] or "-"}
  ID numbers: {", ".join(json.loads(w['id_numbers'] or "[]")) or "-"}
  List and reference: {w['list_name'] or "-"}, {w['reference'] or "-"}
  Source notice: {run.get('notice_file') or w['source_notice'] or "-"}

2. Customer
  Customer ID: {c['customer_id']}
  Name: {c['full_name']}
  Date of birth: {c['dob'] or "-"}
  Nationality: {c['nationality'] or "-"}
  Passport: {c['passport_no'] or "-"}   NIC: {c['nic'] or "-"}
  Address: {c['address'] or "-"}
  Occupation: {c['occupation'] or "-"}
  Account opened: {c['account_opened'] or "-"}   Account status: {c['account_status'] or "-"}

3. Basis for the match
  Screening reason: {a['reason'] or "-"}
  Evidence:
{evidence}

4. Action taken
  Freeze approved by: {a['approver']}
  Approved at: {a['approved_at']}
  Officer's note: {a['approval_note'] or "-"}
  Case reference: {a['alert_id']}

[Add the frozen accounts, balances and any related parties before submission.]
"""
