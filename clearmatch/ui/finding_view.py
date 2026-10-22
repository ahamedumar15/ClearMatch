"""One graph finding as a case: the full path with evidence for every link, what is weak, and the officer's decision.

A graph finding is a potential relationship for review. It is separate from the customer's screening alerts:
deciding it never clears, escalates or freezes anything else.
"""
import pandas as pd
import streamlit as st

from clearmatch import db
from clearmatch.graph import analysis, service, store
from clearmatch.ui import labels
from clearmatch.ui.case_view import officer_name

DISCLAIMER = ("A path shows records that link the customer to the designated person. It does not show wrongdoing, "
              "beneficial ownership, legal control or a sanctions breach. Synthetic demonstration data.")
FINDING_BUTTONS = {
    "confirm": ("Confirm relationship is supported", "secondary", ":material/verified:"),
    "request_info": ("Request more information", "secondary", ":material/contact_support:"),
    "escalate": ("Escalate for investigation", "primary", ":material/priority_high:"),
    "dismiss": ("Dismiss finding", "secondary", ":material/do_not_disturb_on:"),
}


def path_steps(path_nodes: list[str], path_edges: list[str]) -> list[dict]:
    """One row per relationship on the path, with how it is known and its source."""
    edges = store.edges(path_edges)
    nodes = store.nodes(path_nodes)
    names = {n: rec["label"] for n, rec in nodes.items()}
    rows = []
    for edge_id in path_edges:
        e = edges[edge_id]
        ev = store.get_evidence(e["evidence_id"]) if e.get("evidence_id") else None
        rows.append({
            "relationship": analysis.describe_edge(e, names),
            "how known": analysis.BASIS_WORDS[e["basis"]],
            "review": e["review_status"].replace("_", " "),
            "source": ev["source_ref"] if ev else "No source cited",
            "excerpt": ev["excerpt"] if ev else "",
            "valid": f"{e['valid_from'] or '?'} to {e['valid_to'] or 'now'}" if (e["valid_from"] or e["valid_to"]) else "Not recorded",
            "observed": e["observed_at"] or "Not recorded",
            "stale": "yes" if analysis.is_stale(e) else "",
            "edge_id": edge_id,
        })
    return rows


def resolution_hints(f: dict) -> list[str]:
    """What would settle the finding, from which links are unverified, stale or contradicted."""
    edges = store.edges(f["path_edges"])
    names = {n: rec["label"] for n, rec in store.nodes(f["path_nodes"]).items()}
    hints = []
    for e in (edges[i] for i in f["path_edges"]):
        if e["rel_type"] == "MATCHED_TO" and e["basis"] != "evidenced":
            hints.append(f"Obtain the date of birth or ID number of {names[e['src']]} from the registry filing, to "
                         "confirm or rule out that this is the designated person.")
        elif e["basis"] in ("unverified", "inferred"):
            hints.append(f"Confirm that {analysis.describe_edge(e, names)} from a registry extract or signed record.")
        elif e["basis"] == "disputed":
            hints.append(f"Resolve the dispute over: {analysis.describe_edge(e, names)}.")
        if analysis.is_stale(e):
            hints.append(f"Check that this still applies today: {analysis.describe_edge(e, names)} "
                         f"(recorded {e['observed_at']}).")
    if any(s["code"] == "CONFLICTING_RECORDS" for s in f["signals"]):
        hints.append("Obtain the current register of members; the filings on record disagree.")
    return hints


def history(finding_id: str) -> list[dict]:
    rows = db.fetch_all("SELECT ts, actor, event, detail FROM audit_log WHERE json_extract(detail, '$.finding_id') = ? "
                        "ORDER BY id DESC LIMIT 50", (finding_id,))
    return [{"time": labels.when(r["ts"]), "who": labels.actor(r["actor"]),
             "what": r["event"].replace("graph_finding_", "").replace("_", " ")} for r in rows]


def render_finding(finding_id: str, *, key: str, on_highlight=None) -> None:
    f = service.get_finding(finding_id)
    if not f:
        st.warning(f"Finding {finding_id} was not found.")
        return
    customer = store.get_node(f["customer_node"])
    designated = store.get_node(f["designated_node"])
    st.markdown(f"#### {customer['label']} · {f['customer_id']}")
    st.caption(f"{analysis.FINDING_TYPES[f['finding_type']]} · {labels.finding_status(f['status'])} · "
               f"{f['path_length']}-step path to {designated['label']} · "
               f"{labels.EVIDENCE_COMPLETENESS[f['evidence_completeness']]} · finding {finding_id}")
    st.info(DISCLAIMER, icon=":material/gpp_maybe:")

    st.markdown("**The path, with the source for every link**")
    steps = path_steps(f["path_nodes"], f["path_edges"])
    st.dataframe(pd.DataFrame(steps).drop(columns=["edge_id"]), hide_index=True, width="stretch",
                 column_config={"relationship": st.column_config.TextColumn("Relationship", width="large"),
                                "how known": "How it is known", "review": "Review", "source": "Source",
                                "excerpt": st.column_config.TextColumn("What the source says", width="large"),
                                "valid": "Valid", "observed": "Recorded", "stale": "Stale"})
    if f["alternate_paths"]:
        st.caption(f"{f['alternate_paths']} other path(s) link the same customer; this is the best-evidenced one. "
                   "Paths are not added together.")
    if f["interest_note"]:
        st.markdown(f"**Ownership:** {f['interest_note']}")
    if f["signals"]:
        st.markdown("**Signals**")
        for s in f["signals"]:
            st.markdown(f"- **{s['label']}:** {s['detail']}")
    if on_highlight and st.button("Highlight this path in the graph", key=f"{key}_hl_{finding_id}",
                                  icon=":material/highlight:"):
        on_highlight(f["path_nodes"], f["path_edges"])

    hints = resolution_hints(f)
    if hints and f["status"] in service.FINDING_AWAITING:
        st.markdown("**What would resolve this**")
        for h in dict.fromkeys(hints):
            st.markdown(f"- {h}")

    alerts = db.fetch_all("SELECT alert_id, run_id, status, decision FROM alerts WHERE customer_id = ? "
                          "ORDER BY created_at DESC LIMIT 20", (f["customer_id"],))
    st.markdown("**This customer's screening alerts**")
    if alerts:
        st.dataframe(pd.DataFrame([{"alert": a["alert_id"], "status": labels.alert_status(a["status"]),
                                    "agent's decision": labels.decision(a["decision"])} for a in alerts]),
                     hide_index=True, width="stretch")
        st.caption("Deciding this finding does not change these alerts.")
    else:
        st.caption("None: this customer's name did not match the designation. The link comes only from the records.")

    if f["status"] in service.FINDING_AWAITING:
        decision_panel(f, key)
    elif f["officer"]:
        st.success(f"{labels.finding_status(f['status'])} by {f['officer']} on {labels.when(f['decided_at'])}. "
                   f"{f['note'] or ''}")
    with st.expander("Case history"):
        rows = history(finding_id)
        if rows:
            st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        else:
            st.caption("No decisions yet.")


def decision_panel(f: dict, key: str) -> None:
    actions = [a for a, (allowed, _) in service.FINDING_ACTIONS.items() if f["status"] in allowed]
    officer = officer_name()
    st.markdown("**Your decision**")
    if not officer:
        st.info("Enter your name in the sidebar to decide this finding. Every decision is recorded against it.")
    note = st.text_area("Reason for the audit trail (required)", key=f"{key}_note_{f['finding_id']}")
    cols = st.columns(len(actions))
    for col, action in zip(cols, actions):
        label, kind, icon = FINDING_BUTTONS[action]
        if col.button(label, type=kind, key=f"{key}_{action}_{f['finding_id']}", width="stretch", icon=icon,
                      disabled=not officer):
            try:
                service.decide_finding(f["finding_id"], action, officer=officer, note=note,
                                       expected_version=f["version"])
            except ValueError as e:
                st.error(str(e))
            else:
                st.rerun()
