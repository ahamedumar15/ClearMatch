"""Graph persistence in the ClearMatch SQLite database: idempotent upserts, a change log, and ordered events.

Every write goes through db.transaction(), so a node, its change record and its event commit together or not at all.
Upserting a record that has not changed writes nothing, which makes retried runs safe.
"""
import hashlib
import json

from .. import db
from .schema import REVIEW_STATUSES, Edge, Evidence, Node, check_id, valid_id

MAX_EVENTS_PER_FETCH = 500


def _json(value) -> str | None:
    return None if value is None else json.dumps(value, sort_keys=True, default=str)


def _log(conn, object_type: str, object_id: str, change: str, actor: str, run_id: str | None,
         before: dict | None, after: dict | None) -> None:
    conn.execute("INSERT INTO graph_changes (object_type, object_id, change, actor, run_id, before, after, ts) "
                 "VALUES (?,?,?,?,?,?,?,?)",
                 (object_type, object_id, change, actor, run_id, _json(before), _json(after), db.now()))


def content_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- writes

def upsert_evidence(ev: Evidence, *, actor: str = "system", run_id: str | None = None, full_text: str = "") -> bool:
    """Insert or update one evidence record. True if anything changed. The hash covers the full source text."""
    ev.validate()
    digest = content_hash(full_text or ev.excerpt or ev.source_ref)
    row = {"source_type": ev.source_type, "source_ref": ev.source_ref, "title": ev.title, "excerpt": ev.excerpt,
           "content_hash": digest, "synthetic": int(ev.synthetic), "observed_at": ev.observed_at}
    with db.transaction() as conn:
        old = conn.execute("SELECT source_type, source_ref, title, excerpt, content_hash, synthetic, observed_at "
                           "FROM graph_evidence WHERE evidence_id = ?", (ev.evidence_id,)).fetchone()
        if old and dict(old) == row:
            return False
        if old:
            conn.execute("UPDATE graph_evidence SET source_type=?, source_ref=?, title=?, excerpt=?, content_hash=?, "
                         "synthetic=?, observed_at=? WHERE evidence_id=?", (*row.values(), ev.evidence_id))
        else:
            conn.execute("INSERT INTO graph_evidence (evidence_id, source_type, source_ref, title, excerpt, "
                         "content_hash, synthetic, observed_at, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                         (ev.evidence_id, *row.values(), db.now()))
        _log(conn, "evidence", ev.evidence_id, "updated" if old else "created", actor, run_id,
             dict(old) if old else None, row)
    return True


def upsert_node(node: Node, *, actor: str = "system", run_id: str | None = None) -> bool:
    """Insert or update one node. True if anything changed."""
    node.validate()
    now = db.now()
    row = {"node_type": node.node_type, "label": node.label, "ref_id": node.ref_id, "attrs": _json(node.attrs),
           "synthetic": int(node.synthetic)}
    with db.transaction() as conn:
        old = conn.execute("SELECT node_type, label, ref_id, attrs, synthetic FROM graph_nodes WHERE node_id = ?",
                           (node.node_id,)).fetchone()
        if old and dict(old) == row:
            conn.execute("UPDATE graph_nodes SET last_observed = ? WHERE node_id = ?",
                         (node.observed_at or now, node.node_id))
            return False
        if old:
            if old["node_type"] != node.node_type:
                raise ValueError(f"{node.node_id} is a {old['node_type']}, not a {node.node_type}")
            conn.execute("UPDATE graph_nodes SET label=?, ref_id=?, attrs=?, synthetic=?, last_observed=?, "
                         "updated_at=? WHERE node_id=?",
                         (node.label, node.ref_id, row["attrs"], row["synthetic"], node.observed_at or now, now,
                          node.node_id))
        else:
            conn.execute("INSERT INTO graph_nodes (node_id, node_type, label, ref_id, attrs, synthetic, first_observed, "
                         "last_observed, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (node.node_id, node.node_type, node.label, node.ref_id, row["attrs"], row["synthetic"],
                          node.observed_at or now, node.observed_at or now, now, now))
        _log(conn, "node", node.node_id, "updated" if old else "created", actor, run_id,
             dict(old) if old else None, row)
    return True


def upsert_edge(edge: Edge, *, actor: str = "system") -> bool:
    """Insert or update one edge. True if anything changed. Review status is kept: only set_review changes it."""
    edge.validate()
    now = db.now()
    row = {"src": edge.src, "dst": edge.dst, "rel_type": edge.rel_type, "evidence_id": edge.evidence_id,
           "basis": edge.basis, "observed_at": edge.observed_at, "valid_from": edge.valid_from,
           "valid_to": edge.valid_to, "confidence": edge.confidence, "attrs": _json(edge.attrs)}
    with db.transaction() as conn:
        old = conn.execute(f"SELECT {', '.join(row)} FROM graph_edges WHERE edge_id = ?", (edge.edge_id,)).fetchone()
        if old and dict(old) == row:
            return False
        for end in (edge.src, edge.dst):
            if not conn.execute("SELECT 1 FROM graph_nodes WHERE node_id = ?", (end,)).fetchone():
                raise ValueError(f"{edge.edge_id} refers to unknown node {end}")
        if edge.evidence_id and not conn.execute("SELECT 1 FROM graph_evidence WHERE evidence_id = ?",
                                                 (edge.evidence_id,)).fetchone():
            raise ValueError(f"{edge.edge_id} cites unknown evidence {edge.evidence_id}")
        if old:
            sets = ", ".join(f"{k} = ?" for k in row)
            conn.execute(f"UPDATE graph_edges SET {sets}, version = version + 1, updated_at = ? WHERE edge_id = ?",
                         (*row.values(), now, edge.edge_id))
        else:
            conn.execute(f"INSERT INTO graph_edges (edge_id, {', '.join(row)}, review_status, run_id, created_at, "
                         f"updated_at) VALUES ({','.join('?' * (len(row) + 5))})",
                         (edge.edge_id, *row.values(), edge.review_status, edge.run_id, now, now))
        _log(conn, "edge", edge.edge_id, "updated" if old else "created", actor, edge.run_id,
             dict(old) if old else None, row)
    return True


def set_review(edge_id: str, review_status: str, *, actor: str, run_id: str | None = None,
               expected_version: int | None = None) -> bool:
    """Change an edge's review status. False if it was already that, or changed since expected_version was read."""
    check_id(edge_id, "EDG")
    if review_status not in REVIEW_STATUSES:
        raise ValueError(f"Unknown review status {review_status!r}")
    with db.transaction() as conn:
        old = conn.execute("SELECT review_status, version FROM graph_edges WHERE edge_id = ?", (edge_id,)).fetchone()
        if not old:
            raise ValueError(f"Unknown edge {edge_id}")
        if old["review_status"] == review_status:
            return False
        if expected_version is not None and old["version"] != expected_version:
            return False
        conn.execute("UPDATE graph_edges SET review_status = ?, version = version + 1, updated_at = ? "
                     "WHERE edge_id = ? AND version = ?", (review_status, db.now(), edge_id, old["version"]))
        _log(conn, "edge", edge_id, "review_status", actor, run_id, {"review_status": old["review_status"]},
             {"review_status": review_status})
    return True


def emit(run_id: str | None, event_key: str, event_type: str, summary: str, *, actor: str = "system",
         node_id: str | None = None, edge_id: str | None = None, finding_id: str | None = None,
         evidence_id: str | None = None, detail: dict | None = None) -> int | None:
    """Record one graph event, once: the same (run, key) again is ignored. Its sequence number, or None if a repeat."""
    with db.transaction() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO graph_events (run_id, event_key, event_type, node_id, edge_id, finding_id, "
            "evidence_id, actor, summary, detail, ts) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, event_key, event_type, node_id, edge_id, finding_id, evidence_id, actor, summary,
             _json(detail), db.now()))
        return cur.lastrowid if cur.rowcount == 1 else None


# ---------------------------------------------------------------- reads

def _node(row: dict | None) -> dict | None:
    if row:
        row["attrs"] = json.loads(row["attrs"] or "{}")
    return row


def _edge(row: dict | None) -> dict | None:
    if row:
        row["attrs"] = json.loads(row["attrs"] or "{}")
    return row


def valid_node_id(node_id: str) -> bool:
    return valid_id(node_id)


def get_node(node_id: str) -> dict | None:
    return _node(db.fetch_one("SELECT * FROM graph_nodes WHERE node_id = ?", (check_id(node_id),)))


def get_edge(edge_id: str) -> dict | None:
    return _edge(db.fetch_one("SELECT * FROM graph_edges WHERE edge_id = ?", (check_id(edge_id, "EDG"),)))


def get_evidence(evidence_id: str) -> dict | None:
    return db.fetch_one("SELECT * FROM graph_evidence WHERE evidence_id = ?", (check_id(evidence_id, "EVD"),))


def nodes(node_ids: list[str]) -> dict[str, dict]:
    ids = [check_id(n) for n in node_ids]
    out = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        for r in db.fetch_all(f"SELECT * FROM graph_nodes WHERE node_id IN ({','.join('?' * len(chunk))})", chunk):
            out[r["node_id"]] = _node(r)
    return out


def edges(edge_ids: list[str]) -> dict[str, dict]:
    ids = [check_id(e, "EDG") for e in edge_ids]
    out = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        for r in db.fetch_all(f"SELECT * FROM graph_edges WHERE edge_id IN ({','.join('?' * len(chunk))})", chunk):
            out[r["edge_id"]] = _edge(r)
    return out


def edges_touching(node_id: str, limit: int = 50) -> list[dict]:
    """A node's relationships, both directions, most recently observed first (bounded)."""
    check_id(node_id)
    rows = db.fetch_all("SELECT * FROM graph_edges WHERE src = ? UNION ALL SELECT * FROM graph_edges WHERE dst = ? "
                        "ORDER BY observed_at DESC LIMIT ?", (node_id, node_id, limit))
    return [_edge(r) for r in rows]


def all_edges(limit: int = 20000) -> list[dict]:
    return [_edge(r) for r in db.fetch_all("SELECT * FROM graph_edges ORDER BY edge_id LIMIT ?", (limit,))]


def all_nodes(limit: int = 20000) -> list[dict]:
    return [_node(r) for r in db.fetch_all("SELECT * FROM graph_nodes ORDER BY node_id LIMIT ?", (limit,))]


def events_since(run_id: str | None, after_seq: int = 0, limit: int = MAX_EVENTS_PER_FETCH) -> list[dict]:
    """Events after a cursor, oldest first. run_id None means every run."""
    if run_id is None:
        rows = db.fetch_all("SELECT * FROM graph_events WHERE seq > ? ORDER BY seq LIMIT ?", (after_seq, limit))
    else:
        rows = db.fetch_all("SELECT * FROM graph_events WHERE run_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                            (run_id, after_seq, limit))
    for r in rows:
        r["detail"] = json.loads(r["detail"] or "{}")
    return rows


def last_seq(run_id: str | None = None) -> int:
    if run_id is None:
        return db.fetch_one("SELECT COALESCE(MAX(seq), 0) AS s FROM graph_events")["s"]
    return db.fetch_one("SELECT COALESCE(MAX(seq), 0) AS s FROM graph_events WHERE run_id = ?", (run_id,))["s"]


def changes(object_type: str, object_id: str, limit: int = 50) -> list[dict]:
    return db.fetch_all("SELECT * FROM graph_changes WHERE object_type = ? AND object_id = ? ORDER BY id DESC LIMIT ?",
                        (object_type, object_id, limit))
