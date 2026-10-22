"""Typed graph records, their validation, and the SQLite tables that hold them.

IDs are stable internal identifiers, never names: a three-letter type prefix, a dash, then letters, digits, dots,
underscores or dashes (CUS-C00288, ORG-0001, DSP-SYN-PF-2026-014).
"""
import re
from dataclasses import dataclass, field

NODE_TYPES = ("PERSON", "CUSTOMER", "DESIGNATED_PERSON", "ORGANIZATION", "ACCOUNT", "ADDRESS", "TRANSACTION",
              "SANCTIONS_DESIGNATION", "EVIDENCE")
NODE_PREFIX = {"PERSON": "PER", "CUSTOMER": "CUS", "DESIGNATED_PERSON": "DSP", "ORGANIZATION": "ORG",
               "ACCOUNT": "ACC", "ADDRESS": "ADR", "TRANSACTION": "TXN", "SANCTIONS_DESIGNATION": "DES",
               "EVIDENCE": "EVD"}
EDGE_TYPES = ("OWNS", "DIRECTOR_OF", "CONTROLS", "RELATED_TO", "ACCOUNT_HOLDER", "AUTHORIZED_SIGNATORY",
              "TRANSFERRED_TO", "SHARES_ADDRESS", "MATCHED_TO", "DESIGNATED_BY", "SUPPORTED_BY")
# How a relationship is known: stated in a cited source, derived by a rule, contradicted by a source, or asserted
# without a source that confirms it.
BASES = ("evidenced", "inferred", "disputed", "unverified")
# Where a relationship stands with the Compliance team.
REVIEW_STATUSES = ("unreviewed", "under_review", "confirmed", "dismissed", "cleared", "freeze_recommended")
EVIDENCE_SOURCES = ("corporate_registry", "account_record", "transaction_record", "fiu_notice", "screening",
                    "customer_declaration", "officer_entry")

ID_RE = re.compile(r"^[A-Z]{3}-[A-Za-z0-9._-]{1,80}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def valid_id(value: str) -> bool:
    return isinstance(value, str) and bool(ID_RE.match(value))


def check_id(value: str, prefix: str | None = None) -> str:
    """Return the ID if it is well formed (and has the prefix, when given); raise ValueError otherwise."""
    if not valid_id(value) or (prefix and not value.startswith(prefix + "-")):
        raise ValueError(f"Invalid graph ID {value!r}" + (f" (expected {prefix}-…)" if prefix else ""))
    return value


def safe_suffix(text: str) -> str:
    """Make free text (a designation reference, a customer ID) usable inside a graph ID."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (text or "").strip()).strip("-")
    if not cleaned:
        raise ValueError(f"Cannot build a graph ID from {text!r}")
    return cleaned[:80]


def _check_date(name: str, value: str | None) -> None:
    if value and not DATE_RE.match(value):
        raise ValueError(f"{name} must be an ISO date, got {value!r}")


@dataclass
class Evidence:
    evidence_id: str
    source_type: str
    source_ref: str  # the document or system record, e.g. "Synthetic registry filing SC-RF-2026-0412"
    title: str
    excerpt: str = ""
    observed_at: str | None = None
    synthetic: bool = True

    def validate(self) -> "Evidence":
        check_id(self.evidence_id, "EVD")
        if self.source_type not in EVIDENCE_SOURCES:
            raise ValueError(f"Unknown evidence source type {self.source_type!r}")
        if not self.source_ref.strip() or not self.title.strip():
            raise ValueError("Evidence needs a source reference and a title")
        _check_date("observed_at", self.observed_at)
        return self


@dataclass
class Node:
    node_id: str
    node_type: str
    label: str
    ref_id: str | None = None  # the existing record it stands for, e.g. a customer ID
    attrs: dict = field(default_factory=dict)
    synthetic: bool = True
    observed_at: str | None = None

    def validate(self) -> "Node":
        if self.node_type not in NODE_TYPES:
            raise ValueError(f"Unknown node type {self.node_type!r}")
        check_id(self.node_id, NODE_PREFIX[self.node_type])
        if not self.label.strip():
            raise ValueError(f"{self.node_id} needs a label")
        _check_date("observed_at", self.observed_at)
        return self


@dataclass
class Edge:
    edge_id: str
    src: str
    dst: str
    rel_type: str
    evidence_id: str | None
    basis: str = "evidenced"
    review_status: str = "unreviewed"
    observed_at: str | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    confidence: float | None = None  # extraction or match certainty, 0-1, only when meaningful
    attrs: dict = field(default_factory=dict)  # e.g. {"pct": 70.0} on OWNS
    run_id: str | None = None

    def validate(self) -> "Edge":
        check_id(self.edge_id, "EDG")
        check_id(self.src)
        check_id(self.dst)
        if self.src == self.dst:
            raise ValueError(f"{self.edge_id} links {self.src} to itself")
        if self.rel_type not in EDGE_TYPES:
            raise ValueError(f"Unknown relationship type {self.rel_type!r}")
        if self.basis not in BASES:
            raise ValueError(f"Unknown basis {self.basis!r}")
        if self.review_status not in REVIEW_STATUSES:
            raise ValueError(f"Unknown review status {self.review_status!r}")
        if self.basis == "evidenced" and not self.evidence_id:
            raise ValueError(f"{self.edge_id} is marked evidenced but cites no evidence")
        if self.evidence_id:
            check_id(self.evidence_id, "EVD")
        for name in ("observed_at", "valid_from", "valid_to"):
            _check_date(name, getattr(self, name))
        if self.confidence is not None and not 0 <= self.confidence <= 1:
            raise ValueError("confidence must be between 0 and 1")
        pct = self.attrs.get("pct")
        if pct is not None and (self.rel_type != "OWNS" or not 0 < float(pct) <= 100):
            raise ValueError("pct belongs on an OWNS edge and must be in (0, 100]")
        return self


SCHEMA = """
CREATE TABLE IF NOT EXISTS graph_evidence (
    evidence_id TEXT PRIMARY KEY, source_type TEXT NOT NULL, source_ref TEXT NOT NULL, title TEXT NOT NULL,
    excerpt TEXT, content_hash TEXT NOT NULL, synthetic INTEGER NOT NULL DEFAULT 1, observed_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS graph_nodes (
    node_id TEXT PRIMARY KEY, node_type TEXT NOT NULL, label TEXT NOT NULL, ref_id TEXT, attrs TEXT,
    synthetic INTEGER NOT NULL DEFAULT 1, first_observed TEXT, last_observed TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS graph_edges (
    edge_id TEXT PRIMARY KEY, src TEXT NOT NULL REFERENCES graph_nodes(node_id),
    dst TEXT NOT NULL REFERENCES graph_nodes(node_id), rel_type TEXT NOT NULL,
    evidence_id TEXT REFERENCES graph_evidence(evidence_id), basis TEXT NOT NULL, review_status TEXT NOT NULL,
    observed_at TEXT, valid_from TEXT, valid_to TEXT, confidence REAL, attrs TEXT, run_id TEXT,
    version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    CHECK (src <> dst)
);
CREATE TABLE IF NOT EXISTS graph_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, event_key TEXT NOT NULL, event_type TEXT NOT NULL,
    node_id TEXT, edge_id TEXT, finding_id TEXT, evidence_id TEXT, actor TEXT NOT NULL, summary TEXT NOT NULL,
    detail TEXT, ts TEXT NOT NULL,
    UNIQUE (run_id, event_key)
);
CREATE TABLE IF NOT EXISTS graph_findings (
    finding_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, entry_id TEXT, customer_id TEXT NOT NULL,
    customer_node TEXT NOT NULL, designated_node TEXT NOT NULL, finding_type TEXT NOT NULL,
    path_nodes TEXT NOT NULL, path_edges TEXT NOT NULL, path_length INTEGER NOT NULL, alternate_paths INTEGER,
    indirect_interest REAL, interest_note TEXT, evidence_completeness TEXT NOT NULL, signals TEXT NOT NULL,
    explanation TEXT NOT NULL, status TEXT NOT NULL, officer TEXT, note TEXT, decided_at TEXT,
    version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    UNIQUE (run_id, customer_node)
);
CREATE TABLE IF NOT EXISTS graph_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, object_type TEXT NOT NULL, object_id TEXT NOT NULL, change TEXT NOT NULL,
    actor TEXT NOT NULL, run_id TEXT, before TEXT, after TEXT, ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gnodes_type ON graph_nodes (node_type);
CREATE INDEX IF NOT EXISTS idx_gnodes_ref ON graph_nodes (ref_id);
CREATE INDEX IF NOT EXISTS idx_gedges_src ON graph_edges (src);
CREATE INDEX IF NOT EXISTS idx_gedges_dst ON graph_edges (dst);
CREATE INDEX IF NOT EXISTS idx_gedges_rel ON graph_edges (rel_type);
CREATE INDEX IF NOT EXISTS idx_gevents_run ON graph_events (run_id, seq);
CREATE INDEX IF NOT EXISTS idx_gfind_status ON graph_findings (status);
CREATE INDEX IF NOT EXISTS idx_gfind_run ON graph_findings (run_id);
CREATE INDEX IF NOT EXISTS idx_gchanges_obj ON graph_changes (object_type, object_id);
"""
