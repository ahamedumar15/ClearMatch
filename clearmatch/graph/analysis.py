"""Deterministic relationship analysis: findings, ownership chains, signals, and data-quality checks.

No model is called here. A finding says a stored, cited path links a customer to a designated person and lists
what is weak about it. It never says the customer is the designated person, owns or controls anything, or has
breached sanctions; a named officer decides what it means.
"""
from datetime import date, datetime
from itertools import combinations

from .. import config
from ..matching import name_score
from . import store, traversal

FINDING_TYPES = {
    "DIRECT_CONNECTION": "Direct connection",
    "INDIRECT_OWNERSHIP": "Indirect ownership connection",
    "COMMON_DIRECTOR": "Common director",
    "TRANSACTION_LINK": "Shared counterparty (payment)",
    "SHARED_ACCOUNT": "Shared account",
    "INDIRECT_CONNECTION": "Indirect connection",
}
SIGNALS = {
    "DIRECT_CONNECTION": "Direct connection to the designated person",
    "INDIRECT_OWNERSHIP": "Indirect ownership connection",
    "COMMON_DIRECTOR": "Common director",
    "SHARED_ACCOUNT": "Shared account",
    "SHARED_COUNTERPARTY": "Shared counterparty",
    "SHARED_ADDRESS": "Shared address (supporting only)",
    "INCOMPLETE_EVIDENCE": "Incomplete evidence",
    "DISPUTED_RECORD": "Disputed record",
    "STALE_DATA": "Stale relationship data",
    "CONFLICTING_RECORDS": "Conflicting records",
}
VERBS = {
    "OWNS": "owns{pct} of", "DIRECTOR_OF": "is a director of", "CONTROLS": "controls", "RELATED_TO": "is related to",
    "ACCOUNT_HOLDER": "holds", "AUTHORIZED_SIGNATORY": "is an authorised signatory on",
    "TRANSFERRED_TO": "made the payment", "SHARES_ADDRESS": "is registered at", "MATCHED_TO": "matches",
    "DESIGNATED_BY": "is designated under", "SUPPORTED_BY": "is supported by",
}
BASIS_WORDS = {"evidenced": "cited record", "inferred": "inferred by a rule", "unverified": "not verified",
               "disputed": "disputed"}


def _today() -> date:
    return date.today()


def is_stale(edge: dict, today: date | None = None) -> bool:
    """A record last observed longer ago than GRAPH_STALE_DAYS, or a relationship that has ended."""
    today = today or _today()
    if edge.get("observed_at"):
        observed = datetime.fromisoformat(edge["observed_at"][:10]).date()
        if (today - observed).days > config.GRAPH_STALE_DAYS:
            return True
    ended = edge.get("valid_to")
    return bool(ended and edge["rel_type"] != "TRANSFERRED_TO" and datetime.fromisoformat(ended[:10]).date() < today)


def ownership_conflicts(edges: list[dict]) -> dict[tuple[str, str], list[float]]:
    """Owner/owned pairs whose sources state different percentages."""
    stated: dict[tuple[str, str], set[float]] = {}
    for e in edges:
        if e["rel_type"] == "OWNS" and e["attrs"].get("pct") is not None and e["review_status"] != "dismissed":
            stated.setdefault((e["src"], e["dst"]), set()).add(float(e["attrs"]["pct"]))
    return {pair: sorted(pcts) for pair, pcts in stated.items() if len(pcts) > 1}


def duplicate_candidates(nodes: list[dict], threshold: float = 90.0, limit: int = 50) -> list[tuple[str, str, float]]:
    """Same-type people or organisations whose names nearly match. Candidates for an analyst, never auto-merged."""
    found = []
    for kind in ("ORGANIZATION", "PERSON"):
        group = [n for n in nodes if n["node_type"] == kind][:500]
        for a, b in combinations(group, 2):
            score = name_score(a["label"], b["label"])
            if score >= threshold:
                found.append((a["node_id"], b["node_id"], score))
    return sorted(found, key=lambda t: -t[2])[:limit]


def missing_evidence(edges: list[dict]) -> list[str]:
    return [e["edge_id"] for e in edges if not e.get("evidence_id")]


def ownership_chain(path_nodes: list[str], path_edges: list[dict], conflicts: dict, labels: dict) -> dict | None:
    """The designated person's indicative interest down a documented ownership chain on this path, if there is one.

    Walks from the matched registry person along OWNS edges pointing away from them and multiplies the stated
    percentages (70% x 80% = 56%). Stops when any percentage is missing or sources disagree, rather than guess.
    """
    steps = []
    for i in range(1, len(path_edges)):
        e = path_edges[i]
        if e["rel_type"] != "OWNS" or e["src"] != path_nodes[i]:
            break
        steps.append(e)
    if not steps:
        return None
    owned = labels.get(steps[-1]["dst"], steps[-1]["dst"])
    for e in steps:
        pair = (e["src"], e["dst"])
        if pair in conflicts:
            stated = ", ".join(f"{p:g}%" for p in conflicts[pair])
            return {"interest": None, "entity": steps[-1]["dst"],
                    "note": f"Sources disagree on {labels.get(e['src'])} → {labels.get(e['dst'])} ({stated}); "
                            "indirect interest not calculated."}
        if e["attrs"].get("pct") is None:
            return {"interest": None, "entity": steps[-1]["dst"],
                    "note": f"No percentage documented for {labels.get(e['src'])} → {labels.get(e['dst'])}; "
                            "indirect interest not calculated."}
    pcts = [float(e["attrs"]["pct"]) for e in steps]
    interest = 100.0
    for p in pcts:
        interest *= p / 100
    formula = " × ".join(f"{p:g}%" for p in pcts) + (f" = {interest:.4g}%" if len(pcts) > 1 else "")
    kind = "indirect interest" if len(pcts) > 1 else "documented holding"
    return {"interest": round(interest, 2), "entity": steps[-1]["dst"],
            "note": f"Indicative {kind} in {owned}: {formula}. Calculated from the cited filings along this one "
                    "path only; not a legal ownership or control determination."}


def classify(path_nodes: list[str], path_edges: list[dict]) -> str:
    rels = [e["rel_type"] for e in path_edges]
    types = {n.split("-", 1)[0] for n in path_nodes}
    if len(path_edges) <= 2:
        return "DIRECT_CONNECTION"
    if "TXN" in types:
        return "TRANSACTION_LINK"
    if len(path_edges) == 3 and rels[1] == rels[2] == "DIRECTOR_OF":
        return "COMMON_DIRECTOR"
    if len(path_edges) > 1 and rels[1] == "OWNS" and path_edges[1]["src"] == path_nodes[1]:
        return "INDIRECT_OWNERSHIP"
    if "ACC" in types:
        return "SHARED_ACCOUNT"
    return "INDIRECT_CONNECTION"


def completeness(path_edges: list[dict]) -> str:
    if any(e["basis"] == "disputed" for e in path_edges):
        return "disputed"
    if all(e["basis"] == "evidenced" and e.get("evidence_id") for e in path_edges):
        return "complete"
    return "incomplete"


def describe_edge(e: dict, labels: dict) -> str:
    pct = e["attrs"].get("pct")
    verb = VERBS[e["rel_type"]].format(pct=f" {pct:g}%" if pct is not None else "")
    if e["rel_type"] == "TRANSFERRED_TO" and e["src"].startswith("TXN-"):
        verb = "was paid into"
    return f"{labels.get(e['src'], e['src'])} {verb} {labels.get(e['dst'], e['dst'])}"


def explain(path_edges: list[dict], labels: dict, sources: dict) -> str:
    """The path in plain words, one sentence per relationship, each with its source and how it is known."""
    parts = []
    for e in path_edges:
        source = sources.get(e.get("evidence_id"), "no source cited")
        parts.append(f"{describe_edge(e, labels)} ({BASIS_WORDS[e['basis']]}: {source}).")
    return " ".join(parts)


def signals(finding_type: str, path_nodes: list[str], path_edges: list[dict], conflicts: dict,
            address_neighbours: dict[str, set[str]], chain: dict | None = None) -> list[dict]:
    out = []

    def add(code: str, detail: str) -> None:
        out.append({"code": code, "label": SIGNALS[code], "detail": detail})

    if finding_type == "DIRECT_CONNECTION":
        add("DIRECT_CONNECTION", "The customer is one relationship away from the matched registry person.")
    if chain:
        add("INDIRECT_OWNERSHIP", "The matched registry person holds documented ownership along this path.")
    if finding_type == "COMMON_DIRECTOR":
        add("COMMON_DIRECTOR", "The customer and the matched registry person are directors of the same company.")
    if any(n.startswith("ACC-") for n in path_nodes):
        add("SHARED_ACCOUNT", "The path runs through an account.")
    if any(n.startswith("TXN-") for n in path_nodes):
        add("SHARED_COUNTERPARTY", "Funds moved between the customer's side and the designated person's side.")
    customer = path_nodes[-1]
    shared = {n for n in path_nodes[:-1] if address_neighbours.get(n, set()) & address_neighbours.get(customer, set())}
    if shared:
        add("SHARED_ADDRESS", "The customer shares a registered address with an entity on this path. "
                              "A shared address alone does not establish a relationship.")
    weak = [e for e in path_edges if e["basis"] in ("unverified", "inferred")]
    if weak:
        add("INCOMPLETE_EVIDENCE", f"{len(weak)} of {len(path_edges)} relationships are not confirmed by a cited "
                                   "record (" + ", ".join(e["rel_type"].lower() for e in weak) + ").")
    if any(e["basis"] == "disputed" for e in path_edges):
        add("DISPUTED_RECORD", "A relationship on this path is contradicted by a source.")
    stale = [e for e in path_edges if is_stale(e)]
    if stale:
        add("STALE_DATA", f"{len(stale)} relationship record(s) are over {config.GRAPH_STALE_DAYS} days old or "
                          "have ended; confirm they still apply.")
    on_path = set(path_nodes)
    clashing = [pair for pair in conflicts if pair[0] in on_path or pair[1] in on_path]
    if clashing:
        add("CONFLICTING_RECORDS", "Sources state different ownership percentages for an entity on this path.")
    return out


def find_connections(designated_node: str, *, max_depth: int = config.GRAPH_MAX_DEPTH,
                     should_stop=lambda: False) -> list[dict]:
    """Customers linked to the designated person by stored relationships: one candidate finding per customer.

    Paths start at the designated person and must first pass through a registry person matched to them
    (MATCHED_TO), so a customer is only linked through the records, never by the customer's own name.
    """
    edges = store.all_edges()
    g = traversal.build(edges)
    if designated_node not in g:
        return []
    conflicts = ownership_conflicts(edges)
    address_neighbours: dict[str, set[str]] = {}
    for e in edges:
        if e["rel_type"] == "SHARES_ADDRESS":
            address_neighbours.setdefault(e["src"], set()).add(e["dst"])
    distances = traversal.reachable(g, designated_node, max_depth)
    customers = sorted(n for n in distances if n.startswith("CUS-"))
    nodes = store.nodes(sorted(distances))
    labels = {n: rec["label"] for n, rec in nodes.items()}
    out = []
    for customer in customers:
        if should_stop():
            break
        paths = [p for p in traversal.edge_paths(g, designated_node, customer, max_depth)
                 if p["edges"][0]["rel_type"] == "MATCHED_TO"
                 and not any(n.startswith("CUS-") for n in p["nodes"][1:-1])]
        if not paths:
            continue
        best = paths[0]
        path_nodes, path_edges = best["nodes"], best["edges"]
        sources = {e["evidence_id"]: ev["source_ref"] for e in path_edges if e.get("evidence_id")
                   for ev in [store.get_evidence(e["evidence_id"])] if ev}
        finding_type = classify(path_nodes, path_edges)
        chain = ownership_chain(path_nodes, path_edges, conflicts, labels)
        out.append({
            "customer_node": customer, "customer_id": nodes[customer]["ref_id"], "finding_type": finding_type,
            "path_nodes": path_nodes, "path_edges": [e["edge_id"] for e in path_edges],
            "path_length": len(path_edges), "alternate_paths": len(paths) - 1,
            "indirect_interest": chain["interest"] if chain else None,
            "interest_note": chain["note"] if chain else None,
            "evidence_completeness": completeness(path_edges),
            "signals": signals(finding_type, path_nodes, path_edges, conflicts, address_neighbours, chain),
            "explanation": explain(path_edges, labels, sources),
        })
    return out
