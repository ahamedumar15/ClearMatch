"""Runs: each FIU notice received, its pipeline live, its alerts, and manual intake when a notice is unreadable."""
import threading
import traceback

import pandas as pd
import streamlit as st

from clearmatch import agent, cases, db, watch
from clearmatch.ui import case_view, labels
from clearmatch.ui import workflow_view as wf

RUN_BADGE = {"RUNNING": "blue", "STARTING": "blue", "COMPLETED": "green", "KILLED": "red", "FAILED": "red",
             "ESCALATED_INTAKE": "orange", "AWAITING_CONFIRMATION": "orange", "DUPLICATE_NOTICE": "gray"}

st.header("Runs")
marks = ",".join("?" * len(cases.AWAITING_OFFICER))
runs = db.fetch_all(
    "SELECT r.run_id, r.status, r.mode, r.started_at, r.notice_file, r.source, "
    f"(SELECT COUNT(*) FROM alerts a WHERE a.run_id = r.run_id AND a.status IN ({marks})) AS awaiting "
    "FROM runs r ORDER BY r.started_at DESC", cases.AWAITING_OFFICER)
watcher_on = watch.is_on()


def watch_for_new_runs(newest: str | None) -> None:
    """While the inbox watcher is on, reload when it starts a run. Follow it if the newest run was on screen."""
    latest = db.fetch_one("SELECT run_id FROM runs ORDER BY started_at DESC LIMIT 1")
    if latest and latest["run_id"] != newest:
        if newest is None or st.session_state.get("run_pick") == newest:
            st.session_state.follow_run = latest["run_id"]
        else:
            st.session_state.new_run_toast = latest["run_id"]
        st.rerun(scope="app")


if not runs:
    st.info("No runs yet. Pick an FIU notice in the sidebar and press **Receive notice and run agent**"
            + (", or drop one in the inbox." if watcher_on else "."))
    if watcher_on:
        st.fragment(run_every=3)(watch_for_new_runs)(None)
    st.stop()

run_ids = [r["run_id"] for r in runs]
if st.session_state.get("follow_run") in run_ids:  # set before the selectbox exists, so Streamlit allows it
    st.session_state.run_pick = st.session_state.pop("follow_run")
if st.session_state.get("new_run_toast") in run_ids:
    st.toast(f"New run from the inbox: {st.session_state.pop('new_run_toast')}", icon=":material/inbox:")
if st.session_state.get("run_pick") not in run_ids:
    st.session_state.run_pick = run_ids[0]
by_id = {r["run_id"]: r for r in runs}
run_id = st.selectbox(
    "Run", run_ids, key="run_pick",
    format_func=lambda r: f"{by_id[r]['notice_file'] or r}  ·  {labels.when(by_id[r]['started_at'])}  ·  "
                          f"{labels.run_status(by_id[r]['status'])}"
                          + ("  ·  from the inbox" if by_id[r]["source"] == "inbox" else "")
                          + (f"  ·  {by_id[r]['awaiting']} awaiting officer" if by_id[r]["awaiting"] else ""))


# ---------------------------------------------------------------- manual intake

def _continue_quietly(run_id: str, entry: dict, backend: str) -> None:
    try:
        agent.continue_after_manual_intake(run_id, entry, backend)
    except Exception:
        traceback.print_exc()


def manual_intake_form(run_id: str, status: str) -> None:
    """An officer types in the designation (unreadable notice) or confirms what the agent read (details not found)."""
    draft = agent.intake_draft(run_id)
    unverified = agent.unverified_fields(run_id) if status == "AWAITING_CONFIRMATION" else []
    if unverified:
        st.markdown("**Confirm the designation against the notice**")
        st.caption("Some details the agent read could not be found in the notice, so nothing has been added to the "
                   "watchlist yet. Check them against the original and correct them; a name and a date of birth or "
                   "ID number are required. Your name is recorded against the entry.")
        st.caption(f"Not found in the notice: {labels.extracted_fields(unverified)}")
    else:
        st.markdown("**Enter the designation from the notice**")
        st.caption("The agent could not read this notice with confidence. Type the details from the original; "
                   "a name and a date of birth or ID number are required. Your name is recorded against the entry.")
        if draft.get("problems"):
            st.caption(f"What the agent found: {draft['problems']}")

    def label(text: str, field: str) -> str:
        return f"{text} · check" if field in unverified else text

    c1, c2 = st.columns(2)
    name = c1.text_input(label("Full name of the designated person", "primary_name"),
                         value=draft.get("primary_name", ""), key="mi_name")
    aliases = c2.text_input(label("Also known as (comma separated)", "aliases"),
                            value=", ".join(draft.get("aliases", [])), key="mi_aliases")
    dob = c1.text_input(label("Date of birth (e.g. 22/08/1971 or 1971)", "dob"), value=draft.get("dob", ""),
                        key="mi_dob")
    ids = c2.text_input(label("Passport or national ID numbers (comma separated)", "id_numbers"),
                        value=", ".join(draft.get("id_numbers", [])), key="mi_ids")
    nationality = c1.text_input("Nationality", value=draft.get("nationality", ""), key="mi_nationality")
    reference = c2.text_input(label("Designation reference", "reference"), value=draft.get("reference", ""),
                              key="mi_reference")
    officer = case_view.officer_name()
    if not officer:
        st.info("Enter your name in the sidebar to enter the designation.")
    if st.button("Screen the book with this designation", type="primary", disabled=not officer, key="mi_submit"):
        entry = {"primary_name": name, "aliases": aliases.split(","), "dob": dob, "nationality": nationality,
                 "id_numbers": ids.split(","), "list_name": draft.get("list_name", ""), "reference": reference}
        try:
            entry, backend = agent.claim_manual_intake(run_id, entry, officer=officer,
                                                       backend=st.session_state.get("backend"))
        except ValueError as e:
            st.error(str(e))
        else:
            threading.Thread(target=_continue_quietly, args=(run_id, entry, backend), daemon=True).start()
            st.rerun(scope="app")


# ---------------------------------------------------------------- live view

def live_view(run_id: str) -> None:
    run = db.fetch_one("SELECT * FROM runs WHERE run_id = ?", (run_id,))
    if not run:
        st.info("Starting the agent...")
        return
    if st.session_state.get("polling") and run["status"] not in agent.LIVE_STATUSES:
        st.rerun(scope="app")  # the run just finished: swap to the static view, which stops refreshing
    alerts = db.fetch_all("SELECT * FROM alerts WHERE run_id = ? ORDER BY alert_id", (run_id,))

    badge = (":orange-badge[Mock: rule-based stand-in for the AI]" if run["mode"] == "MOCK"
             else f":green-badge[{run['mode'] or 'Live'}]")
    status = f":{RUN_BADGE.get(run['status'], 'gray')}-badge[{labels.run_status(run['status'])}]"
    st.markdown(f"### {run['notice_file'] or 'Notice'} &nbsp; {badge} {status}")
    if run["note"]:
        st.warning(run["note"])
    if run["status"] in agent.MANUAL_INTAKE_STATUSES:
        manual_intake_form(run_id, run["status"])

    wf.pipeline(run, alerts)

    count = lambda pred: sum(1 for a in alerts if pred(a))  # noqa: E731
    s = st.columns(7)
    s[0].metric("Customers re-screened", run["customers_screened"] or 0)
    s[1].metric("Name hits", len(alerts))
    s[2].metric("Cleared", count(lambda a: a["decision"] == "CLEAR"))
    s[3].metric("Escalated", count(lambda a: a["decision"] == "ESCALATE"))
    s[4].metric("Awaiting officer", count(lambda a: a["status"] in cases.AWAITING_OFFICER))
    s[5].metric("Frozen", count(lambda a: a["status"] == "FREEZE_APPROVED"))
    s[6].metric("Notice to recommendation",
                labels.elapsed(run["notice_received"], run["recommendation_submitted"]) or "-")

    tab_flow, tab_alerts, tab_case, tab_audit = st.tabs(["Workflow", "Alerts", "Case", "Audit trail"])
    with tab_flow:
        left, right = st.columns([3, 2])
        with left:
            st.markdown("**Name hits** · an agent reviews each one")
            wf.agent_lanes(alerts)
        with right:
            st.markdown("**Live activity**")
            wf.activity_feed(run_id)

    with tab_alerts:
        if alerts:
            df = pd.DataFrame(alerts)[["alert_id", "customer_id", "customer_name", "matched_name", "match_score",
                                       "decision", "status", "risk_score", "approver"]]
            df["decision"] = df["decision"].map(labels.decision)
            df["status"] = df["status"].map(labels.alert_status)
            st.dataframe(df, hide_index=True, width="stretch",
                         column_config={"alert_id": "Case", "customer_id": "Customer ID", "customer_name": "Customer",
                                        "matched_name": "Matched name",
                                        "match_score": st.column_config.NumberColumn("Name match", format="%.1f"),
                                        "decision": "Agent's decision", "status": "Status",
                                        "risk_score": st.column_config.ProgressColumn("Risk", min_value=0,
                                                                                      max_value=100, format="%d"),
                                        "approver": "Officer"})
        else:
            st.caption("No alerts yet.")

    with tab_case:
        if alerts:
            order = sorted(alerts, key=lambda a: (a["status"] not in cases.AWAITING_OFFICER,
                                                  a["status"] != "PENDING_APPROVAL", a["alert_id"]))
            options = {a["alert_id"]: f"{a['customer_name']} · {labels.alert_status(a['status'])} · {a['alert_id']}"
                       for a in order}
            alert_id = st.selectbox("Alert", list(options), format_func=options.get, key=f"alert_pick_{run_id}")
            case_view.render_case(alert_id)
        else:
            st.caption("No alerts yet.")

    with tab_audit:
        trail = db.fetch_all("SELECT ts, actor, event, alert_id, detail FROM audit_log WHERE run_id = ? ORDER BY id DESC",
                             (run_id,))
        rows = [{"time": labels.when(r["ts"]), "who": labels.actor(r["actor"]), "alert": r["alert_id"] or "",
                 "what happened": wf.describe(r["event"], wf._detail(r["detail"]))[0]} for r in trail]
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")


_live = by_id[run_id]["status"] in agent.LIVE_STATUSES
st.session_state.polling = _live
(st.fragment(run_every=2)(live_view) if _live else st.fragment(live_view))(run_id)
if not _live and watcher_on:  # a live run already refreshes the page, and no other run can start meanwhile
    st.fragment(run_every=3)(watch_for_new_runs)(run_ids[0])
