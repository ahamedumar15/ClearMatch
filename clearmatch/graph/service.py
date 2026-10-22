"""Graph hooks for the designation pipeline and the officer workflow, and the graph-finding lifecycle.

The pipeline calls these as it works, so the graph grows while a run is live: each call writes real records and
the events that describe them. A failure here is printed and audited as graph_error but never stops sanctions
screening or triage, which do not depend on the graph.

Graph findings are separate from screening alerts. Deciding one never changes an alert, a customer's account, or a
screening decision; only the existing alert workflow can lead to a freeze.
"""
import json
import re
import time
import traceback
from contextlib import contextmanager

from .. import config, db, llm, observe
from ..matching import best_name_score, compare_identifiers, has_hard_conflict
from . import analysis, store
from .schema import Edge, Evidence, Node, safe_suffix

ACTOR = "graph"
FINDING_ID_RE = re.compile(r"^GF-[A-Za-z0-9._-]{1,120}$")
# action -> (statuses it may act on, resulting status)
FINDING_ACTIONS = {
    "dismiss": (("OPEN", "INFO_REQUESTED"), "DISMISSED"),
    "request_info": (("OPEN",), "INFO_REQUESTED"),
    "confirm": (("OPEN", "INFO_REQUESTED"), "CONFIRMED"),
    "escalate": (("OPEN", "INFO_REQUESTED", "CONFIRMED"), "ESCALATED"),
}
FINDING_AWAITING = ("OPEN", "INFO_REQUESTED", "CONFIRMED")
# How a screening alert's status shows on its MATCHED_TO edge.
ALERT_REVIEW = {"OPEN": "under_review", "IN_REVIEW": "under_review", "ESCALATED": "under_review",
                "INFO_REQUESTED": "under_review", "AWAITING_SUBMISSION": "freeze_recommended",
                "PENDING_APPROVAL": "freeze_recommended", "CLEARED": "cleared", "CLEARED_BY_OFFICER": "cleared",
                "FREEZE_REJECTED": "cleared", "FREEZE_APPROVED": "confirmed"}


@contextmanager
def guard(run_id: str | None, step: str):
    """Keep a graph failure out of the screening path, without hiding it: print, audit, and record an event."""
    started = time.perf_counter()
    try:
        with observe.span(f"graph:{step}", "chain", metadata={"run_id": run_id}):
            yield
    except Exception as e:
        traceback.print_exc()
        error = f"{e.__class__.__name__}: {e}"
        db.audit(run_id, "system", "graph_error", {"step": step, "error": error})
        try:
            store.emit(run_id, f"error:{step}:{time.time_ns()}", "graph_error", f"Graph step '{step}' failed: {error}",
                       detail={"step": step, "ms": round((time.perf_counter() - started) * 1000)})
        except Exception:
            traceback.print_exc()


def _designation_ids(entry: dict) -> tuple[str, str]:
    ref = (entry.get("reference") or "").strip()
    key = safe_suffix(ref if ref and ref != "UNREFERENCED" else entry["entry_id"])
    return f"DSP-{key}", f"DES-{key}"


def designated_node_for_entry(entry_id: str) -> str | None:
    row = db.fetch_one("SELECT entry_id, reference FROM watchlist WHERE entry_id = ?", (entry_id,))
    return _designation_ids(row)[0] if row else None


# ---------------------------------------------------------------- pipeline hooks

def notice_received(run_id: str, notice_file: str) -> None:
    with guard(run_id, "notice_received"):
        store.emit(run_id, "notice_received", "notice_received", f"FIU notice received: {notice_file}",
                   detail={"file": notice_file})


def notice_parsed(run_id: str, entry: dict | None) -> None:
    with guard(run_id, "notice_parsed"):
        if entry is None:
            store.emit(run_id, "notice_parsed", "notice_unreadable",
                       "Notice could not be read with confidence; sent to an officer")
        else:
            store.emit(run_id, "notice_parsed", "notice_parsed",
                       f"Notice read: designation of {entry.get('primary_name') or 'unknown'}",
                       detail={"reference": entry.get("reference")})


def notice_validated(run_id: str, ok: bool, fields: list[str] | None = None) -> None:
    with guard(run_id, "notice_validated"):
        if ok:
            store.emit(run_id, "notice_validated", "notice_validated",
                       "Designation notice validated: every detail read was found in the notice")
        else:
            store.emit(run_id, "notice_validated", "notice_needs_confirmation",
                       "Details read were not found in the notice; an officer must confirm them",
                       detail={"fields": fields or []})


def designation_added(run_id: str, entry_id: str, source_text: str = "") -> None:
    """The designation and designated person enter the graph, then registry people who match them are linked."""
    with guard(run_id, "designation_added"):
        if llm.kill_requested():
            store.emit(run_id, "graph_paused", "analysis_stopped", "Kill switch on: the designation was not added "
                       "to the graph; screening and triage follow their own kill-switch rules")
            return
        entry = db.fetch_one("SELECT * FROM watchlist WHERE entry_id = ?", (entry_id,))
        aliases, ids = json.loads(entry["aliases"] or "[]"), json.loads(entry["id_numbers"] or "[]")
        dsp, des = _designation_ids(entry)
        ref = entry["reference"] or entry_id
        evidence_id = f"EVD-NTC-{safe_suffix(ref)}"
        manual = not source_text
        store.upsert_evidence(Evidence(
            evidence_id, "officer_entry" if manual else "fiu_notice", entry["source_notice"] or ref,
            f"FIU notice {ref}", f"Designation {ref}: {entry['primary_name']} ({entry['list_name'] or 'list not stated'})",
            observed_at=entry["added_at"][:10] if entry["added_at"] else None),
            actor=ACTOR, run_id=run_id, full_text=source_text or json.dumps(dict(entry), sort_keys=True))
        store.upsert_node(Node(des, "SANCTIONS_DESIGNATION", f"Designation {ref}", ref_id=entry_id,
                               attrs={"list": entry["list_name"], "reference": ref, "source_notice": entry["source_notice"]}),
                          actor=ACTOR, run_id=run_id)
        store.emit(run_id, f"node:{des}", "designation_recorded", f"New sanctions designation recorded: {ref}",
                   node_id=des, evidence_id=evidence_id)
        store.upsert_node(Node(dsp, "DESIGNATED_PERSON", entry["primary_name"], ref_id=entry_id,
                               attrs={"aliases": aliases, "dob": entry["dob"], "nationality": entry["nationality"],
                                      "id_numbers": ids, "reference": ref}),
                          actor=ACTOR, run_id=run_id)
        store.emit(run_id, f"node:{dsp}", "designated_person_added",
                   f"Designated person added: {entry['primary_name']}", node_id=dsp)
        ev_node = f"EVD-NTC-{safe_suffix(ref)}"
        store.upsert_node(Node(ev_node, "EVIDENCE", f"FIU notice {ref}", ref_id=evidence_id, synthetic=True),
                          actor=ACTOR, run_id=run_id)
        for edge in (Edge(f"EDG-DB-{safe_suffix(ref)}", dsp, des, "DESIGNATED_BY", evidence_id, run_id=run_id,
                          review_status="confirmed", observed_at=entry["added_at"][:10] if entry["added_at"] else None),
                     Edge(f"EDG-SB-{safe_suffix(ref)}", des, ev_node, "SUPPORTED_BY", evidence_id, run_id=run_id,
                          review_status="confirmed")):
            store.upsert_edge(edge, actor=ACTOR)
            store.emit(run_id, f"edge:{edge.edge_id}", "relationship_discovered",
                       f"{edge.rel_type.replace('_', ' ').capitalize()}: {entry['primary_name'] if edge.src == dsp else 'designation'}"
                       f" → {'designation' if edge.dst == des else 'FIU notice'}", edge_id=edge.edge_id,
                       evidence_id=evidence_id)
        _link_registry_people(run_id, entry, dsp, aliases, ids)


def _link_registry_people(run_id: str, entry: dict, dsp: str, aliases: list[str], ids: list[str]) -> None:
    """Match the designated person against people in the relationship records, with the screening engine's rules.

    A name match whose date of birth or ID agrees is linked as evidenced; a name match with no identifiers on record
    is linked as unverified; a name match whose identifiers clearly differ is not linked.
    """
    names = [entry["primary_name"], *aliases]
    target = {"dob": entry["dob"], "id_numbers": ids, "nationality": entry["nationality"]}
    for person in db.fetch_all("SELECT node_id, label, attrs FROM graph_nodes WHERE node_type = 'PERSON' "
                               "ORDER BY node_id LIMIT 5000"):
        score, matched = best_name_score(person["label"], names)
        if score < config.MATCH_THRESHOLD:
            continue
        attrs = json.loads(person["attrs"] or "{}")
        person_ids = attrs.get("id_numbers", [])
        cmp = compare_identifiers({"dob": attrs.get("dob", ""), "nationality": attrs.get("nationality", ""),
                                   "passport_no": person_ids[0] if person_ids else "", "nic": ""}, target)
        if has_hard_conflict(cmp):
            continue
        confirmed = "match" in (cmp["dob"], cmp["id"])
        key = f"{safe_suffix(entry['reference'] or entry['entry_id'])}-{person['node_id']}"
        evidence_id = f"EVD-RM-{key}"
        store.upsert_evidence(Evidence(
            evidence_id, "screening", f"ClearMatch registry match in {run_id}", "Registry person matched to designation",
            f"{person['label']} vs '{matched}': name {score:.0f}/100, date of birth {cmp['dob']}, ID {cmp['id']}, "
            f"nationality {cmp['nationality']}."), actor=ACTOR, run_id=run_id)
        edge = Edge(f"EDG-RM-{key}", person["node_id"], dsp, "MATCHED_TO", evidence_id,
                    basis="evidenced" if confirmed else "unverified",
                    confidence=0.99 if confirmed else round(score / 100 * 0.5, 2), run_id=run_id,
                    attrs={"source": "registry", "name_score": score, **{f"{k}_check": v for k, v in cmp.items()}})
        store.upsert_edge(edge, actor=ACTOR)
        summary = (f"Registry record {person['label']} matched to the designated person (date of birth or ID agrees)"
                   if confirmed else f"Possible registry match {person['label']}: name only, no identifiers on record")
        store.emit(run_id, f"node:{person['node_id']}", "entity_revealed", f"Entity found in records: {person['label']}",
                   node_id=person["node_id"])
        store.emit(run_id, f"edge:{edge.edge_id}", "relationship_discovered", summary, edge_id=edge.edge_id,
                   evidence_id=evidence_id, detail={"basis": edge.basis, "name_score": score})


def screening_started(run_id: str, total: int) -> None:
    with guard(run_id, "screening_started"):
        store.emit(run_id, "screening_started", "screening_started", f"Screening started: {total} customers",
                   detail={"total": total})


def screening_progress(run_id: str, done: int, total: int, hits: int) -> None:
    with guard(run_id, "screening_progress"):
        store.emit(run_id, f"screening:{done}", "screening_progress",
                   f"Screening batch completed: {done} of {total} customers, {hits} name hits so far",
                   detail={"done": done, "total": total, "hits": hits})


def customer_matched(run_id: str, alert: dict) -> None:
    """A name-screening hit: the customer joins the graph, linked to the designated person as unverified."""
    with guard(run_id, "customer_matched"):
        from .demo import customer_node

        dsp = designated_node_for_entry(alert["entry_id"])
        node = customer_node(alert["customer_id"])
        store.upsert_node(node, actor=ACTOR, run_id=run_id)
        key = safe_suffix(alert["alert_id"])
        evidence_id = f"EVD-SCR-{key}"
        store.upsert_evidence(Evidence(evidence_id, "screening", f"ClearMatch screening alert {alert['alert_id']}",
                                       "Name screening hit",
                                       f"Name match {alert['match_score']:.0f}/100 against '{alert['matched_name']}'. "
                                       "A name match alone is not a finding."), actor=ACTOR, run_id=run_id)
        edge = Edge(f"EDG-SCR-{key}", node.node_id, dsp, "MATCHED_TO", evidence_id, basis="unverified",
                    review_status="under_review", confidence=round(alert["match_score"] / 100, 3), run_id=run_id,
                    attrs={"source": "screening", "alert_id": alert["alert_id"], "name_score": alert["match_score"]})
        store.upsert_edge(edge, actor=ACTOR)
        store.emit(run_id, f"node:{node.node_id}", "customer_matched",
                   f"Customer name hit: {node.label} ({alert['match_score']:.0f}/100), alert {alert['alert_id']}",
                   node_id=node.node_id, detail={"alert_id": alert["alert_id"]})
        store.emit(run_id, f"edge:{edge.edge_id}", "relationship_discovered",
                   f"Screening alert {alert['alert_id']} links {node.label} to the designated person (unverified)",
                   edge_id=edge.edge_id, evidence_id=evidence_id)


def alert_decided(alert_id: str, actor: str) -> None:
    """Show an alert's new status on its screening edge (agent decision or officer decision)."""
    alert = db.fetch_one("SELECT alert_id, run_id, status, customer_name FROM alerts WHERE alert_id = ?", (alert_id,))
    if not alert:
        return
    with guard(alert["run_id"], "alert_decided"):
        edge_id = f"EDG-SCR-{safe_suffix(alert_id)}"
        if not store.get_edge(edge_id):
            return
        review = ALERT_REVIEW.get(alert["status"], "under_review")
        store.set_review(edge_id, review, actor=actor, run_id=alert["run_id"])
        from ..ui.labels import alert_status  # plain words for the timeline

        status = alert_status(alert["status"])
        by_agent = actor in ("agent", "system")
        summary = (f"Agent decision on alert {alert_id} ({alert['customer_name']}): {status}" if by_agent
                   else f"Compliance Officer {actor}: alert {alert_id} ({alert['customer_name']}) {status}")
        store.emit(alert["run_id"], f"alert:{alert_id}:{alert['status']}",
                   "alert_decided" if by_agent else "officer_decision", summary, actor=actor, edge_id=edge_id,
                   detail={"status": alert["status"]})


def analyse(run_id: str, entry_id: str) -> list[str]:
    """Find customers linked to the designated person through stored relationships and open a finding for each.

    The path's entities and relationships are revealed one event at a time, then the finding is created and sent
    to the officer queue. Stops at the kill switch; findings already created stay open for an officer.
    """
    created: list[str] = []
    with guard(run_id, "analyse"):
        dsp = designated_node_for_entry(entry_id)
        if not dsp:
            return created
        store.emit(run_id, "analysis_started", "analysis_started",
                   f"Searching relationship records up to {config.GRAPH_MAX_DEPTH} hops from the designated person")
        candidates = analysis.find_connections(dsp, should_stop=llm.kill_requested)
        for c in candidates:
            if llm.kill_requested():
                store.emit(run_id, "analysis_stopped", "analysis_stopped",
                           "Relationship search stopped by the kill switch; open findings stay with an officer")
                break
            created.append(_record_finding(run_id, entry_id, dsp, c))
        _data_quality(run_id, candidates)
        store.emit(run_id, "analysis_done", "analysis_done",
                   f"Relationship search complete: {len(created)} potential connection(s) for review",
                   detail={"findings": created})
    return created


def _record_finding(run_id: str, entry_id: str, dsp: str, c: dict) -> str:
    finding_id = f"GF-{run_id.removeprefix('RUN-')}-{c['customer_id']}"
    nodes = c["path_nodes"]
    path_edges = store.edges(c["path_edges"])
    for i, edge_id in enumerate(c["path_edges"]):
        nxt = nodes[i + 1]
        node = store.get_node(nxt)
        store.emit(run_id, f"node:{nxt}", "entity_revealed", f"Entity on path: {node['label']}", node_id=nxt)
        e = path_edges[edge_id]
        ev = store.get_evidence(e["evidence_id"]) if e.get("evidence_id") else None
        store.emit(run_id, f"edge:{edge_id}", "relationship_discovered",
                   f"{analysis.describe_edge(e, {n: store.get_node(n)['label'] for n in (e['src'], e['dst'])})} "
                   f"({analysis.BASIS_WORDS[e['basis']]})", edge_id=edge_id, evidence_id=e.get("evidence_id"))
        if ev:
            store.emit(run_id, f"evidence:{edge_id}", "evidence_attached", f"Evidence attached: {ev['source_ref']}",
                       edge_id=edge_id, evidence_id=ev["evidence_id"])
    customer_label = store.get_node(c["customer_node"])["label"]
    store.emit(run_id, f"path:{c['customer_node']}", "indirect_connection",
               f"Potential {c['path_length']}-hop connection discovered: {customer_label}",
               node_id=c["customer_node"], detail={"edges": c["path_edges"]})
    now = db.now()
    with db.transaction() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO graph_findings (finding_id, run_id, entry_id, customer_id, customer_node, "
            "designated_node, finding_type, path_nodes, path_edges, path_length, alternate_paths, indirect_interest, "
            "interest_note, evidence_completeness, signals, explanation, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (finding_id, run_id, entry_id, c["customer_id"], c["customer_node"], dsp, c["finding_type"],
             json.dumps(nodes), json.dumps(c["path_edges"]), c["path_length"], c["alternate_paths"],
             c["indirect_interest"], c["interest_note"], c["evidence_completeness"], json.dumps(c["signals"]),
             c["explanation"], "OPEN", now, now))
        if cur.rowcount == 1:
            conn.execute("INSERT INTO graph_changes (object_type, object_id, change, actor, run_id, before, after, ts) "
                         "VALUES ('finding', ?, 'created', ?, ?, NULL, ?, ?)",
                         (finding_id, ACTOR, run_id, json.dumps({"status": "OPEN"}), now))
    db.audit(run_id, ACTOR, "graph_finding_created",
             {"finding_id": finding_id, "customer_id": c["customer_id"], "type": c["finding_type"],
              "path_length": c["path_length"], "evidence": c["evidence_completeness"]})
    label = analysis.FINDING_TYPES[c["finding_type"]]
    store.emit(run_id, f"finding:{finding_id}", "finding_created", f"Graph finding: {label} for {customer_label}",
               finding_id=finding_id, node_id=c["customer_node"],
               detail={"type": c["finding_type"], "evidence": c["evidence_completeness"]})
    store.emit(run_id, f"finding_sent:{finding_id}", "finding_escalated",
               f"Finding {finding_id} sent to the officer queue for review", finding_id=finding_id)
    return finding_id


def _data_quality(run_id: str, candidates: list[dict]) -> None:
    on_paths = {n for c in candidates for n in c["path_nodes"]}
    edges = store.all_edges()
    conflicts = [pair for pair in analysis.ownership_conflicts(edges) if set(pair) & on_paths]
    nodes = store.all_nodes()
    dupes = [d for d in analysis.duplicate_candidates(nodes) if {d[0], d[1]} & on_paths]
    for src, dst in conflicts:
        store.emit(run_id, f"conflict:{src}:{dst}", "conflicting_records",
                   f"Conflicting ownership records: {store.get_node(src)['label']} → {store.get_node(dst)['label']}",
                   node_id=dst, detail={"src": src, "dst": dst})
    for a, b, score in dupes:
        store.emit(run_id, f"duplicate:{a}:{b}", "duplicate_candidate",
                   f"Possible duplicate records: {store.get_node(a)['label']} and {store.get_node(b)['label']} "
                   f"(name {score:.0f}/100); not merged", node_id=a, detail={"other": b, "score": score})


def run_finished(run_id: str, status: str, note: str | None = None) -> None:
    with guard(run_id, "run_finished"):
        from ..ui.labels import run_status

        store.emit(run_id, "run_finished", "run_finished", f"Run finished: {run_status(status)}",
                   detail={"status": status, "note": note})


# ---------------------------------------------------------------- findings: queue and officer decisions

def _finding(row: dict | None) -> dict | None:
    if row:
        for k in ("path_nodes", "path_edges", "signals"):
            row[k] = json.loads(row[k])
    return row


def get_finding(finding_id: str) -> dict | None:
    if not FINDING_ID_RE.match(finding_id or ""):
        raise ValueError(f"Invalid finding ID {finding_id!r}")
    return _finding(db.fetch_one("SELECT * FROM graph_findings WHERE finding_id = ?", (finding_id,)))


def findings(run_id: str | None = None, statuses: tuple[str, ...] | None = None, limit: int = 200) -> list[dict]:
    where, params = [], []
    if run_id:
        where.append("run_id = ?")
        params.append(run_id)
    if statuses:
        where.append(f"status IN ({','.join('?' * len(statuses))})")
        params.extend(statuses)
    sql = "SELECT * FROM graph_findings" + (f" WHERE {' AND '.join(where)}" if where else "")
    return [_finding(r) for r in db.fetch_all(sql + " ORDER BY created_at, finding_id LIMIT ?", (*params, limit))]


def decide_finding(finding_id: str, action: str, *, officer: str, note: str, expected_version: int) -> dict:
    """A named officer's decision on a graph finding. Refused if the finding changed since the page loaded it.

    Confirming marks the path's relationships confirmed; dismissing leaves them as they are (the finding, not the
    record, was irrelevant). Neither touches the customer's screening alerts or account.
    """
    if action not in FINDING_ACTIONS:
        raise ValueError(f"action must be one of {list(FINDING_ACTIONS)}")
    officer, note = (officer or "").strip(), (note or "").strip()
    if not officer:
        raise ValueError("A named officer must make this decision")
    if not note:
        raise ValueError("A note is required for this decision")
    f = get_finding(finding_id)
    if not f:
        raise ValueError(f"Unknown finding {finding_id}")
    allowed, new_status = FINDING_ACTIONS[action]
    now = db.now()
    with db.transaction() as conn:
        cur = conn.execute(
            f"UPDATE graph_findings SET status = ?, officer = ?, note = ?, decided_at = ?, updated_at = ?, "
            f"version = version + 1 WHERE finding_id = ? AND version = ? AND status IN ({','.join('?' * len(allowed))})",
            (new_status, officer, note, now, now, finding_id, expected_version, *allowed))
        if cur.rowcount != 1:
            raise ValueError(f"{finding_id} has changed since you opened it; reload to see its current status")
        conn.execute("INSERT INTO graph_changes (object_type, object_id, change, actor, run_id, before, after, ts) "
                     "VALUES ('finding', ?, 'status', ?, ?, ?, ?, ?)",
                     (finding_id, officer, f["run_id"], json.dumps({"status": f["status"]}),
                      json.dumps({"status": new_status, "note": note}), now))
    db.audit(f["run_id"], officer, f"graph_finding_{action}",
             {"finding_id": finding_id, "customer_id": f["customer_id"], "status": new_status, "note": note})
    if new_status == "CONFIRMED":
        for edge_id in f["path_edges"]:
            store.set_review(edge_id, "confirmed", actor=officer, run_id=f["run_id"])
    from ..ui.labels import finding_status

    store.emit(f["run_id"], f"finding:{finding_id}:{new_status}", "officer_decision",
               f"Compliance Officer {officer}: {finding_status(new_status)} ({finding_id})", actor=officer,
               finding_id=finding_id, node_id=f["customer_node"], detail={"status": new_status})
    return {"ok": True, "status": new_status}
