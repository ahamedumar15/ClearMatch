"""Officer queue: every alert waiting for a Compliance Officer, across all runs, most urgent first."""
import pandas as pd
import streamlit as st

from clearmatch import cases
from clearmatch.ui import case_view, labels


def _age(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes} min"
    if minutes < 48 * 60:
        return f"{minutes // 60} h"
    return f"{minutes // (24 * 60)} days"


st.header("Officer queue")
queue = cases.officer_queue()
if not queue:
    st.success("Nothing is waiting for a Compliance Officer.")
    st.caption("Receive an FIU notice from the sidebar. Freeze recommendations and escalations land here.")
    st.stop()

st.caption(f"{len(queue)} waiting · freeze recommendations first, then the longest waiting")
table = pd.DataFrame(queue)
table["status"] = table["status"].map(labels.alert_status)
table["waiting"] = table["waiting_minutes"].map(_age)
st.dataframe(table[["alert_id", "customer_name", "designated_name", "status", "risk_score", "match_score", "waiting",
                    "reference"]],
             hide_index=True, width="stretch",
             column_config={"alert_id": "Case", "customer_name": "Customer", "designated_name": "Designated person",
                            "status": "Status", "match_score": st.column_config.NumberColumn("Name match", format="%.0f"),
                            "risk_score": st.column_config.ProgressColumn("Risk", min_value=0, max_value=100, format="%d"),
                            "waiting": "Waiting", "reference": "Designation"})

options = {q["alert_id"]: f"{q['customer_name']} · {labels.alert_status(q['status'])} · {q['alert_id']}"
           for q in queue}
alert_id = st.selectbox("Open case", list(options), format_func=options.get, key="queue_pick")
st.divider()
case_view.render_case(alert_id)
