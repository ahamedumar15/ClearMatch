"""Workflow view for the ClearMatch dashboard: the pipeline as it runs.

Pipeline stages light up from the run's timestamps, every alert shows as a card, the activity feed
narrates what just happened, and each alert has a step-by-step case history.
"""
import html
import json

import streamlit as st

from clearmatch import config, db
from clearmatch.ui import labels

# Status colours. Each carries white text at 5.8:1 or better (WCAG AA), and is only ever used as a
# fill behind white text, never as text on the page, so it reads the same in light and dark themes.
GREEN, BLUE, GREY, RED, AMBER = "#1E6E3F", "#1A5CB8", "#5B6577", "#B42318", "#8A5000"
PURPLE, TEAL, NAVY = "#5B3F8F", "#0B6563", "#34495E"
STATE_COLOUR = {"done": GREEN, "running": BLUE, "waiting": GREY, "stopped": RED, "escalated": AMBER}
STATE_LABEL = {"done": "Done", "running": "In progress", "waiting": "Waiting", "stopped": "Stopped",
               "escalated": "Needs review"}
DECISION_COLOUR = {"CLEAR": GREEN, "ESCALATE": AMBER, "RECOMMEND_FREEZE": RED}
OFFICER_STATUS_COLOUR = {"PENDING_APPROVAL": RED, "FREEZE_APPROVED": RED, "FREEZE_REJECTED": GREEN,
                         "CLEARED_BY_OFFICER": GREEN, "INFO_REQUESTED": AMBER}
LIVE = ("STARTING", "RUNNING")

CSS = """<style>
.cm-flow{display:flex;gap:6px;align-items:stretch;flex-wrap:wrap;margin:4px 0 10px}
.cm-stage{flex:1 1 170px;min-width:150px;border:1px solid rgba(128,128,128,.3);border-top:5px solid var(--c);
  border-radius:10px;padding:10px 12px;background:rgba(128,128,128,.05)}
.cm-k{font-size:12px;opacity:.7}
.cm-t{font-weight:700;font-size:16px;margin:2px 0 6px}
.cm-m{font-size:13px;line-height:1.5}
.cm-m b{font-weight:600}
.cm-arrow{align-self:center;opacity:.45;font-size:22px}
.cm-pill{display:inline-block;font-size:12px;font-weight:600;padding:2px 9px;line-height:1.5;
  border-radius:999px;background:var(--c);color:#fff;margin:0 4px 4px 0}
.cm-run .cm-pill,.cm-chip.cm-run{animation:cm-pulse 1.2s ease-in-out infinite}
@keyframes cm-pulse{50%{opacity:.55}}
.cm-bar{height:6px;border-radius:3px;background:rgba(128,128,128,.25);overflow:hidden;margin:4px 0}
.cm-bar>div{height:100%;background:var(--c)}
.cm-band{border:1px dashed rgba(128,128,128,.5);border-radius:10px;padding:8px 12px;font-size:13px;
  display:flex;gap:18px;flex-wrap:wrap;align-items:center}
.cm-band .cm-tag{font-size:12px;font-weight:600;padding:2px 9px;border-radius:999px;background:#34495E;color:#fff}
.cm-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:8px}
.cm-chip{border:1px solid rgba(128,128,128,.3);border-left:5px solid var(--c);border-radius:10px;padding:8px 12px;
  font-size:13px;line-height:1.5;background:rgba(128,128,128,.04)}
.cm-chip .cm-n{font-weight:600;font-size:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.cm-sub{opacity:.75}
.cm-feed,.cm-trace{list-style:none;margin:0;padding:0;font-size:13px}
.cm-feed li,.cm-trace li{display:flex;gap:10px;padding:5px 0;border-bottom:1px solid rgba(128,128,128,.15)}
.cm-dot{flex:none;width:10px;height:10px;border-radius:50%;background:var(--c);margin-top:4px}
.cm-time{flex:none;opacity:.65;font-variant-numeric:tabular-nums;width:64px}
.cm-who{flex:none;opacity:.8;width:96px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
@media (max-width:700px){.cm-arrow{display:none}}
@media (prefers-reduced-motion:reduce){.cm-run .cm-pill,.cm-chip.cm-run{animation:none}}
</style>"""


def _e(value) -> str:
    return html.escape(str(value if value is not None else ""))


def _after(t0: str | None, t1: str | None) -> str:
    took = labels.elapsed(t0, t1)
    return f"{took} after the notice" if took else ""


def _pill(text: str, colour: str) -> str:
    return f'<span class="cm-pill" style="--c:{colour}">{_e(text)}</span>'


def _stage(state: str, kicker: str, title: str, lines: list[str], bar: float | None = None) -> str:
    colour = STATE_COLOUR[state]
    bar_html = f'<div class="cm-bar"><div style="width:{bar * 100:.0f}%"></div></div>' if bar is not None else ""
    body = "".join(f'<div class="cm-m">{line}</div>' for line in lines)
    run_cls = " cm-run" if state == "running" else ""
    return (f'<div class="cm-stage{run_cls}" style="--c:{colour}"><span class="cm-pill">{STATE_LABEL[state]}</span>'
            f'<div class="cm-k">{_e(kicker)}</div><div class="cm-t">{_e(title)}</div>{bar_html}{body}</div>')


# ---------------------------------------------------------------- pipeline

def pipeline(run: dict, alerts: list[dict]) -> None:
    live = run["status"] in LIVE
    stopped = run["status"] in ("KILLED", "FAILED")
    t0 = run["notice_received"]
    entry = (db.fetch_one("SELECT primary_name FROM watchlist WHERE entry_id = ?", (run["entry_id"],))
             if run["entry_id"] else None)

    # 1 notice
    s1 = "done" if t0 else ("running" if live else "waiting")
    st1 = _stage(s1, "Step 1 · Input", "FIU notice", [_e(run["notice_file"] or "Waiting for a notice"),
                                                       f"Received {labels.clock(t0)}" if t0 else ""])

    # 2 intake
    duplicate = run["status"] == "DUPLICATE_NOTICE"
    if run["list_updated"] or duplicate:
        s2 = "done"
    elif run["status"] in ("ESCALATED_INTAKE", "AWAITING_CONFIRMATION"):
        s2 = "escalated"
    elif t0 and live:
        s2 = "running"
    else:
        s2 = "stopped" if stopped and t0 else "waiting"
    intake_lines = [f"<b>{_e(entry['primary_name'])}</b> added to the watchlist" if entry else
                    "Already on the watchlist; nothing to re-screen" if duplicate else
                    "Details not found in the notice; an officer must confirm them"
                    if run["status"] == "AWAITING_CONFIRMATION" else
                    ("Notice unreadable; an officer must enter the designation" if s2 == "escalated"
                     else "Reading the designation")]
    if run["list_updated"]:
        intake_lines.append(_after(t0, run["list_updated"]))
    st2 = _stage(s2, "Step 2 · AI", "Read the designation", intake_lines)

    # 3 re-screen
    if run["rescreen_done"]:
        s3 = "done"
    elif run["list_updated"]:
        s3 = "running" if live else "stopped"
    else:
        s3 = "waiting"
    screen_lines = ([f"<b>{run['customers_screened'] or 0}</b> customers screened, "
                     f"<b>{len(alerts)}</b> name match{'' if len(alerts) == 1 else 'es'}",
                     _after(t0, run["rescreen_done"])]
                    if run["rescreen_done"] else ["Matching names, including spelling variants"])
    st3 = _stage(s3, "Step 3 · Rules", "Re-screen customers", screen_lines)

    # 4 triage
    decided = [a for a in alerts if a["decision"]]
    if not run["rescreen_done"]:
        s4 = "waiting"
    elif live and len(decided) < len(alerts):
        s4 = "running"
    elif stopped and len(decided) < len(alerts):
        s4 = "stopped"
    else:
        s4 = "done" if not live else "running"
    count = lambda d: sum(1 for a in alerts if a["decision"] == d)  # noqa: E731
    in_review = sum(1 for a in alerts if a["status"] == "IN_REVIEW")
    triage_lines = [
        f"<b>{len(decided)} of {len(alerts)}</b> decided" + (f" · {in_review} in review" if in_review else ""),
        f"{_pill(str(count('CLEAR')) + ' cleared', GREEN)}"
        f"{_pill(str(count('ESCALATE')) + ' escalated', AMBER)}"
        f"{_pill(str(count('RECOMMEND_FREEZE')) + ' freeze recommended', RED)}",
    ] if alerts else (["No name matches to review"] if run["rescreen_done"] else ["Waiting for name matches"])
    st4 = _stage(s4, "Step 4 · AI agents", "Review each alert", triage_lines,
                 bar=(len(decided) / len(alerts)) if alerts else None)

    # 5 human decision: freeze recommendations and escalations
    for_officer = [a for a in alerts if a["decision"] in ("RECOMMEND_FREEZE", "ESCALATE")]
    pending = sum(1 for a in for_officer if a["status"] in ("PENDING_APPROVAL", "ESCALATED", "INFO_REQUESTED"))
    frozen = sum(1 for a in for_officer if a["status"] == "FREEZE_APPROVED")
    closed = sum(1 for a in for_officer if a["status"] in ("FREEZE_REJECTED", "CLEARED_BY_OFFICER"))
    if pending:
        s5 = "running"
    elif for_officer:
        s5 = "done"
    else:
        s5 = "done" if run["rescreen_done"] and not live and not stopped else "waiting"
    approval_lines = ([f"<b>{pending}</b> awaiting review · {frozen} frozen · {closed} closed",
                       f"First freeze recommended {_after(t0, run['recommendation_submitted'])}"
                       if run["recommendation_submitted"] else ""]
                      if for_officer else ["Nothing needs a decision" if s5 == "done" else "Waiting for the agents"])
    approval_lines.append("Only an officer can freeze funds")
    st5 = _stage(s5, "Step 5 · Human", "Compliance Officer", [line for line in approval_lines if line])

    arrow = '<div class="cm-arrow">›</div>'
    st.html(CSS + f'<div class="cm-flow">{arrow.join([st1, st2, st3, st4, st5])}</div>')
    control_band(run, alerts)


def control_band(run: dict, alerts: list[dict]) -> None:
    """Safety state only: the kill switch, and agents a safety limit stopped (those alerts went to a human)."""
    stopped = sum(1 for a in alerts if a["cap_hit"])
    kill = "On: all agents stopped" if config.KILL_FILE.exists() else "Off"
    trace = (f'<a href="{_e(run["trace_url"])}" target="_blank">Open trace ↗</a>' if run.get("trace_url") else "")
    st.html(CSS + (
        f'<div class="cm-band"><span class="cm-tag">Safety</span>'
        f'<span>Kill switch: <b>{kill}</b></span>'
        f'<span>Agents stopped at a safety limit: <b>{stopped}</b>'
        f'{" (their alerts went to an officer)" if stopped else ""}</span><span>{trace}</span></div>'))


# ---------------------------------------------------------------- agents

def agent_lanes(alerts: list[dict]) -> None:
    if not alerts:
        st.caption("Alerts appear here once the re-screen finds name matches.")
        return
    chips = []
    for a in alerts:
        colour = OFFICER_STATUS_COLOUR.get(a["status"]) or DECISION_COLOUR.get(a["decision"]) or (
            BLUE if a["status"] == "IN_REVIEW" else GREY)
        run_cls = " cm-run" if a["status"] == "IN_REVIEW" else ""
        risk = f" · risk {a['risk_score']}" if a["risk_score"] is not None else ""
        chips.append(
            f'<div class="cm-chip{run_cls}" style="--c:{colour}">'
            f'<div class="cm-n">{_e(a["customer_name"])}</div>'
            f'<div class="cm-sub">{_e(a["customer_id"])} · name match {a["match_score"]:.0f}{risk}</div>'
            f'<div>{_pill(labels.alert_status(a["status"]), colour)}</div></div>')
    st.html(CSS + f'<div class="cm-grid">{"".join(chips)}</div>')


# ---------------------------------------------------------------- narration

TOOL_WORDS = {"get_kyc": "Read the customer's KYC record", "get_sanctions_entry": "Read the watchlist entry",
              "write_decision": "Recorded its decision", "submit_for_approval": "Sent the alert to the officer queue"}


def describe(event: str, detail: dict) -> tuple[str, str]:
    """Plain-language line and colour for one audit event."""
    if event.startswith("tool:"):
        return TOOL_WORDS.get(event[5:], f"called {event[5:]}"), TEAL
    if event.startswith("tool_error:"):
        return f"Could not {event[11:].replace('_', ' ')}: {detail.get('error', '')}", RED
    note = lambda d: f": {d['note']}" if d.get("note") else ""  # noqa: E731
    text = {
        "notice_picked_up": lambda d: (f"Picked up from the inbox: {d.get('file')}", NAVY),
        "notice_received": lambda d: (f"FIU notice received: {d.get('file')}", NAVY),
        "intake_extracted": lambda d: (f"Read the designation of {d.get('primary_name') or 'no one'} "
                                       f"(confidence {d.get('parse_confidence')})", PURPLE),
        "intake_escalated": lambda d: (f"Notice sent to an officer: {d.get('why')}", AMBER),
        "intake_verified": lambda d: ("Checked every detail read against the notice", GREEN),
        "intake_unverified": lambda d: (f"Not found in the notice: {labels.extracted_fields(d.get('fields', []))}; "
                                        "sent to an officer to confirm", AMBER),
        "watchlist_updated": lambda d: (f"Added {d.get('name') or d.get('entry_id')} to the watchlist", GREEN),
        "rescreen_done": lambda d: (f"Re-screened {d.get('customers')} customers: {d.get('hits')} name matches", GREEN),
        "triage_started": lambda d: ("Agent started its review", BLUE),
        "decision_written": lambda d: (f"Decided: {labels.decision(d.get('decision'))} (risk {d.get('risk_score')})"
                                       + (", changed by policy" if d.get("policy_override") else ""),
                                       DECISION_COLOUR.get(d.get("decision"), GREY)),
        "submitted_for_approval": lambda d: ("Sent the freeze recommendation to an officer", RED),
        "submitted_on_agent_behalf": lambda d: ("System sent the freeze recommendation to an officer", AMBER),
        "cap_hit": lambda d: ("Agent stopped at a safety limit", RED),
        "auto_escalated": lambda d: (f"Sent to an officer: {d.get('reason')}", AMBER),
        "output_truncated": lambda d: ("Agent's answer was cut off", AMBER),
        "kill_switch_pressed": lambda d: ("Kill switch turned on: all agents stopped", RED),
        "kill_switch_released": lambda d: ("Kill switch turned off", GREY),
        "kill_switch_honoured": lambda d: ("Stopped by the kill switch", RED),
        "freeze_approved": lambda d: ("Approved the freeze", RED),
        "freeze_rejected": lambda d: ("Rejected the freeze recommendation", GREEN),
        "officer_approve_freeze": lambda d: (f"Approved the freeze{note(d)}", RED),
        "officer_reject_freeze": lambda d: (f"Rejected the freeze{note(d)}", GREEN),
        "officer_confirm_clear": lambda d: (f"Cleared as a false positive{note(d)}", GREEN),
        "officer_freeze": lambda d: (f"Froze the account{note(d)}", RED),
        "officer_request_info": lambda d: (f"Requested more information{note(d)}", AMBER),
        "account_frozen": lambda d: (f"Account {d.get('customer_id')} marked Frozen", RED),
        "dob_unreadable": lambda d: (f"Date of birth unreadable ({d.get('extracted')}); treated as not recorded", AMBER),
        "run_interrupted": lambda d: ("Run interrupted; open alerts sent to an officer", RED),
        "run_finished": lambda d: (f"Run finished: {labels.run_status(d.get('status'))}", NAVY),
        "api_error": lambda d: (f"AI call failed: {str(d.get('error'))[:120]}", RED),
        "sdk_error": lambda d: (f"Agent stopped early ({d.get('subtype')})", AMBER),
        "internal_error": lambda d: (f"Internal error: {str(d.get('error'))[:120]}", RED),
    }.get(event)
    return text(detail) if text else (event.replace("_", " ").capitalize(), GREY)


def _detail(raw: str | None) -> dict:
    try:
        value = json.loads(raw) if raw else {}
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def activity_feed(run_id: str, limit: int = 16) -> None:
    rows = db.fetch_all("SELECT ts, actor, event, alert_id, detail FROM audit_log WHERE run_id = ? "
                        "AND event != 'sdk_result' ORDER BY id DESC LIMIT ?", (run_id, limit))
    if not rows:
        st.caption("No activity yet.")
        return
    items = []
    for r in rows:
        text, colour = describe(r["event"], _detail(r["detail"]))
        who = f"Alert {r['alert_id'][-3:]}" if r["alert_id"] else labels.actor(r["actor"])
        items.append(f'<li style="--c:{colour}"><span class="cm-dot"></span><span class="cm-time">{labels.clock(r["ts"])}</span>'
                     f'<span class="cm-who">{_e(who)}</span><span>{_e(text)}</span></li>')
    st.html(CSS + f'<ul class="cm-feed">{"".join(items)}</ul>')


def agent_trace(alert_id: str) -> None:
    """Every step taken on one alert: what the agent read, what it decided, and every officer action."""
    steps = []
    for r in db.fetch_all("SELECT * FROM audit_log WHERE alert_id = ? AND event != 'sdk_result' ORDER BY id", (alert_id,)):
        text, colour = describe(r["event"], _detail(r["detail"]))
        steps.append((r["ts"], colour, labels.actor(r["actor"]), text))
    if not steps:
        st.caption("No steps yet.")
        return
    items = "".join(f'<li style="--c:{colour}"><span class="cm-dot"></span><span class="cm-time">{labels.clock(ts)}</span>'
                    f'<span class="cm-who">{_e(who)}</span><span>{_e(text)}</span></li>'
                    for ts, colour, who, text in steps)
    st.html(CSS + f'<ul class="cm-trace">{items}</ul>')
