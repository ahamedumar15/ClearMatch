"""What the browser receives: bounded graph elements with IDs, short labels, types and statuses only.

No KYC field (date of birth, ID number, address, occupation) is ever put in a payload; the entity panel reads those
server-side for the officer. A run's view is built from that run's persisted graph events, so it shows exactly what
the run has done so far, in the order it did it.
"""
import json

from .. import config, db
from . import store, traversal

LABEL_MAX = 40


def _short(text: str) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= LABEL_MAX else text[:LABEL_MAX - 1] + "…"


def _customer_status(run_id: str | None) -> dict[str, str]:
    """Each customer node's state in this run, for the canvas: its graph finding, else its screening alert."""
    status = {}
    if run_id:
        for a in db.fetch_all("SELECT customer_id, status FROM alerts WHERE run_id = ?", (run_id,)):
            status[f"CUS-{a['customer_id']}"] = f"alert:{a['status']}"
        for f in db.fetch_all("SELECT customer_node, status FROM graph_findings WHERE run_id = ?", (run_id,)):
            status[f["customer_node"]] = f"finding:{f['status']}"
    return status


def _node_el(n: dict, seq: int, status: str | None) -> dict:
    return {"id": n["node_id"], "label": _short(n["label"]), "type": n["node_type"], "seq": seq,
            "status": status or "", "synthetic": bool(n["synthetic"])}


def _edge_label(e: dict) -> str:
    pct = e["attrs"].get("pct")
    base = e["rel_type"].replace("_", " ").lower()
    return f"{base} {pct:g}%" if pct is not None else base


def _edge_el(e: dict, seq: int) -> dict:
    return {"id": e["edge_id"], "source": e["src"], "target": e["dst"], "rel": e["rel_type"], "label": _edge_label(e),
            "basis": e["basis"], "review": e["review_status"], "seq": seq,
            "screening": e["attrs"].get("source") == "screening"}


def build(run_id: str | None, *, expanded: list[str] = (), extra_edges: list[str] = (), show_evidence: bool = False,
          limit: int = config.GRAPH_MAX_RENDER_NODES) -> dict:
    """The elements to draw: a run's revealed graph (or the whole stored graph), plus what the officer asked for.

    expanded: nodes whose direct relationships to add. extra_edges: relationships to add, e.g. an inspected path.
    """
    node_seq: dict[str, int] = {}
    edge_seq: dict[str, int] = {}
    cursor = 0
    if run_id:
        for ev in store.events_since(run_id, 0, limit=5000):
            cursor = ev["seq"]
            if ev["node_id"] and store.valid_node_id(ev["node_id"]):
                node_seq.setdefault(ev["node_id"], ev["seq"])
            if ev["edge_id"]:
                edge_seq.setdefault(ev["edge_id"], ev["seq"])
    else:
        cursor = store.last_seq()
        for e in store.all_edges(limit=limit * 3):
            edge_seq.setdefault(e["edge_id"], 0)
        for n in store.all_nodes(limit=limit):
            node_seq.setdefault(n["node_id"], 0)
    for node_id in expanded:
        if not store.valid_node_id(node_id):
            continue
        nodes_near, edges_near = traversal.neighbourhood(node_id, depth=1)
        for n in nodes_near:
            node_seq.setdefault(n, cursor + 1)
        for e in edges_near:
            edge_seq.setdefault(e, cursor + 1)

    for edge_id in extra_edges:
        if store.valid_node_id(edge_id) and edge_id.startswith("EDG-"):
            edge_seq.setdefault(edge_id, cursor + 1)

    edges = store.edges(list(edge_seq))
    for e in edges.values():  # an edge always brings its two ends
        for end in (e["src"], e["dst"]):
            node_seq.setdefault(end, edge_seq[e["edge_id"]])
    ordered = sorted(node_seq, key=lambda n: (node_seq[n], n))
    truncated = len(ordered) > limit
    keep = set(ordered[:limit])
    nodes = store.nodes(list(keep))
    status = _customer_status(run_id)
    out_nodes = [_node_el(nodes[n], node_seq[n], status.get(n)) for n in ordered[:limit] if n in nodes]
    out_edges = [_edge_el(e, edge_seq[eid]) for eid, e in sorted(edges.items(), key=lambda kv: (edge_seq[kv[0]], kv[0]))
                 if e["src"] in keep and e["dst"] in keep]

    if show_evidence:
        cited: dict[str, list[dict]] = {}
        for e in out_edges:
            ev_id = edges[e["id"]].get("evidence_id")
            if ev_id:
                cited.setdefault(ev_id, []).append(e)
        evidence = {ev_id: store.get_evidence(ev_id) for ev_id in list(cited)[:limit // 2]}
        present = {n["id"] for n in out_nodes}
        for ev_id, ev in evidence.items():
            if not ev:
                continue
            seq = min(e["seq"] for e in cited[ev_id])
            if ev_id not in present:
                out_nodes.append({"id": ev_id, "label": _short(ev["title"]), "type": "EVIDENCE", "seq": seq,
                                  "status": "", "synthetic": bool(ev["synthetic"])})
            ends = {end for e in cited[ev_id] for end in (e["source"], e["target"])} - {ev_id}
            for end in sorted(ends):
                out_edges.append({"id": f"SUP|{ev_id}|{end}", "source": end, "target": ev_id, "rel": "SUPPORTED_BY",
                                  "label": "source", "basis": "evidenced", "review": "unreviewed", "seq": seq,
                                  "screening": False, "virtual": True})
    return {"nodes": out_nodes, "edges": out_edges, "cursor": cursor, "truncated": truncated}


def as_json(payload: dict) -> str:
    """Serialised for the component: plain JSON of strings, numbers and booleans only."""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
