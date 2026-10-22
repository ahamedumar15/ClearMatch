"""One alert as a case: who is who side by side, the agent's reasoning, what would resolve it, the officer's decision."""
import json
import pandas as pd
import streamlit as st

from clearmatch import cases, db, tools
from clearmatch.matching import field_comparison
from clearmatch.ui import labels
from clearmatch.ui import workflow_view as wf

RESULT_LABEL = {"match": "✓ match", "similar": "≈ similar name", "partial": "≈ close, check",
                "mismatch": "✗ different", "missing": "– missing"}
OFFICER_BUTTONS = {
    "approve_freeze": ("Approve freeze", "primary"),
    "reject_freeze": ("Reject recommendation", "secondary"),
    "confirm_clear": ("Close as false positive", "secondary"),
    "freeze": ("Freeze account", "primary"),
    "request_info": ("Request more information", "secondary"),
}


def officer_name() -> str:
    return (st.session_state.get("officer") or "").strip()


def officer_panel(a: dict) -> None:
    """The decisions a named officer can take on this alert in its current status."""
    actions = [k for k, (allowed, _, _) in cases.OFFICER_ACTIONS.items() if a["status"] in allowed]
    officer = officer_name()
    st.markdown("**Your decision**")
    if not officer:
        st.info("Enter your name in the sidebar to decide this alert. Every decision is recorded against it.")
    needs_note = any(cases.OFFICER_ACTIONS[k][2] for k in actions)
    note = st.text_area("Note for the audit trail", key=f"note_{a['alert_id']}",
                        placeholder="Required unless you approve the agent's freeze recommendation" if needs_note
                        else "Optional")
    cols = st.columns(len(actions))
    for col, action in zip(cols, actions):
        label, kind = OFFICER_BUTTONS[action]
        if col.button(label, type=kind, key=f"{action}_{a['alert_id']}", width="stretch", disabled=not officer):
            try:
                cases.officer_decide(a["alert_id"], action, officer=officer, note=note)
            except ValueError as e:
                st.error(str(e))
            else:
                st.rerun()


def render_case(alert_id: str) -> None:
    a = db.fetch_one("SELECT * FROM alerts WHERE alert_id = ?", (alert_id,))
    customer = tools.get_kyc(a["customer_id"])
    entry = tools.get_sanctions_entry(a["entry_id"])

    st.markdown(f"#### {customer['full_name']} · {customer['customer_id']}")
    st.caption(f"{labels.alert_status(a['status'])} · risk "
               f"{a['risk_score'] if a['risk_score'] is not None else '-'} · against {entry['primary_name']} "
               f"({entry['reference']}) · case {alert_id}")

    rows = field_comparison(customer, entry, a["match_score"] or 0)
    table = pd.DataFrame(rows)
    table["result"] = table["result"].map(RESULT_LABEL)
    st.dataframe(table, hide_index=True, width="stretch",
                 column_config={"field": "", "customer": "Customer (KYC)", "designated": "Designated person",
                                "result": "Result"})

    if a["reason"]:
        st.markdown(f"**Agent's reasoning:** {a['reason']}")
        for item in json.loads(a["evidence"] or "[]"):
            st.markdown(f"- {item}")
    if a["policy_override"]:
        st.warning(a["policy_override"])
    if a["cap_hit"]:
        st.error("The agent stopped at a safety limit before deciding, so this alert needs a human decision.")

    if a["status"] in cases.AWAITING_OFFICER:
        hints = cases.resolution_hints(customer, entry)
        if hints:
            st.markdown("**What would resolve this**")
            for h in hints:
                st.markdown(f"- {h}")
        officer_panel(a)
    elif a["approver"]:
        st.success(f"{labels.alert_status(a['status'])} by {a['approver']} on "
                   f"{labels.when(a['approved_at'])}. {a['approval_note'] or ''}")

    draft = cases.fiu_report_draft(alert_id)
    if draft:
        st.download_button("Download FIU report draft", draft, file_name=f"FIU-report-draft-{alert_id}.txt",
                           mime="text/plain", key=f"report_{alert_id}")

    with st.expander("Customer record"):
        st.table(pd.DataFrame({"field": ["Address", "Occupation", "Account opened", "Risk tier", "Account status"],
                               "value": [customer["address"], customer["occupation"], customer["account_opened"],
                                         customer["risk_tier"], customer["account_status"]]}).set_index("field"))
    with st.expander("Case history"):
        wf.agent_trace(alert_id)
