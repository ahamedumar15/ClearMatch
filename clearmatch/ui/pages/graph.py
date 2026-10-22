"""Graph Intelligence: how a designated person connects to customers, companies, accounts and payments, live.

The canvas shows what the selected run has revealed so far, from its persisted graph events. While the run is
live the page refreshes every GRAPH_POLL_S seconds and the canvas adds only what is new.
"""
import html
import json

import pandas as pd
import streamlit as st

from clearmatch import agent, config, db, watch
from clearmatch.graph import analysis, service, store, traversal
from clearmatch.graph import payload as gp
from clearmatch.graph.schema import EDGE_TYPES, NODE_TYPES
from clearmatch.ui import finding_view, graph_canvas, labels

ALL = "__all__"
NODE_TYPE_LABEL = {"DESIGNATED_PERSON": "Designated person", "SANCTIONS_DESIGNATION": "Designation",
                   "CUSTOMER": "Customer", "PERSON": "Person in records", "ORGANIZATION": "Organisation",
                   "ACCOUNT": "Account", "TRANSACTION": "Transaction", "ADDRESS": "Address", "EVIDENCE": "Evidence"}
RUN_STATE = {"STARTING": ("Live", "#1A5CB8"), "RUNNING": ("Live", "#1A5CB8"), "COMPLETED": ("Completed", "#1E6E3F"),
             "FAILED": ("Failed", "#B42318"), "KILLED": ("Stopped", "#B42318")}
CSS = """<style>
.gi-bar{display:flex;flex-wrap:wrap;gap:8px 18px;align-items:center;border:1px solid rgba(128,128,128,.3);
  border-radius:10px;padding:8px 12px;margin:2px 0 8px;font-size:13px}
.gi-bar b{font-weight:600}
.gi-k{opacity:.7;margin-right:4px}
.gi-pill{display:inline-block;font-size:12px;font-weight:600;padding:2px 10px;border-radius:999px;color:#fff;background:var(--c)}
.gi-dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#3b82f6;margin-right:5px;
  animation:gi-blink 1.6s ease-in-out infinite}
@keyframes gi-blink{50%{opacity:.25}}
@media (prefers-reduced-motion: reduce){.gi-dot{animation:none}}
</style>"""

ss = st.session_state
ss.setdefault("graph_expanded", [])
ss.setdefault("graph_extra_edges", [])
ss.setdefault("graph_highlight", {})
ss.setdefault("graph_layout_token", 0)
ss.setdefault("graph_focus_token", 0)

st.header("Graph Intelligence")
st.caption("How a designated person connects to customers through relationship records. Synthetic demonstration "
           "data. A path is a lead for an officer, not evidence of wrongdoing, ownership, control or a sanctions breach.")

marks = ",".join("?" * len(agent.LIVE_STATUSES))
runs = db.fetch_all(
    "SELECT r.run_id, r.status, r.started_at, r.notice_file FROM runs r WHERE r.status IN "
    f"({marks}) OR EXISTS (SELECT 1 FROM graph_events g WHERE g.run_id = r.run_id) "
    "ORDER BY r.started_at DESC LIMIT 100", agent.LIVE_STATUSES)
by_id = {r["run_id"]: r for r in runs}
options = [r["run_id"] for r in runs] + [ALL]
if ss.get("graph_follow") in options:  # set before the selectbox exists, so Streamlit allows it
    ss.graph_run = ss.pop("graph_follow")
if ss.get("graph_run") not in options:
    ss.graph_run = options[0]


def _run_label(r: str) -> str:
    if r == ALL:
        return "All stored relationships (no run)"
    row = by_id[r]
    return f"{row['notice_file'] or r}  ·  {labels.when(row['started_at'])}  ·  {labels.run_status(row['status'])}"


def _reset_view() -> None:
    ss.graph_expanded, ss.graph_extra_edges, ss.graph_highlight = [], [], {}
    ss.pop("graph_selected", None)
    ss.pop("graph_paths", None)


run_id = st.selectbox("Designation run", options, key="graph_run", format_func=_run_label, on_change=_reset_view)
run_key = None if run_id == ALL else run_id

with st.expander("View options: search, filters, display", icon=":material/tune:"):
    c1, c2 = st.columns(2)
    node_types = c1.multiselect("Entity types", NODE_TYPES, default=list(NODE_TYPES), format_func=NODE_TYPE_LABEL.get,
                                key="graph_node_types")
    rel_types = c2.multiselect("Relationship types", EDGE_TYPES, default=list(EDGE_TYPES),
                               format_func=lambda r: r.replace("_", " ").lower(), key="graph_rel_types")
    t1, t2, t3, t4 = st.columns(4)
    show_evidence = t1.toggle("Evidence nodes", value=False, key="graph_show_evidence")
    show_unverified = t2.toggle("Unverified links", value=True, key="graph_show_unverified")
    show_tx = t3.toggle("Transactions", value=True, key="graph_show_tx")
    animate = t4.toggle("Animation", value=True, key="graph_animate",
                        help="Off: new entities appear without fading in. Reduced-motion settings are also respected.")
    s1, s2 = st.columns([3, 1])
    query = s1.text_input("Find an entity by name or ID", key="graph_query", placeholder="e.g. Northgate or CUS-C00407")
    if query.strip():
        like = f"%{query.strip()}%"
        hits = db.fetch_all("SELECT node_id, label, node_type FROM graph_nodes WHERE label LIKE ? OR node_id LIKE ? "
                            "ORDER BY label LIMIT 20", (like, like))
        if hits:
            pick = s1.selectbox("Matches", [h["node_id"] for h in hits], key="graph_query_pick",
                                format_func=lambda n: next(f"{h['label']} · {NODE_TYPE_LABEL[h['node_type']]} · {n}"
                                                           for h in hits if h["node_id"] == n))
            if s2.button("Show in graph", key="graph_query_go", icon=":material/my_location:"):
                if pick not in ss.graph_expanded:
                    ss.graph_expanded = [*ss.graph_expanded, pick]
                ss.graph_selected = {"kind": "node", "id": pick}
                ss.graph_focus, ss.graph_focus_token = pick, ss.graph_focus_token + 1
        else:
            s1.caption("No entity matches.")
    if ss.graph_expanded or ss.graph_extra_edges or ss.graph_highlight:
        if st.button("Clear expansions and highlights", key="graph_clear"):
            _reset_view()
            st.rerun()

filters = {"nodeTypes": node_types, "relTypes": rel_types, "showUnverified": show_unverified,
           "showTransactions": show_tx}


# ---------------------------------------------------------------- panels

def _status_bar(run: dict | None, view: dict, open_findings: int) -> None:
    if run_key is None or run is None:
        cells = ["<span><span class='gi-k'>View</span><b>All stored relationships</b></span>"]
    else:
        dsp = db.fetch_one("SELECT label FROM graph_nodes WHERE node_id = (SELECT node_id FROM graph_events "
                           "WHERE run_id = ? AND event_type = 'designated_person_added' LIMIT 1)", (run_key,))
        text, colour = RUN_STATE.get(run["status"], (labels.run_status(run["status"]), "#8A5000"))
        live = run["status"] in agent.LIVE_STATUSES
        last = db.fetch_one("SELECT ts, summary FROM graph_events WHERE run_id = ? ORDER BY seq DESC LIMIT 1", (run_key,))
        progress = db.fetch_one("SELECT detail FROM graph_events WHERE run_id = ? AND event_type = 'screening_progress' "
                                "ORDER BY seq DESC LIMIT 1", (run_key,))
        cells = [f"<span><span class='gi-k'>Designation</span><b>{html.escape(dsp['label'] if dsp else 'Not yet read')}</b></span>",
                 f"<span>{'<span class=gi-dot></span>' if live else ''}<span class='gi-pill' style='--c:{colour}'>"
                 f"{html.escape(text)}</span></span>",
                 f"<span><span class='gi-k'>Last update</span>{labels.clock(last['ts']) if last else '-'}</span>"]
        if progress:
            d = json.loads(progress["detail"] or "{}")
            cells.append(f"<span><span class='gi-k'>Screening</span>{d.get('done', 0)}/{d.get('total', 0)}</span>")
        if last and live:
            cells.append(f"<span><span class='gi-k'>Now</span>{html.escape(last['summary'][:90])}</span>")
    cells += [f"<span><span class='gi-k'>Entities</span><b>{len(view['nodes'])}</b></span>",
              f"<span><span class='gi-k'>Relationships</span><b>{len(view['edges'])}</b></span>",
              f"<span><span class='gi-k'>Open findings</span><b>{open_findings}</b></span>"]
    st.markdown(CSS + "<div class='gi-bar'>" + "".join(cells) + "</div>", unsafe_allow_html=True)


def _attr_rows(node: dict) -> list[dict]:
    """What the officer may see about an entity. Customers show account facts only; identity documents stay in the case."""
    if node["node_type"] == "CUSTOMER":
        c = db.fetch_one("SELECT customer_id, nationality, occupation, risk_tier, account_status FROM customers "
                         "WHERE customer_id = ?", (node["ref_id"],)) or {}
        fields = {"Customer ID": c.get("customer_id"), "Nationality": c.get("nationality"),
                  "Occupation": c.get("occupation"), "Risk tier": c.get("risk_tier"),
                  "Account status": c.get("account_status")}
    else:
        a = node["attrs"]
        fields = {"Also known as": ", ".join(a.get("aliases", [])) or None, "Date of birth": a.get("dob"),
                  "ID numbers": ", ".join(a.get("id_numbers", [])) or None, "Nationality": a.get("nationality"),
                  "Role in records": a.get("role"), "Jurisdiction": a.get("jurisdiction"),
                  "Held at": a.get("held_at"), "Reference": a.get("reference"), "List": a.get("list")}
        if node["node_type"] in ("ORGANIZATION", "ACCOUNT", "TRANSACTION", "ADDRESS"):
            fields = {k: v for k, v in fields.items() if k in ("Jurisdiction", "Held at")}
    return [{"field": k, "value": labels.shown(v)} for k, v in fields.items()]


def _sanctions_status(node: dict) -> str:
    if node["node_type"] == "DESIGNATED_PERSON":
        return f"Designated · {node['attrs'].get('reference', '-')} (from the FIU notice)"
    if node["node_type"] == "SANCTIONS_DESIGNATION":
        return f"Designation {node['attrs'].get('reference', '-')} · {node['attrs'].get('list') or 'list not stated'}"
    if node["node_type"] == "PERSON":
        m = db.fetch_one("SELECT basis FROM graph_edges WHERE src = ? AND rel_type = 'MATCHED_TO'", (node["node_id"],))
        if m:
            return ("Matched to a designated person by date of birth or ID" if m["basis"] == "evidenced"
                    else "Possible match to a designated person: name only, not verified")
    if node["node_type"] == "CUSTOMER":
        alerts = db.fetch_all("SELECT status FROM alerts WHERE customer_id = ? ORDER BY created_at DESC LIMIT 5",
                              (node["ref_id"],))
        if alerts:
            return "Screening alert: " + ", ".join(labels.alert_status(a["status"]) for a in alerts)
    return "No sanctions designation recorded for this entity"


def _set_path_end(which: str, node_id: str) -> None:
    ss[f"graph_path_{which}"] = node_id


def node_panel(node_id: str) -> None:
    node = store.get_node(node_id)
    if not node:
        st.caption("This entity is no longer in the graph.")
        return
    if node["node_type"] == "EVIDENCE":
        evidence_panel(node["ref_id"] or node_id)
        return
    st.markdown(f"**{node['label']}**")
    st.caption(f"{NODE_TYPE_LABEL[node['node_type']]} · {node_id}" + (" · synthetic record" if node["synthetic"] else ""))
    st.markdown(f"Sanctions status: {_sanctions_status(node)}")
    st.dataframe(pd.DataFrame(_attr_rows(node)), hide_index=True, width="stretch",
                 column_config={"field": "", "value": ""})
    st.caption(f"First recorded {labels.when(node['first_observed'])} · last seen {labels.when(node['last_observed'])}")
    rels = store.edges_touching(node_id, limit=config.GRAPH_EXPAND_LIMIT)
    others = store.nodes([e["dst"] if e["src"] == node_id else e["src"] for e in rels])
    if rels:
        st.markdown("**Relationships**")
        st.dataframe(pd.DataFrame([{
            "relationship": ("→ " if e["src"] == node_id else "← ") + e["rel_type"].replace("_", " ").lower()
            + (f" {e['attrs']['pct']:g}%" if e["attrs"].get("pct") is not None else ""),
            "with": others.get(e["dst"] if e["src"] == node_id else e["src"], {}).get("label", "?"),
            "how known": analysis.BASIS_WORDS[e["basis"]], "review": e["review_status"].replace("_", " ")}
            for e in rels]), hide_index=True, width="stretch")
    if node["node_type"] == "CUSTOMER":
        mine = [service.get_finding(r["finding_id"]) for r in db.fetch_all(
            "SELECT finding_id FROM graph_findings WHERE customer_node = ? ORDER BY created_at DESC LIMIT 10", (node_id,))]
        if mine:
            st.markdown("**Graph findings**")
            for f in mine:
                st.caption(f"{f['finding_id']} · {analysis.FINDING_TYPES[f['finding_type']]} · "
                           f"{labels.finding_status(f['status'])}")
    b1, b2 = st.columns(2)
    if b1.button("Expand", key=f"graph_expand_{node_id}", help="Add its direct relationships to the graph",
                 width="stretch", icon=":material/hub:", disabled=node_id in ss.graph_expanded):
        ss.graph_expanded = [*ss.graph_expanded, node_id]
        st.rerun(scope="fragment")
    if b2.button("Paths from here", key=f"graph_from_{node_id}", width="stretch", icon=":material/route:"):
        _set_path_end("start", node_id)
        st.toast("Start set. Open the Path inspector tab and choose the other entity.")


def edge_panel(edge_id: str) -> None:
    e = store.get_edge(edge_id)
    if not e:
        st.caption("This relationship is no longer in the graph.")
        return
    ends = store.nodes([e["src"], e["dst"]])
    names = {k: v["label"] for k, v in ends.items()}
    st.markdown(f"**{analysis.describe_edge(e, names)}**")
    st.caption(f"{e['rel_type']} · {edge_id}")
    rows = {"How it is known": analysis.BASIS_WORDS[e["basis"]], "Review": e["review_status"].replace("_", " "),
            "Valid from": e["valid_from"], "Valid to": e["valid_to"], "Recorded": e["observed_at"],
            "Certainty": f"{e['confidence']:.2f}" if e["confidence"] is not None else None,
            "Stale": "Yes: confirm it still applies" if analysis.is_stale(e) else "No"}
    st.dataframe(pd.DataFrame([{"field": k, "value": labels.shown(v)} for k, v in rows.items()]), hide_index=True,
                 width="stretch", column_config={"field": "", "value": ""})
    if e.get("evidence_id"):
        evidence_panel(e["evidence_id"], heading="Evidence")
    else:
        st.warning("No source is cited for this relationship.")
    changes = store.changes("edge", edge_id, limit=10)
    if changes:
        with st.expander("Change history"):
            st.dataframe(pd.DataFrame([{"time": labels.when(c["ts"]), "who": labels.actor(c["actor"]),
                                        "change": c["change"].replace("_", " ")} for c in changes]),
                         hide_index=True, width="stretch")
    if st.button("Investigate paths between its ends", key=f"graph_edge_paths_{edge_id}", width="stretch",
                 icon=":material/route:"):
        ss.graph_path_start, ss.graph_path_end = e["src"], e["dst"]
        st.toast("Ends set. Open the Path inspector tab.")


def evidence_panel(evidence_id: str, heading: str | None = None) -> None:
    ev = store.get_evidence(evidence_id) if store.valid_node_id(evidence_id) else None
    if heading:
        st.markdown(f"**{heading}**")
    if not ev:
        st.warning("This source record was not found.")
        return
    st.markdown(f"{ev['title']} · *{ev['source_ref']}*")
    st.caption(f"{ev['source_type'].replace('_', ' ')} · recorded {ev['observed_at'] or 'date not recorded'}"
               + (" · synthetic record" if ev["synthetic"] else "") + f" · SHA-256 {ev['content_hash'][:12]}…")
    if ev["excerpt"]:
        st.markdown(f"> {ev['excerpt']}")


def selection_panel() -> None:
    sel = ss.get("graph_selected") or {}
    kind, ident = sel.get("kind"), sel.get("id")
    if not ident or kind == "none":
        st.caption("Select an entity or a relationship in the graph to see its details, sources and cases here.")
        return
    try:
        if kind == "node":
            node_panel(ident)
        elif kind == "edge":
            edge_panel(ident)
        elif kind == "evidence":
            evidence_panel(ident.split("|")[1] if "|" in ident else ident, heading="Source record")
    except ValueError:
        st.caption("That selection is not a valid graph record.")


def _highlight(nodes: list[str], edges: list[str]) -> None:
    ss.graph_highlight = {"nodes": nodes, "edges": edges}
    ss.graph_extra_edges = list(dict.fromkeys([*ss.graph_extra_edges, *edges]))
    st.rerun(scope="fragment")


def timeline_tab() -> None:
    if run_key is None:
        st.caption("Pick a run to see its timeline.")
        return
    events = db.fetch_all("SELECT seq, ts, actor, event_type, summary, node_id, finding_id FROM graph_events "
                          "WHERE run_id = ? ORDER BY seq DESC LIMIT 300", (run_key,))
    if not events:
        st.caption("No graph events yet.")
        return
    table = pd.DataFrame([{"time": labels.clock(e["ts"]), "who": labels.actor(e["actor"]), "what happened": e["summary"],
                           "entity": e["node_id"] or "", "finding": e["finding_id"] or ""} for e in events])
    picked = st.dataframe(table, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
                          key=f"graph_timeline_{run_key}",
                          column_config={"what happened": st.column_config.TextColumn(width="large")})
    st.caption("Newest first, from the run's persisted events (latest 300). Select a row to show its entity.")
    rows = picked.selection.rows if picked else []
    if rows and ss.get("graph_timeline_row") != (run_key, events[rows[0]]["seq"]):
        e = events[rows[0]]
        ss.graph_timeline_row = (run_key, e["seq"])
        if e["node_id"]:
            ss.graph_focus, ss.graph_focus_token = e["node_id"], ss.graph_focus_token + 1
            ss.graph_selected = {"kind": "node", "id": e["node_id"]}
        if e["finding_id"]:
            ss.graph_finding_pick = e["finding_id"]
        st.rerun(scope="fragment")  # draw the focus and the panel now, not on the next refresh


def findings_tab() -> None:
    rows = service.findings(run_key)
    if not rows:
        st.caption("No graph findings for this view. Findings appear when stored relationships link a customer to "
                   "the designated person.")
        return
    f1, f2, f3 = st.columns(3)
    statuses = f1.multiselect("Status", list(labels.FINDING_STATUS), default=list(labels.FINDING_STATUS),
                              format_func=labels.finding_status, key="graph_f_status")
    types = f2.multiselect("Type", list(analysis.FINDING_TYPES), default=list(analysis.FINDING_TYPES),
                           format_func=analysis.FINDING_TYPES.get, key="graph_f_type")
    order = f3.selectbox("Sort by", ["Weakest evidence first", "Shortest path first", "Oldest first"], key="graph_f_sort")
    rows = [r for r in rows if r["status"] in statuses and r["finding_type"] in types]
    rank = {"disputed": 0, "incomplete": 1, "complete": 2}
    if order == "Weakest evidence first":
        rows.sort(key=lambda r: (rank[r["evidence_completeness"]], r["path_length"]))
    elif order == "Shortest path first":
        rows.sort(key=lambda r: (r["path_length"], r["created_at"]))
    names = store.nodes([r["customer_node"] for r in rows] + [r["designated_node"] for r in rows])
    table = pd.DataFrame([{
        "finding": r["finding_id"], "type": analysis.FINDING_TYPES[r["finding_type"]],
        "customer": names.get(r["customer_node"], {}).get("label", r["customer_id"]),
        "designated person": names.get(r["designated_node"], {}).get("label", ""),
        "explanation": r["explanation"][:160] + ("…" if len(r["explanation"]) > 160 else ""),
        "steps": r["path_length"], "evidence": labels.EVIDENCE_COMPLETENESS[r["evidence_completeness"]],
        "status": labels.finding_status(r["status"])} for r in rows])
    if table.empty:
        st.caption("No findings match these filters.")
        return
    st.dataframe(table, hide_index=True, width="stretch",
                 column_config={"explanation": st.column_config.TextColumn(width="large")})
    ids = [r["finding_id"] for r in rows]
    default = ids.index(ss.get("graph_finding_pick")) if ss.get("graph_finding_pick") in ids else 0
    fid = st.selectbox("Open finding", ids, index=default, key=f"graph_open_finding_{run_key}",
                       format_func=lambda i: f"{table.loc[ids.index(i), 'customer']} · {table.loc[ids.index(i), 'type']} · {i}")
    st.divider()
    finding_view.render_finding(fid, key="gi", on_highlight=_highlight)


def path_tab() -> None:
    st.caption("The best-evidenced paths between two entities in the stored records (up to "
               f"{config.GRAPH_MAX_DEPTH} steps). Name-screening hits and dismissed records are not used.")
    nodes = db.fetch_all("SELECT node_id, label, node_type FROM graph_nodes WHERE node_type != 'EVIDENCE' "
                         "ORDER BY label LIMIT 2000")
    ids = [n["node_id"] for n in nodes]
    names = {n["node_id"]: f"{n['label']} · {NODE_TYPE_LABEL[n['node_type']]} · {n['node_id']}" for n in nodes}
    if not ids:
        st.caption("The graph is empty.")
        return
    for which in ("start", "end"):
        if ss.get(f"graph_path_{which}") not in ids:
            ss[f"graph_path_{which}"] = ids[0]
    c1, c2 = st.columns(2)
    start = c1.selectbox("From", ids, key="graph_path_start", format_func=names.get)
    end = c2.selectbox("To", ids, key="graph_path_end", format_func=names.get)
    if st.button("Find paths", key="graph_find_paths", disabled=start == end, icon=":material/travel_explore:"):
        found = traversal.shortest_paths(start, end)
        ss.graph_paths = [{"nodes": p["nodes"], "edges": [e["edge_id"] for e in p["edges"]]} for p in found]
        ss.graph_paths_for = (start, end)
    paths = ss.get("graph_paths")
    if paths is None or ss.get("graph_paths_for") != (start, end):
        return
    if not paths:
        st.info("No path links these two entities in the stored records within the depth limit.")
        return
    for i, p in enumerate(paths, 1):
        edges = store.edges(p["edges"])
        records = [edges[e] for e in p["edges"]]
        labels_ = {k: v["label"] for k, v in store.nodes(p["nodes"]).items()}
        sources = {e["evidence_id"]: ev["source_ref"] for e in records if e.get("evidence_id")
                   for ev in [store.get_evidence(e["evidence_id"])] if ev}
        st.markdown(f"**Path {i}** · {len(records)} step(s) · "
                    f"{labels.EVIDENCE_COMPLETENESS[analysis.completeness(records)]}")
        st.markdown(analysis.explain(records, labels_, sources))
        st.dataframe(pd.DataFrame(finding_view.path_steps(p["nodes"], p["edges"])).drop(columns=["edge_id"]),
                     hide_index=True, width="stretch")
        if st.button(f"Highlight path {i} in the graph", key=f"graph_hl_path_{i}", icon=":material/highlight:"):
            _highlight(p["nodes"], p["edges"])
    st.caption(finding_view.DISCLAIMER)


@st.cache_data(show_spinner=False, max_entries=4)
def _quality(change_marker: int) -> dict:
    """Data-quality checks over the stored graph, recomputed only when the graph changes."""
    edges, nodes = store.all_edges(), store.all_nodes()
    names = {n["node_id"]: n["label"] for n in nodes}
    return {
        "duplicates": [{"entity": names[a], "possible duplicate": names[b], "name similarity": round(s)}
                       for a, b, s in analysis.duplicate_candidates(nodes)],
        "conflicts": [{"owner": names[s], "owned": names[d], "stated": ", ".join(f"{p:g}%" for p in pcts)}
                      for (s, d), pcts in analysis.ownership_conflicts(edges).items()],
        "stale": [{"relationship": analysis.describe_edge(e, names), "recorded": e["observed_at"] or "-"}
                  for e in edges if analysis.is_stale(e) and e["rel_type"] != "TRANSFERRED_TO"][:50],
        "missing": [{"relationship": analysis.describe_edge(e, names)}
                    for e in edges if e["edge_id"] in set(analysis.missing_evidence(edges))][:50],
    }


def quality_tab() -> None:
    marker = db.fetch_one("SELECT COALESCE(MAX(id), 0) AS m FROM graph_changes")["m"]
    q = _quality(marker)
    st.caption("Checks over all stored relationship records. Nothing is merged or corrected automatically.")
    for title, key, empty in (("Possible duplicate records", "duplicates", "None found."),
                              ("Conflicting ownership records", "conflicts", "None found."),
                              ("Stale relationship records", "stale", "None found."),
                              ("Relationships with no cited source", "missing", "Every relationship cites a source.")):
        st.markdown(f"**{title}**")
        if q[key]:
            st.dataframe(pd.DataFrame(q[key]), hide_index=True, width="stretch")
        else:
            st.caption(empty)


# ---------------------------------------------------------------- the live view

def live_view() -> None:
    run = by_id.get(run_key) if run_key else None
    if run_key:
        run = db.fetch_one("SELECT run_id, status FROM runs WHERE run_id = ?", (run_key,)) or run
    is_live = bool(run and run["status"] in agent.LIVE_STATUSES)
    if ss.get("graph_polling") and not is_live:
        ss.graph_polling = False
        st.rerun(scope="app")  # the run just finished: swap to the static view, which stops refreshing
    view = gp.build(run_key, expanded=ss.graph_expanded, extra_edges=ss.graph_extra_edges, show_evidence=show_evidence)
    open_findings = len(service.findings(run_key, statuses=("OPEN", "INFO_REQUESTED")))
    _status_bar(run, view, open_findings)
    left, right = st.columns([3, 1.3])
    with left:
        selected = (ss.get("graph_selected") or {}).get("id")
        value = graph_canvas.canvas(view, key=f"graph_canvas_{run_key or 'all'}", filters=filters,
                                    highlight=ss.graph_highlight, selected=selected, focus=ss.get("graph_focus"),
                                    focus_token=ss.graph_focus_token, layout_token=ss.graph_layout_token,
                                    animate=animate, height=600)
        if view["truncated"]:
            st.caption(f"Showing the first {config.GRAPH_MAX_RENDER_NODES} entities.")
    if value and value.get("t") != ss.get("graph_click_t"):
        ss.graph_click_t = value.get("t")
        ss.graph_selected = {"kind": value.get("kind"), "id": value.get("id")}
    with right:
        selection_panel()
    tabs = st.tabs([":material/timeline: Live timeline", ":material/flag: Findings", ":material/route: Path inspector",
                    ":material/fact_check: Data quality"])
    with tabs[0]:
        timeline_tab()
    with tabs[1]:
        findings_tab()
    with tabs[2]:
        path_tab()
    with tabs[3]:
        quality_tab()


def watch_for_new_runs(newest: str | None) -> None:
    """While the inbox watcher is on, follow a run it starts if the newest run was on screen."""
    latest = db.fetch_one("SELECT run_id FROM runs ORDER BY started_at DESC LIMIT 1")
    if latest and latest["run_id"] != newest:
        if run_id in (newest, ALL) or newest is None:
            ss.graph_follow = latest["run_id"]
        st.rerun(scope="app")


_live = bool(run_key and by_id[run_key]["status"] in agent.LIVE_STATUSES)
ss.graph_polling = _live
(st.fragment(run_every=config.GRAPH_POLL_S)(live_view) if _live else st.fragment(live_view))()
if not _live and watch.is_on():
    st.fragment(run_every=3)(watch_for_new_runs)(runs[0]["run_id"] if runs else None)
