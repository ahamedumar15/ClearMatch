"""Bounded graph traversal with NetworkX: neighbourhoods, connected components and evidence-ranked paths.

Every function takes a depth and a result limit, so a dense graph cannot make a page or a run hang.
"""
from collections import deque
from itertools import islice

import networkx as nx

from .. import config
from . import store
from .schema import check_id

# Relationships a finding may run along. SHARES_ADDRESS is a supporting signal only (a shared address alone never
# links anyone), and DESIGNATED_BY / SUPPORTED_BY describe the designation itself.
LINK_RELS = frozenset({"OWNS", "DIRECTOR_OF", "CONTROLS", "RELATED_TO", "ACCOUNT_HOLDER", "AUTHORIZED_SIGNATORY",
                       "TRANSFERRED_TO", "MATCHED_TO"})
ALL_RELS = LINK_RELS | {"SHARES_ADDRESS", "DESIGNATED_BY", "SUPPORTED_BY"}
BASIS_PENALTY = {"evidenced": 0, "inferred": 1, "unverified": 2, "disputed": 3}


def usable(edge: dict, rels: frozenset) -> bool:
    """Whether an edge may carry a path: the right type, not dismissed, and not a name-screening hit.

    Name-screening hits (MATCHED_TO from screening) have their own alert workflow, so graph findings never
    run through them.
    """
    return (edge["rel_type"] in rels and edge["review_status"] not in ("dismissed", "cleared")
            and edge["attrs"].get("source") != "screening")


def build(edges: list[dict] | None = None, rels: frozenset = LINK_RELS) -> nx.MultiGraph:
    """An undirected multigraph of usable edges; each edge keeps its ID as key and its record as data."""
    g = nx.MultiGraph()
    for e in edges if edges is not None else store.all_edges():
        if usable(e, rels):
            g.add_edge(e["src"], e["dst"], key=e["edge_id"], edge=e)
    return g


def neighbourhood(node_id: str, depth: int = 1, limit: int = config.GRAPH_EXPAND_LIMIT,
                  rels: frozenset = ALL_RELS) -> tuple[list[str], list[str]]:
    """Nodes and edges within depth hops (breadth first, at most `limit` edges), using the indexed edge lookups."""
    check_id(node_id)
    depth = max(0, min(depth, config.GRAPH_MAX_DEPTH))
    seen_nodes, seen_edges = {node_id}, []
    queue = deque([(node_id, 0)])
    while queue and len(seen_edges) < limit:
        current, d = queue.popleft()
        if d >= depth:
            continue
        for e in store.edges_touching(current, limit=limit):
            if e["rel_type"] not in rels or e["edge_id"] in seen_edges:
                continue
            seen_edges.append(e["edge_id"])
            other = e["dst"] if e["src"] == current else e["src"]
            if other not in seen_nodes:
                seen_nodes.add(other)
                queue.append((other, d + 1))
            if len(seen_edges) >= limit:
                break
    return sorted(seen_nodes), seen_edges


def reachable(g: nx.MultiGraph, source: str, max_depth: int = config.GRAPH_MAX_DEPTH) -> dict[str, int]:
    if source not in g:
        return {}
    return nx.single_source_shortest_path_length(g, source, cutoff=max_depth)


def components(g: nx.MultiGraph) -> list[set[str]]:
    return sorted((set(c) for c in nx.connected_components(g)), key=len, reverse=True)


def path_rank(edge_records: list[dict]) -> tuple:
    """Lower is better: weakest link first, then total weakness, then length."""
    penalties = [BASIS_PENALTY[e["basis"]] for e in edge_records]
    return (max(penalties, default=0), sum(penalties), len(edge_records))


def edge_paths(g: nx.MultiGraph, source: str, target: str, max_depth: int = config.GRAPH_MAX_DEPTH,
               max_paths: int = config.GRAPH_MAX_PATHS) -> list[dict]:
    """Simple paths from source to target, best evidence first. Each: {"nodes": [...], "edges": [edge records]}."""
    if source not in g or target not in g or source == target:
        return []
    found = []
    for raw in islice(nx.all_simple_edge_paths(g, source, target, cutoff=max_depth), max_paths):
        nodes, records = [source], []
        for u, v, key in raw:
            nodes.append(v if nodes[-1] == u else u)
            records.append(g.edges[u, v, key]["edge"])
        found.append({"nodes": nodes, "edges": records})
    return sorted(found, key=lambda p: (path_rank(p["edges"]), [e["edge_id"] for e in p["edges"]]))


def shortest_paths(source: str, target: str, *, rels: frozenset = ALL_RELS, max_depth: int = config.GRAPH_MAX_DEPTH,
                   limit: int = 3) -> list[dict]:
    """The best few paths between two entities over the stored graph, for the path inspector."""
    check_id(source)
    check_id(target)
    return edge_paths(build(rels=rels), source, target, max_depth)[:limit]
