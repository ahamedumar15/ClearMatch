"""The seven ClearMatch tools.

Stage 1 and 2 tools are called by the orchestrator in code. Stage 3 tools are offered to the
model (schemas in AGENT_TOOLS) and run through execute_agent_tool().
"""
import json
from pathlib import Path

from . import config, db
from .graph import service as graph
from .matching import best_name_score, compare_identifiers, expected_decision, has_hard_conflict, normalise_dob

DECISIONS = ["CLEAR", "ESCALATE", "RECOMMEND_FREEZE"]


# ---------------------------------------------------------------- Stage 1: designation intake

def get_list_update(notice_path: str | None = None) -> dict:
    """Return the notice to process: the given file, or the newest file in the inbox."""
    if notice_path:
        path = Path(notice_path)
    else:
        files = sorted(config.INBOX_DIR.glob("*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not files:
            raise FileNotFoundError(f"No notice in {config.INBOX_DIR}")
        path = files[0]
    return {"file": path.name, "path": str(path), "text": path.read_text(encoding="utf-8")}


def _run_key(run_id: str) -> str:
    """The unique part of a run ID, used inside alert and entry IDs so they never collide across runs."""
    return run_id.removeprefix("RUN-")


def update_watchlist(entry: dict, source_notice: str, run_id: str) -> str:
    """Add the extracted designation to the watchlist with its source notice and timestamp."""
    ref = (entry.get("reference") or "").strip() or "UNREFERENCED"
    entry_id = f"WL-{ref}-{_run_key(run_id)}"
    raw_dob = (entry.get("dob") or "").strip()
    dob = normalise_dob(raw_dob)
    if raw_dob and not dob:
        # Stored blank so it reads as missing: every hit then escalates instead of clearing on a bad date.
        db.audit(run_id, "agent", "dob_unreadable", {"extracted": raw_dob})
    db.execute(
        "INSERT INTO watchlist VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            entry_id, entry["primary_name"], json.dumps(entry.get("aliases", [])), dob,
            entry.get("nationality", ""), json.dumps(entry.get("id_numbers", [])), entry.get("list_name", ""),
            ref, source_notice, db.now(), run_id,
        ),
    )
    db.audit(run_id, "agent", "watchlist_updated", {"entry_id": entry_id, "name": entry["primary_name"],
                                                     "source_notice": source_notice})
    return entry_id


# ---------------------------------------------------------------- Stage 2: re-screen (zero tokens)

SCREEN_BATCH = 100


def rescreen_customers(entry_id: str, run_id: str, threshold: float = config.MATCH_THRESHOLD,
                       on_batch=None) -> dict:
    """Fuzzy-match every customer against the new entry and open an alert for each hit.

    on_batch(done, total, hits) is called at the start (done 0), after every SCREEN_BATCH customers, and at the end.
    """
    entry = get_sanctions_entry(entry_id)
    names = [entry["primary_name"], *entry["aliases"]]
    customers = db.fetch_all("SELECT * FROM customers ORDER BY customer_id")
    alerts = []
    if on_batch:
        on_batch(0, len(customers), 0)
    for i, c in enumerate(customers, 1):
        if on_batch and (i % SCREEN_BATCH == 0 or i == len(customers)):
            on_batch(i, len(customers), len(alerts))
        score, matched = best_name_score(c["full_name"], names)
        if score < threshold:
            continue
        cmp = compare_identifiers(c, entry)
        routine = has_hard_conflict(cmp)
        alert_id = f"ALT-{_run_key(run_id)}-{len(alerts) + 1:03d}"
        route_model = config.HAIKU if routine else config.SONNET
        route_reason = (
            "Routine: DOB or ID clearly differs" if routine
            else "Ambiguous or matching identifiers: needs stronger reasoning"
        )
        db.execute(
            "INSERT INTO alerts (alert_id, run_id, customer_id, entry_id, customer_name, matched_name, "
            "match_score, route_model, route_reason, status, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (alert_id, run_id, c["customer_id"], entry_id, c["full_name"], matched, score,
             route_model, route_reason, "OPEN", db.now()),
        )
        alerts.append({"alert_id": alert_id, "customer_id": c["customer_id"], "entry_id": entry_id,
                       "customer_name": c["full_name"],
                       "matched_name": matched, "match_score": score, "route_model": route_model})
    db.audit(run_id, "agent", "rescreen_done", {"entry_id": entry_id, "customers": len(customers),
                                                 "hits": len(alerts), "threshold": threshold, "tokens": 0})
    return {"customers_screened": len(customers), "alerts": alerts}


# ---------------------------------------------------------------- Stage 3: triage tools (model-facing)

def get_kyc(customer_id: str) -> dict:
    row = db.fetch_one("SELECT * FROM customers WHERE customer_id = ?", (customer_id,))
    if not row:
        raise ValueError(f"Unknown customer_id {customer_id}")
    return row


def get_sanctions_entry(entry_id: str) -> dict:
    row = db.fetch_one("SELECT * FROM watchlist WHERE entry_id = ?", (entry_id,))
    if not row:
        raise ValueError(f"Unknown entry_id {entry_id}")
    row["aliases"] = json.loads(row["aliases"] or "[]")
    row["id_numbers"] = json.loads(row["id_numbers"] or "[]")
    return row


def write_decision(alert_id: str, decision: str, reason: str, evidence: list[str], risk_score: int,
                   run_id: str) -> dict:
    """Record the agent's decision, after the policy guardrail has checked it."""
    alert = db.fetch_one("SELECT * FROM alerts WHERE alert_id = ?", (alert_id,))
    if not alert:
        raise ValueError(f"Unknown alert_id {alert_id}")
    if alert["decision"]:
        return {"ok": False, "message": f"Decision already recorded for {alert_id}: {alert['decision']}"}
    if decision not in DECISIONS:
        raise ValueError(f"decision must be one of {DECISIONS}")

    customer = get_kyc(alert["customer_id"])
    entry = get_sanctions_entry(alert["entry_id"])
    cmp = compare_identifiers(customer, entry)
    override = None
    # Guardrail: a CLEAR needs a clear identifier conflict. Otherwise a human must look.
    if decision == "CLEAR" and not has_hard_conflict(cmp):
        override = (f"Policy override: CLEAR not allowed without a DOB or ID conflict "
                    f"(dob={cmp['dob']}, id={cmp['id']}, nationality={cmp['nationality']}). Recorded as ESCALATE.")
        decision = "ESCALATE"

    risk = max(0, min(100, int(risk_score)))
    status = {"CLEAR": "CLEARED", "ESCALATE": "ESCALATED", "RECOMMEND_FREEZE": "AWAITING_SUBMISSION"}[decision]
    db.update_alert(alert_id, decision=decision, reason=reason, evidence=json.dumps(evidence),
                    risk_score=risk, status=status, decided_at=db.now(), policy_override=override)
    db.audit(run_id, "agent", "decision_written",
             {"decision": decision, "reason": reason, "risk_score": risk, "identifier_check": cmp,
              "policy_override": override}, alert_id=alert_id)
    graph.alert_decided(alert_id, "agent")
    msg = f"Decision {decision} recorded for {alert_id}."
    if override:
        msg = override
    if decision == "RECOMMEND_FREEZE":
        msg += " Next: call submit_for_approval so a Compliance Officer can review it."
    return {"ok": True, "decision": decision, "message": msg}


def submit_for_approval(alert_id: str, run_id: str) -> dict:
    alert = db.fetch_one("SELECT decision FROM alerts WHERE alert_id = ?", (alert_id,))
    if not alert or alert["decision"] != "RECOMMEND_FREEZE":
        return {"ok": False, "message": "Only a RECOMMEND_FREEZE decision can be submitted for approval."}
    ts = db.now()
    db.update_alert(alert_id, status="PENDING_APPROVAL", submitted_at=ts)
    db.update_run(run_id, recommendation_submitted=ts)
    db.audit(run_id, "agent", "submitted_for_approval", {"status": "PENDING_APPROVAL"}, alert_id=alert_id)
    graph.alert_decided(alert_id, "agent")
    return {"ok": True, "message": f"{alert_id} is PENDING_APPROVAL in the Compliance Officer queue."}


def finalize_alert(alert_id: str, run_id: str, *, spent_usd: float, turns: int,
                   stop_note: str | None = None, cap_hit: str | None = None) -> None:
    """Close an alert whatever happened: no decision means ESCALATE; an unsubmitted freeze is submitted."""
    row = db.fetch_one("SELECT decision, status FROM alerts WHERE alert_id = ?", (alert_id,))
    if not row["decision"]:
        reason = stop_note or "Agent finished without recording a decision"
        db.update_alert(alert_id, decision="ESCALATE", status="ESCALATED", reason=reason, risk_score=50,
                        evidence=json.dumps([]), decided_at=db.now())
        db.audit(run_id, "system", "auto_escalated", {"reason": reason}, alert_id=alert_id)
        graph.alert_decided(alert_id, "system")
    elif row["status"] == "AWAITING_SUBMISSION":
        submit_for_approval(alert_id, run_id)
        db.audit(run_id, "system", "submitted_on_agent_behalf", None, alert_id=alert_id)
    db.update_alert(alert_id, cost_usd=round(spent_usd, 6), turns=turns, cap_hit=cap_hit)


AGENT_TOOLS = [
    {
        "name": "get_kyc",
        "description": "Get the bank's KYC record for a customer: name, date of birth, nationality, NIC, "
                       "passport number, address, occupation, risk tier.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"customer_id": {"type": "string", "description": "Customer ID, e.g. C00288"}},
            "required": ["customer_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_sanctions_entry",
        "description": "Get the designated person's watchlist entry: primary name, aliases, date of birth, "
                       "nationality, ID numbers, list and reference.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"entry_id": {"type": "string", "description": "Watchlist entry ID"}},
            "required": ["entry_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "write_decision",
        "description": "Record your decision on the alert. Call exactly once per alert, after reviewing the "
                       "KYC record and the sanctions entry.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "alert_id": {"type": "string"},
                "decision": {"type": "string", "enum": DECISIONS},
                "reason": {"type": "string", "description": "One or two sentences a Compliance Officer can audit."},
                "evidence": {
                    "type": "array", "items": {"type": "string"},
                    "description": "Field-by-field comparisons quoting values from the tool results, "
                                   "e.g. 'DOB: customer 1971-08-22 vs entry 1971-08-22 (match)'.",
                },
                "risk_score": {"type": "integer", "description": "0 (no risk) to 100 (certain match)."},
            },
            "required": ["alert_id", "decision", "reason", "evidence", "risk_score"],
            "additionalProperties": False,
        },
    },
    {
        "name": "submit_for_approval",
        "description": "Send a RECOMMEND_FREEZE decision to the Compliance Officer's approval queue. "
                       "You cannot freeze funds yourself.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"alert_id": {"type": "string"}},
            "required": ["alert_id"],
            "additionalProperties": False,
        },
    },
]


def execute_agent_tool(name: str, args: dict, run_id: str) -> dict:
    if name == "get_kyc":
        return get_kyc(args["customer_id"])
    if name == "get_sanctions_entry":
        return get_sanctions_entry(args["entry_id"])
    if name == "write_decision":
        return write_decision(args["alert_id"], args["decision"], args["reason"], args.get("evidence", []),
                              args.get("risk_score", 50), run_id)
    if name == "submit_for_approval":
        return submit_for_approval(args["alert_id"], run_id)
    raise ValueError(f"Unknown tool {name}")


__all__ = [
    "get_list_update", "update_watchlist", "rescreen_customers", "get_kyc", "get_sanctions_entry",
    "write_decision", "submit_for_approval", "AGENT_TOOLS", "execute_agent_tool", "expected_decision",
]
