"""Officer queue: every alert and graph finding waiting for a Compliance Officer, across all runs, most urgent first."""
import pandas as pd
import streamlit as st

from clearmatch import cases
from clearmatch.graph import analysis, service, store
from clearmatch.ui import case_view, finding_view, labels


def _age(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes} min"
    if minutes < 48 * 60:
        return f"{minutes // 60} h"
    return f"{minutes // (24 * 60)} days"


def alerts_section() -> None:
    queue = cases.officer_queue()
    if not queue:
        st.success("Nothing is waiting for a Compliance Officer among screening alerts.")
        st.caption("Receive an FIU notice from the sidebar. Freeze recommendations and escalations land here.")
        return
    st.caption(f"{len(queue)} waiting · freeze recommendations first, then the longest waiting")
    table = pd.DataFrame(queue)
    table["status"] = table["status"].map(labels.alert_status)
    table["waiting"] = table["waiting_minutes"].map(_age)
    st.dataframe(table[["alert_id", "customer_name", "designated_name", "status", "risk_score", "match_score", "waiting",
                        "reference"]],
                 hide_index=True, width="stretch",
                 column_config={"alert_id": "Case", "customer_name": "Customer", "designated_name": "Designated person",
                                "status": "Status",
                                "match_score": st.column_config.NumberColumn("Name match", format="%.0f"),
                                "risk_score": st.column_config.ProgressColumn("Risk", min_value=0, max_value=100,
                                                                              format="%d"),
                                "waiting": "Waiting", "reference": "Designation"})

    options = {q["alert_id"]: f"{q['customer_name']} · {labels.alert_status(q['status'])} · {q['alert_id']}"
               for q in queue}
    alert_id = st.selectbox("Open case", list(options), format_func=options.get, key="queue_pick")
    st.divider()
    case_view.render_case(alert_id)


def findings_section() -> None:
    waiting = service.findings(statuses=("OPEN", "INFO_REQUESTED"))
    if not waiting:
        st.caption("No relationship finding is waiting. They appear when stored records link a customer to a "
                   "designated person (see Graph Intelligence).")
        return
    st.caption(f"{len(waiting)} waiting · potential relationships from the records, separate from screening alerts")
    names = {n: rec["label"] for n, rec in store.nodes([f["customer_node"] for f in waiting]
                                                       + [f["designated_node"] for f in waiting]).items()}
    table = pd.DataFrame([{"finding": f["finding_id"], "customer": names.get(f["customer_node"], f["customer_id"]),
                           "designated person": names.get(f["designated_node"], ""),
                           "type": analysis.FINDING_TYPES[f["finding_type"]], "steps": f["path_length"],
                           "evidence": labels.EVIDENCE_COMPLETENESS[f["evidence_completeness"]],
                           "status": labels.finding_status(f["status"])} for f in waiting])
    st.dataframe(table, hide_index=True, width="stretch")
    ids = [f["finding_id"] for f in waiting]
    fid = st.selectbox("Open finding", ids, key="queue_finding_pick",
                       format_func=lambda i: f"{table.loc[ids.index(i), 'customer']} · {table.loc[ids.index(i), 'type']}")
    st.divider()
    finding_view.render_finding(fid, key="queue")


st.header("Officer queue")
tab_alerts, tab_findings = st.tabs([f"Screening alerts ({len(cases.officer_queue())})",
                                    f"Relationship findings ({len(service.findings(statuses=('OPEN', 'INFO_REQUESTED')))})"])
with tab_alerts:
    alerts_section()
with tab_findings:
    findings_section()
