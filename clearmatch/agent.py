"""ClearMatch orchestrator: notice -> watchlist -> re-screen -> triage -> approval queue."""
import contextvars
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import anthropic

from . import config, db, llm, observe, tools
from .graph import service as graph
from .matching import normalise_dob, verify_extraction

INTAKE_SYSTEM = """You extract the designated individual from an FIU sanctions notice for a bank's screening watchlist.
Copy names, dates and numbers exactly as written. Write the primary name as given-names then FAMILY NAME.
Convert the date of birth to YYYY-MM-DD, or YYYY if only the year is given.
aliases lists every "also known as" name. id_numbers lists passport, national ID and other identifier numbers,
the number only, without labels (write "N4471932", not "Passport no: N4471932").
Never guess. If the name, date of birth or identifiers are illegible, partial or missing, leave those fields
empty and set parse_confidence to "low" and explain in problems."""

INTAKE_SCHEMA = {
    "type": "object",
    "properties": {
        "primary_name": {"type": "string"},
        "aliases": {"type": "array", "items": {"type": "string"}},
        "dob": {"type": "string"},
        "nationality": {"type": "string"},
        "id_numbers": {"type": "array", "items": {"type": "string"}},
        "list_name": {"type": "string"},
        "reference": {"type": "string"},
        "parse_confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "problems": {"type": "string"},
    },
    "required": ["primary_name", "aliases", "dob", "nationality", "id_numbers", "list_name", "reference",
                 "parse_confidence", "problems"],
    "additionalProperties": False,
}

TRIAGE_SYSTEM = """You are ClearMatch, a sanctions-screening analyst agent working for the Compliance Officer of a Sri Lankan licensed bank. A new UN designation has been added to the watchlist and the whole customer book has been re-screened. You review one name-match alert and decide what happens to it.

Procedure:
1. Call get_kyc and get_sanctions_entry for this alert, both in the same turn.
2. Compare date of birth, ID numbers (passport, NIC), nationality, address and name spelling. Transliteration variants such as Volkanov / Volkanoff or Arkady / Arkadi are the same name.
3. Call write_decision exactly once.
4. If your decision is RECOMMEND_FREEZE, call submit_for_approval.

Decision rules:
- DOB or ID clearly different from the designated person: CLEAR.
- Name similar, but DOB or ID missing or only partly matching: ESCALATE.
- DOB matches, and ID or nationality also matches: RECOMMEND_FREEZE.
- If in doubt, ESCALATE. Missing a designated customer is far worse than an extra human review.

Evidence must quote values from the tool results. Never invent a fact. Keep the reason to one or two sentences. You cannot freeze funds: a named Compliance Officer approves or rejects every freeze recommendation."""


def _system(text: str) -> list[dict]:
    # Stable prefix shared by every alert; cached when it meets the model's minimum cacheable size.
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


def alert_prompt(alert: dict) -> str:
    brief = {k: alert[k] for k in ("alert_id", "customer_id", "entry_id", "customer_name", "matched_name", "match_score")}
    return (
        f"Alert {alert['alert_id']}: customer {alert['customer_id']} ('{alert['customer_name']}') matched watchlist "
        f"entry {alert['entry_id']} ('{alert['matched_name']}') with name similarity {alert['match_score']}/100. "
        f"Investigate and decide.\nALERT_JSON: {json.dumps(brief)}"
    )


def alert_outcome(alert_id: str) -> dict:
    """What a trace shows for a finished alert."""
    return db.fetch_one("SELECT decision, status, risk_score, reason, route_model, cost_usd, turns, cap_hit, "
                        "policy_override FROM alerts WHERE alert_id = ?", (alert_id,)) or {}


def run_outcome(run_id: str) -> dict:
    run = db.fetch_one("SELECT status, note, customers_screened FROM runs WHERE run_id = ?", (run_id,)) or {}
    counts = db.fetch_all("SELECT decision, COUNT(*) AS n FROM alerts WHERE run_id = ? GROUP BY decision", (run_id,))
    cost = db.fetch_one("SELECT COALESCE(SUM(cost_usd),0) AS usd, COALESCE(SUM(input_tokens + cache_read_tokens + "
                        "cache_write_tokens),0) AS tin, COALESCE(SUM(output_tokens),0) AS tout FROM cost_log "
                        "WHERE run_id = ?", (run_id,))
    return {**run, "decisions": {c["decision"]: c["n"] for c in counts}, "total_cost_usd": round(cost["usd"], 6),
            "input_tokens": cost["tin"], "output_tokens": cost["tout"]}


def intake(client, backend: str, notice: dict, run_id: str, run_budget: llm.Budget) -> dict | None:
    with observe.span("intake", inputs={"notice_file": notice["file"], "notice": notice["text"]}) as run:
        entry = _intake(client, backend, notice, run_id, run_budget)
        observe.set_outputs(run, {"entry": entry, "escalated": entry is None})
        return entry


def _intake(client, backend: str, notice: dict, run_id: str, run_budget: llm.Budget) -> dict | None:
    if backend == "agent_sdk":
        from . import sdk_backend

        entry = sdk_backend.intake(notice, run_id, run_budget)
        if entry is None:
            db.audit(run_id, "agent", "intake_escalated", {"why": "no structured output from the notice"})
            return None
    else:
        budget = llm.Budget("intake", config.ALERT_COST_CAP_USD, turn_cap=1, parent=run_budget)
        resp = llm.call_model(
            client, mock=backend == "mock", model=config.HAIKU, run_id=run_id, alert_id=None, step="intake_extract",
            budget=budget, system=_system(INTAKE_SYSTEM), messages=[{"role": "user", "content": notice["text"]}],
            output_config={"format": {"type": "json_schema", "schema": INTAKE_SCHEMA}},
        )
        if resp.stop_reason == "refusal":
            db.audit(run_id, "agent", "intake_escalated", {"why": "model declined to read the notice"})
            return None
        entry = json.loads(next(b.text for b in resp.content if b.type == "text"))
    db.audit(run_id, "agent", "intake_extracted", entry)
    if not entry["primary_name"].strip() or entry["parse_confidence"] == "low":
        db.audit(run_id, "agent", "intake_escalated",
                 {"why": "Notice cannot be parsed with confidence", "problems": entry.get("problems", "")})
        return None
    return entry


def _scoped_args(name: str, args: dict, alert: dict) -> dict:
    """Keep the agent on its own alert: it may only read its own customer and entry."""
    args = dict(args)
    if name in ("write_decision", "submit_for_approval"):
        args["alert_id"] = alert["alert_id"]
    elif name == "get_kyc" and args.get("customer_id") != alert["customer_id"]:
        raise PermissionError(f"Out of scope: this alert concerns customer {alert['customer_id']} only")
    elif name == "get_sanctions_entry" and args.get("entry_id") != alert["entry_id"]:
        raise PermissionError(f"Out of scope: this alert concerns entry {alert['entry_id']} only")
    return args


def triage_alert(client, mock: bool, alert: dict, run_id: str, run_budget: llm.Budget) -> None:
    with observe.span(f"alert {alert['alert_id']}", inputs={"prompt": alert_prompt(alert)},
                      metadata={"alert_id": alert["alert_id"], "customer_id": alert["customer_id"],
                                "route_model": alert["route_model"]}) as run:
        _triage_alert(client, mock, alert, run_id, run_budget)
        observe.set_outputs(run, alert_outcome(alert["alert_id"]))


def _triage_alert(client, mock: bool, alert: dict, run_id: str, run_budget: llm.Budget) -> None:
    alert_id, model = alert["alert_id"], alert["route_model"]
    budget = llm.Budget(f"alert {alert_id}", config.ALERT_COST_CAP_USD, config.ALERT_TURN_CAP, parent=run_budget)
    db.update_alert(alert_id, status="IN_REVIEW")
    db.audit(run_id, "agent", "triage_started", {"model": model}, alert_id=alert_id)

    messages = [{"role": "user", "content": alert_prompt(alert)}]
    stop_note, cap_hit = None, None
    try:
        while True:
            resp = llm.call_model(client, mock=mock, model=model, run_id=run_id, alert_id=alert_id,
                                  step=f"triage_turn_{budget.turns + 1}", budget=budget,
                                  system=_system(TRIAGE_SYSTEM), messages=messages, tools=tools.AGENT_TOOLS)
            if resp.stop_reason == "refusal":
                stop_note = "Model declined to review this alert"
                break
            if resp.stop_reason == "max_tokens":
                # A cut tool call is not safe to run, and resending the same request is cut the same way.
                stop_note = "Model output was cut off before a decision; needs human review"
                db.audit(run_id, "agent", "output_truncated", {"turn": budget.turns}, alert_id=alert_id)
                break
            messages.append({"role": "assistant", "content": resp.content})
            uses = [b for b in resp.content if b.type == "tool_use"]
            if not uses:
                break
            results = []
            for use in uses:
                try:
                    with observe.span(use.name, "tool", inputs=dict(use.input)) as tool_run:
                        args = _scoped_args(use.name, use.input, alert)
                        out = tools.execute_agent_tool(use.name, args, run_id)
                        observe.set_outputs(tool_run, out)
                    results.append({"type": "tool_result", "tool_use_id": use.id,
                                    "content": json.dumps(out, default=str)})
                    db.audit(run_id, "agent", f"tool:{use.name}", {"input": args}, alert_id=alert_id)
                except Exception as e:  # tool errors go back to the model, not up the stack
                    results.append({"type": "tool_result", "tool_use_id": use.id,
                                    "content": f"Error: {e}", "is_error": True})
                    db.audit(run_id, "agent", f"tool_error:{use.name}", {"error": str(e)}, alert_id=alert_id)
            messages.append({"role": "user", "content": results})
            row = db.fetch_one("SELECT decision, status FROM alerts WHERE alert_id = ?", (alert_id,))
            if row["decision"] and row["status"] != "AWAITING_SUBMISSION":
                break  # decision recorded (and submitted if a freeze): stop spending tokens
    except llm.KillSwitch:
        stop_note = "Run stopped by the kill switch before a decision"
        db.audit(run_id, "operator", "kill_switch_honoured", None, alert_id=alert_id)
    except llm.BudgetExceeded as e:
        stop_note, cap_hit = f"Cap hit: {e}", str(e)
        db.audit(run_id, "agent", "cap_hit", {"cap": str(e), "spent_usd": round(budget.spent, 6)}, alert_id=alert_id)
    except anthropic.APIError as e:
        stop_note = f"Model call failed ({e.__class__.__name__}); needs human review"
        db.audit(run_id, "system", "api_error", {"error": str(e)[:300]}, alert_id=alert_id)
    except Exception as e:  # never leave an alert silently open
        stop_note = f"Internal error ({e.__class__.__name__}); needs human review"
        db.audit(run_id, "system", "internal_error", {"error": str(e)[:300]}, alert_id=alert_id)

    tools.finalize_alert(alert_id, run_id, spent_usd=budget.spent, turns=budget.turns,
                         stop_note=stop_note, cap_hit=cap_hit)


LIVE_STATUSES = ("STARTING", "RUNNING")
# Runs waiting for an officer to enter or confirm the designation: unreadable, or read but not found in the notice.
MANUAL_INTAKE_STATUSES = ("ESCALATED_INTAKE", "AWAITING_CONFIRMATION")


def start_blocker() -> str | None:
    """Why a new run must not start now, or None. One run at a time, never past the kill switch."""
    if llm.kill_requested():
        return "The kill switch is on. Release it before starting a run."
    marks = ",".join("?" * len(LIVE_STATUSES))
    live = db.fetch_one(f"SELECT run_id FROM runs WHERE status IN ({marks}) ORDER BY started_at DESC", LIVE_STATUSES)
    if live:
        return f"{live['run_id']} is still running. Wait for it to finish."
    return None


def claim_run(run_id: str, backend: str, source: str) -> bool:
    """Create the run as STARTING unless another run is live or the kill switch is on.

    One statement, so the dashboard and the inbox watcher (separate processes) cannot both start a run.
    """
    if llm.kill_requested():
        return False
    marks = ",".join("?" * len(LIVE_STATUSES))
    db.execute("INSERT INTO runs (run_id, mode, status, started_at, source) SELECT ?,?,?,?,? "
               f"WHERE NOT EXISTS (SELECT 1 FROM runs WHERE status IN ({marks}))",
               (run_id, config.BACKEND_LABELS[backend], "STARTING", db.now(), source, *LIVE_STATUSES))
    return db.fetch_one("SELECT 1 AS ok FROM runs WHERE run_id = ?", (run_id,)) is not None


def sweep_stale_runs(idle_minutes: int = 10) -> list[str]:
    """Fail runs that stopped making progress (their process died) and send their open alerts to a human."""
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=idle_minutes)
    marks = ",".join("?" * len(LIVE_STATUSES))
    swept = []
    for run in db.fetch_all(f"SELECT run_id, started_at FROM runs WHERE status IN ({marks})", LIVE_STATUSES):
        last = db.fetch_one("SELECT MAX(ts) AS ts FROM audit_log WHERE run_id = ?", (run["run_id"],))["ts"]
        last = last or run["started_at"]
        if last and datetime.fromisoformat(last) > cutoff:
            continue
        note = f"Run interrupted: no activity for {idle_minutes} minutes"
        open_alerts = db.fetch_all("SELECT alert_id, turns FROM alerts WHERE run_id = ? AND "
                                   "(decision IS NULL OR status = 'AWAITING_SUBMISSION')", (run["run_id"],))
        for alert in open_alerts:
            spent = db.fetch_one("SELECT COALESCE(SUM(cost_usd), 0) AS usd FROM cost_log WHERE alert_id = ?",
                                 (alert["alert_id"],))["usd"]
            tools.finalize_alert(alert["alert_id"], run["run_id"], spent_usd=spent, turns=alert["turns"] or 0,
                                 stop_note=note)
        db.update_run(run["run_id"], status="FAILED", note=note, finished_at=db.now())
        db.audit(run["run_id"], "system", "run_interrupted", {"idle_minutes": idle_minutes})
        graph.run_finished(run["run_id"], "FAILED", note)
        swept.append(run["run_id"])
    return swept


def run_designation(notice_path: str | None = None, backend: str | None = None, run_id: str | None = None,
                    allow_duplicate: bool = False) -> str:
    """Run one designation end to end. backend: "mock", "api" or "agent_sdk" (see config.resolve_backend).

    allow_duplicate re-screens a designation already on the watchlist; only evaluation sets it.
    """
    backend = config.resolve_backend(backend)
    run_id = run_id or f"RUN-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
    with observe.span("designation_run", inputs={"notice": notice_path or "newest file in inbox"},
                      metadata={"run_id": run_id, "backend": backend}, tags=["clearmatch", backend]) as run:
        try:
            return _run_designation(notice_path, backend, run_id, allow_duplicate)
        finally:
            observe.set_outputs(run, run_outcome(run_id))
            url = observe.trace_url(run)
            if url:
                db.update_run(run_id, trace_url=url)


def _run_designation(notice_path: str | None, backend: str, run_id: str, allow_duplicate: bool = False) -> str:
    db.init_db()
    client = llm.make_client(backend == "mock") if backend != "agent_sdk" else None
    db.execute("INSERT OR IGNORE INTO runs (run_id) VALUES (?)", (run_id,))  # the dashboard may pre-create it
    db.update_run(run_id, mode=config.BACKEND_LABELS[backend], status="RUNNING", started_at=db.now())
    run_budget = llm.Budget("designation", config.DESIGNATION_COST_CAP_USD)
    status, note = "COMPLETED", None
    try:
        notice = tools.get_list_update(notice_path)
        db.update_run(run_id, notice_file=notice["file"], notice_received=db.now())
        db.audit(run_id, "agent", "notice_received", {"file": notice["file"]})
        graph.notice_received(run_id, notice["file"])

        entry = intake(client, backend, notice, run_id, run_budget)
        graph.notice_parsed(run_id, entry)
        if entry is None:
            status, note = "ESCALATED_INTAKE", "Notice could not be parsed with confidence; sent to a human"
            return run_id
        unverified = verify_extraction(entry, notice["text"])
        if unverified:
            # A misread DOB or ID could clear the designated person, so nothing unverified reaches the watchlist.
            db.audit(run_id, "agent", "intake_unverified", {"fields": unverified})
            graph.notice_validated(run_id, False, unverified)
            status, note = ("AWAITING_CONFIRMATION",
                            "Some details read from the notice could not be found in it; an officer must confirm them")
            return run_id
        db.audit(run_id, "agent", "intake_verified", None)
        graph.notice_validated(run_id, True)
        status, note = _screen_and_triage(run_id, entry, notice["file"], backend, client, run_budget,
                                          allow_duplicate=allow_duplicate, source_text=notice["text"])
    except llm.KillSwitch:
        status, note = "KILLED", "Kill switch pressed before triage"
    except Exception as e:
        status, note = "FAILED", f"{e.__class__.__name__}: {e}"
        raise
    finally:
        db.update_run(run_id, status=status, note=note, finished_at=db.now())
        db.audit(run_id, "agent", "run_finished",
                 {"status": status, "note": note, "spent_usd": round(run_budget.spent, 6)})
        graph.run_finished(run_id, status, note)
    return run_id


def _prior_run(reference: str, run_id: str) -> str | None:
    """The earlier run that already added this designation to the watchlist, if any."""
    ref = (reference or "").strip()
    if not ref or ref == "UNREFERENCED":
        return None
    row = db.fetch_one("SELECT run_id FROM watchlist WHERE reference = ? AND run_id IS NOT NULL AND run_id != ? "
                       "ORDER BY added_at LIMIT 1", (ref, run_id))
    return row["run_id"] if row else None


def _screen_and_triage(run_id: str, entry: dict, notice_file: str, backend: str, client,
                       run_budget: llm.Budget, allow_duplicate: bool = False,
                       source_text: str = "") -> tuple[str, str | None]:
    """Watchlist, re-screen and triage for an extracted (or officer-entered) designation. Returns (status, note)."""
    prior = None if allow_duplicate else _prior_run(entry.get("reference", ""), run_id)
    if prior:
        db.audit(run_id, "agent", "duplicate_notice", {"reference": entry.get("reference"), "prior_run": prior})
        return "DUPLICATE_NOTICE", f"Designation {entry.get('reference')} was already processed in {prior}"

    entry_id = tools.update_watchlist(entry, notice_file, run_id)
    db.update_run(run_id, list_updated=db.now(), entry_id=entry_id)
    graph.designation_added(run_id, entry_id, source_text)

    def on_batch(done: int, total: int, hits: int) -> None:
        if done == 0:
            graph.screening_started(run_id, total)
        else:
            graph.screening_progress(run_id, done, total, hits)

    with observe.span("rescreen", "tool", inputs={"entry_id": entry_id, "threshold": config.MATCH_THRESHOLD}) as span:
        screen = tools.rescreen_customers(entry_id, run_id, on_batch=on_batch)
        observe.set_outputs(span, {"customers_screened": screen["customers_screened"], "tokens": 0,
                                   "hits": [f"{a['customer_id']} {a['customer_name']}" for a in screen["alerts"]]})
    db.update_run(run_id, rescreen_done=db.now(), customers_screened=screen["customers_screened"])
    for alert in screen["alerts"]:
        graph.customer_matched(run_id, alert)
    # Relationship findings come from stored records, not from the name hits, and go to an officer separately.
    graph.analyse(run_id, entry_id)

    with observe.span("triage", inputs={"alerts": len(screen["alerts"]), "backend": backend}):
        if backend == "agent_sdk":
            from . import sdk_backend

            sdk_backend.triage_all(screen["alerts"], run_id, run_budget)
        else:
            mock = backend == "mock"
            with ThreadPoolExecutor(max_workers=config.TRIAGE_WORKERS) as pool:
                # copy_context carries the open trace into each worker thread
                futures = [pool.submit(contextvars.copy_context().run, triage_alert, client, mock, a, run_id,
                                       run_budget) for a in screen["alerts"]]
                for f in futures:
                    f.result()

    if llm.kill_requested():
        return "KILLED", "Kill switch pressed during triage"
    return "COMPLETED", None


# ---------------------------------------------------------------- manual intake

def intake_draft(run_id: str) -> dict:
    """What the model managed to read from a notice it could not parse with confidence, to pre-fill the form."""
    row = db.fetch_one("SELECT detail FROM audit_log WHERE run_id = ? AND event = 'intake_extracted' "
                       "ORDER BY id DESC LIMIT 1", (run_id,))
    return json.loads(row["detail"]) if row and row["detail"] else {}


def unverified_fields(run_id: str) -> list[str]:
    """The extracted fields the intake check could not find in the notice, for the officer to confirm."""
    row = db.fetch_one("SELECT detail FROM audit_log WHERE run_id = ? AND event = 'intake_unverified' "
                       "ORDER BY id DESC LIMIT 1", (run_id,))
    return json.loads(row["detail"])["fields"] if row and row["detail"] else []


def resume_with_manual_entry(run_id: str, entry: dict, *, officer: str, backend: str | None = None) -> str:
    """Continue a run escalated at intake with the designation a named officer typed in from the notice."""
    entry, backend = claim_manual_intake(run_id, entry, officer=officer, backend=backend)
    return continue_after_manual_intake(run_id, entry, backend)


def claim_manual_intake(run_id: str, entry: dict, *, officer: str, backend: str | None = None) -> tuple[dict, str]:
    """Validate the officer's entry and move the run to RUNNING. Quick: the dashboard calls it before a thread."""
    officer = (officer or "").strip()
    if not officer:
        raise ValueError("A named officer must enter the designation")
    entry = {**entry, "primary_name": (entry.get("primary_name") or "").strip(),
             "aliases": [a.strip() for a in entry.get("aliases", []) if a.strip()],
             "id_numbers": [i.strip() for i in entry.get("id_numbers", []) if i.strip()]}
    if not entry["primary_name"]:
        raise ValueError("The designated person's name is required")
    if not normalise_dob(entry.get("dob", "")) and not entry["id_numbers"]:
        raise ValueError("Enter a readable date of birth or at least one ID number, or screening cannot clear anyone")
    run = db.fetch_one("SELECT status, notice_file FROM runs WHERE run_id = ?", (run_id,))
    if not run or run["status"] not in MANUAL_INTAKE_STATUSES:
        raise ValueError(f"{run_id} is not waiting for manual intake")
    blocker = start_blocker()
    if blocker:
        raise ValueError(blocker)
    if not db.update_run_if(run_id, MANUAL_INTAKE_STATUSES, status="RUNNING", note=None):
        raise ValueError(f"{run_id} is not waiting for manual intake")

    backend = config.resolve_backend(backend)
    db.update_run(run_id, mode=config.BACKEND_LABELS[backend])
    db.audit(run_id, officer, "manual_intake", {k: entry.get(k) for k in (
        "primary_name", "aliases", "dob", "nationality", "id_numbers", "list_name", "reference")})
    return entry, backend


def continue_after_manual_intake(run_id: str, entry: dict, backend: str) -> str:
    """Watchlist, re-screen and triage for a claimed manual entry. Slow: runs the agents."""
    run = db.fetch_one("SELECT notice_file FROM runs WHERE run_id = ?", (run_id,))
    client = llm.make_client(backend == "mock") if backend != "agent_sdk" else None
    run_budget = llm.Budget("designation", config.DESIGNATION_COST_CAP_USD)
    status, note = "COMPLETED", None
    with observe.span("designation_resume", inputs={"run_id": run_id},
                      metadata={"run_id": run_id, "backend": backend}, tags=["clearmatch", backend]):
        try:
            status, note = _screen_and_triage(run_id, entry, run["notice_file"] or "", backend, client, run_budget)
        except llm.KillSwitch:
            status, note = "KILLED", "Kill switch pressed before triage"
        except Exception as e:
            status, note = "FAILED", f"{e.__class__.__name__}: {e}"
            raise
        finally:
            db.update_run(run_id, status=status, note=note, finished_at=db.now())
            db.audit(run_id, "agent", "run_finished",
                     {"status": status, "note": note, "spent_usd": round(run_budget.spent, 6)})
            graph.run_finished(run_id, status, note)
    return run_id
