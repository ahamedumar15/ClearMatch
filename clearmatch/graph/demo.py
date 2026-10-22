"""The synthetic relationship fixture: a corporate registry, accounts and transactions around existing customers.

Every company, person, account, transaction, address and filing here is invented for the Code Crunch demo, and
every relationship cites a synthetic source record. The customers are the existing synthetic customers (by ID).
The fixture loads with the database (and again after a demo reset) and is deterministic: loading it twice
changes nothing.

What it contains, around the designation in data/notices/fiu_2026_014_volkanov.txt:
- a registry person whose date of birth and passport agree with the designation, who owns 70% of Northgate
  Maritime Holdings, which owns 80% of Bluewater Freight Lanka, co-owned by customer C00407 (indirect ownership)
- a company where that person and customer C00444 are both directors, on an old filing (common director, stale)
- a payment from customer C00481's account to Northgate's account (transaction link)
- a director recorded only as "A. Volkanov" with no identifiers, in a company customer C00148 declared a share of
  (ambiguous: incomplete evidence)
- customer C00259 registered at that company's address and nothing else (shared address alone: no finding)
- conflicting ownership filings, and a near-duplicate company record
- customer C00185 in an unconnected company (unrelated: no finding)
"""
from .. import db
from . import store
from .schema import Edge, Evidence, Node

SYNTHETIC = "Synthetic demo record"

EVIDENCE = [
    ("EVD-REG-0412", "corporate_registry", "Synthetic registry filing SC-RF-2026-0412", "Northgate shareholder register",
     "Arkadi Petrovich VOLKANOV (b. 22.08.1971, passport N4471932): 7,000 of 10,000 shares; director.", "2026-03-14"),
    ("EVD-REG-0533", "corporate_registry", "Synthetic registry filing LK-PV-2026-0533", "Bluewater Freight Lanka share register",
     "Northgate Maritime Holdings Ltd: 80%. Arjun Thambiah: 20%.", "2026-05-02"),
    ("EVD-REG-0533B", "corporate_registry", "Synthetic registry filing LK-PV-2026-0533", "Bluewater Freight Lanka officers",
     "Authorised signatory on the company's operating account: Arjun Thambiah.", "2026-05-02"),
    ("EVD-REG-0198", "corporate_registry", "Synthetic registry filing LK-LLP-2022-0198", "Lumen Trade Partners directors",
     "Directors: A. P. Volkanov; Priya Selvarajah.", "2022-06-30"),
    ("EVD-REG-0301", "corporate_registry", "Synthetic registry filing LK-LLP-2025-0301", "Lumen Trade Partners members 2025",
     "Dmitri Sorokin: 50% member interest.", "2025-02-11"),
    ("EVD-REG-0117", "corporate_registry", "Synthetic annual return LK-LLP-2023-0117", "Lumen Trade Partners members 2023",
     "Dmitri Sorokin: 35% member interest.", "2023-03-20"),
    ("EVD-PRS-0009", "corporate_registry", "Synthetic press summary PR-2025-0009", "Trade press summary",
     "Describes Dmitri Sorokin as a business associate of A. P. Volkanov. Not a registry record.", "2025-09-01"),
    ("EVD-REG-0750", "corporate_registry", "Synthetic registry filing LK-PV-2024-0750", "Volkan Shipping Agency directors",
     "Director: A. Volkanov. No date of birth or ID recorded.", "2024-11-18"),
    ("EVD-DEC-0148", "customer_declaration", "Synthetic KYC declaration KD-C00148-2025", "Customer self-declaration",
     "Customer declares a 25% shareholding in Volkan Shipping Agency. Not yet checked against the registry.", "2025-01-09"),
    ("EVD-REG-0750A", "corporate_registry", "Synthetic registry filing LK-PV-2024-0750", "Volkan Shipping Agency address",
     "Registered office: Level 4, 12 Harbour Road, Colombo 01.", "2024-11-18"),
    ("EVD-KYC-0259A", "account_record", "Synthetic KYC address record KA-C00259", "Customer correspondence address",
     "Correspondence address: Level 4, 12 Harbour Road, Colombo 01.", "2025-06-12"),
    ("EVD-REG-0413", "corporate_registry", "Synthetic registry filing SC-RF-2026-0413", "Northgate registered office",
     "Registered office: Suite 9, Marina House, Victoria.", "2026-03-14"),
    ("EVD-REG-0802", "corporate_registry", "Synthetic registry filing SC-RF-2025-0802", "Northgate Maritime Holdings Limited",
     "Registered office: Suite 9, Marina House, Victoria. Shareholders not filed.", "2025-08-08"),
    ("EVD-ACC-0001", "account_record", "Synthetic correspondent account record CA-0001", "Northgate settlement account",
     "Account ****7781 at a correspondent bank, held by Northgate Maritime Holdings Ltd.", "2026-04-01"),
    ("EVD-ACC-0002", "account_record", "Synthetic account record AC-0002", "Bluewater operating account",
     "Account ****0412 held by Bluewater Freight Lanka (Pvt) Ltd.", "2026-05-10"),
    ("EVD-ACC-0003", "account_record", "Synthetic account record AC-0003", "Customer current account",
     "Account ****5520 held by customer C00481.", "2026-01-15"),
    ("EVD-TXN-0001", "transaction_record", "Synthetic payment record TX-2026-071401", "Outgoing payment",
     "USD 48,000 from ****5520 to ****7781 on 2026-07-14, reference 'freight advance'.", "2026-07-14"),
    ("EVD-ACC-0004", "account_record", "Synthetic account record AC-0004", "Customer current account",
     "Account ****3105 held by customer C00185.", "2025-11-02"),
    ("EVD-ACC-0005", "account_record", "Synthetic account record AC-0005", "Customer current account",
     "Account ****9930 held by customer C00288.", "2025-04-09"),
    ("EVD-REG-0644", "corporate_registry", "Synthetic registry filing LK-PV-2025-0644", "Kandy Tea Exporters officers",
     "Director: Iresha Abeysekera. Controlling shareholder: Nadia Perera.", "2025-10-03"),
    ("EVD-TXN-0002", "transaction_record", "Synthetic payment record TX-2026-090203", "Outgoing payment",
     "LKR 1,250,000 from ****3105 to ****2290 on 2026-09-02, reference 'tea auction'.", "2026-09-02"),
    ("EVD-ACC-0006", "account_record", "Synthetic account record AC-0006", "Kandy Tea Exporters account",
     "Account ****2290 held by Kandy Tea Exporters (Pvt) Ltd.", "2025-10-03"),
]

NODES = [
    ("PER-0001", "PERSON", "Arkadi Petrovich Volkanov", {"dob": "1971-08-22", "id_numbers": ["N4471932"],
                                                          "nationality": "Russian", "role": "Registry shareholder"}),
    ("PER-0002", "PERSON", "A. Volkanov", {"role": "Registry director, no identifiers recorded"}),
    ("PER-0003", "PERSON", "Dmitri Sorokin", {"nationality": "Russian", "role": "Registry member"}),
    ("PER-0004", "PERSON", "Nadia Perera", {"nationality": "Sri Lankan", "role": "Registry shareholder"}),
    ("ORG-0001", "ORGANIZATION", "Northgate Maritime Holdings Ltd", {"jurisdiction": "Seychelles (synthetic)"}),
    ("ORG-0002", "ORGANIZATION", "Bluewater Freight Lanka (Pvt) Ltd", {"jurisdiction": "Sri Lanka (synthetic)"}),
    ("ORG-0003", "ORGANIZATION", "Lumen Trade Partners LLP", {"jurisdiction": "Sri Lanka (synthetic)"}),
    ("ORG-0004", "ORGANIZATION", "Volkan Shipping Agency (Pvt) Ltd", {"jurisdiction": "Sri Lanka (synthetic)"}),
    ("ORG-0005", "ORGANIZATION", "Northgate Maritime Holdings Limited", {"jurisdiction": "Seychelles (synthetic)"}),
    ("ORG-0006", "ORGANIZATION", "Kandy Tea Exporters (Pvt) Ltd", {"jurisdiction": "Sri Lanka (synthetic)"}),
    ("ACC-0001", "ACCOUNT", "Account ****7781", {"held_at": "Correspondent bank (synthetic)"}),
    ("ACC-0002", "ACCOUNT", "Account ****0412", {"held_at": "This bank"}),
    ("ACC-0003", "ACCOUNT", "Account ****5520", {"held_at": "This bank"}),
    ("ACC-0004", "ACCOUNT", "Account ****3105", {"held_at": "This bank"}),
    ("ACC-0005", "ACCOUNT", "Account ****9930", {"held_at": "This bank"}),
    ("ACC-0006", "ACCOUNT", "Account ****2290", {"held_at": "This bank"}),
    ("TXN-0001", "TRANSACTION", "USD 48,000 · 14 Jul 2026", {"amount": 48000, "currency": "USD", "date": "2026-07-14"}),
    ("TXN-0002", "TRANSACTION", "LKR 1,250,000 · 2 Sep 2026", {"amount": 1250000, "currency": "LKR",
                                                               "date": "2026-09-02"}),
    ("ADR-0001", "ADDRESS", "Level 4, 12 Harbour Road, Colombo 01", {}),
    ("ADR-0002", "ADDRESS", "Suite 9, Marina House, Victoria", {}),
]

CUSTOMERS = ["C00407", "C00444", "C00481", "C00148", "C00259", "C00185", "C00288"]

# (edge, src, dst, type, evidence, basis, valid_from, valid_to, attrs)
EDGES = [
    ("EDG-F001", "PER-0001", "ORG-0001", "OWNS", "EVD-REG-0412", "evidenced", "2021-02-01", None, {"pct": 70.0}),
    ("EDG-F002", "PER-0001", "ORG-0001", "DIRECTOR_OF", "EVD-REG-0412", "evidenced", "2021-02-01", None, {}),
    ("EDG-F003", "ORG-0001", "ORG-0002", "OWNS", "EVD-REG-0533", "evidenced", "2023-09-01", None, {"pct": 80.0}),
    ("EDG-F004", "CUS-C00407", "ORG-0002", "OWNS", "EVD-REG-0533", "evidenced", "2023-09-01", None, {"pct": 20.0}),
    ("EDG-F005", "CUS-C00407", "ACC-0002", "AUTHORIZED_SIGNATORY", "EVD-REG-0533B", "evidenced", "2024-01-10", None, {}),
    ("EDG-F006", "ORG-0002", "ACC-0002", "ACCOUNT_HOLDER", "EVD-ACC-0002", "evidenced", "2023-10-01", None, {}),
    ("EDG-F007", "PER-0001", "ORG-0003", "DIRECTOR_OF", "EVD-REG-0198", "evidenced", "2019-04-01", None, {}),
    ("EDG-F008", "CUS-C00444", "ORG-0003", "DIRECTOR_OF", "EVD-REG-0198", "evidenced", "2019-04-01", None, {}),
    ("EDG-F009", "PER-0003", "ORG-0003", "OWNS", "EVD-REG-0301", "evidenced", "2025-01-01", None, {"pct": 50.0}),
    ("EDG-F010", "PER-0003", "ORG-0003", "OWNS", "EVD-REG-0117", "evidenced", "2023-01-01", None, {"pct": 35.0}),
    ("EDG-F011", "PER-0001", "PER-0003", "RELATED_TO", "EVD-PRS-0009", "unverified", None, None,
     {"relation": "business associate (press report)"}),
    ("EDG-F012", "ORG-0001", "ACC-0001", "ACCOUNT_HOLDER", "EVD-ACC-0001", "evidenced", "2022-05-01", None, {}),
    ("EDG-F013", "CUS-C00481", "ACC-0003", "ACCOUNT_HOLDER", "EVD-ACC-0003", "evidenced", "2018-03-01", None, {}),
    ("EDG-F014", "ACC-0003", "TXN-0001", "TRANSFERRED_TO", "EVD-TXN-0001", "evidenced", "2026-07-14", "2026-07-14", {}),
    ("EDG-F015", "TXN-0001", "ACC-0001", "TRANSFERRED_TO", "EVD-TXN-0001", "evidenced", "2026-07-14", "2026-07-14", {}),
    ("EDG-F016", "PER-0002", "ORG-0004", "DIRECTOR_OF", "EVD-REG-0750", "evidenced", "2024-11-18", None, {}),
    ("EDG-F017", "CUS-C00148", "ORG-0004", "OWNS", "EVD-DEC-0148", "unverified", None, None, {"pct": 25.0}),
    ("EDG-F018", "ORG-0004", "ADR-0001", "SHARES_ADDRESS", "EVD-REG-0750A", "evidenced", "2024-11-18", None, {}),
    ("EDG-F019", "CUS-C00259", "ADR-0001", "SHARES_ADDRESS", "EVD-KYC-0259A", "evidenced", "2025-06-12", None, {}),
    ("EDG-F020", "ORG-0001", "ADR-0002", "SHARES_ADDRESS", "EVD-REG-0413", "evidenced", "2021-02-01", None, {}),
    ("EDG-F021", "ORG-0005", "ADR-0002", "SHARES_ADDRESS", "EVD-REG-0802", "evidenced", "2025-08-08", None, {}),
    ("EDG-F022", "CUS-C00185", "ORG-0006", "DIRECTOR_OF", "EVD-REG-0644", "evidenced", "2020-01-01", None, {}),
    ("EDG-F023", "PER-0004", "ORG-0006", "CONTROLS", "EVD-REG-0644", "evidenced", "2020-01-01", None, {}),
    ("EDG-F024", "CUS-C00185", "ACC-0004", "ACCOUNT_HOLDER", "EVD-ACC-0004", "evidenced", "2019-07-01", None, {}),
    ("EDG-F025", "ACC-0004", "TXN-0002", "TRANSFERRED_TO", "EVD-TXN-0002", "evidenced", "2026-09-02", "2026-09-02", {}),
    ("EDG-F026", "TXN-0002", "ACC-0006", "TRANSFERRED_TO", "EVD-TXN-0002", "evidenced", "2026-09-02", "2026-09-02", {}),
    ("EDG-F027", "ORG-0006", "ACC-0006", "ACCOUNT_HOLDER", "EVD-ACC-0006", "evidenced", "2020-02-01", None, {}),
    ("EDG-F028", "CUS-C00288", "ACC-0005", "ACCOUNT_HOLDER", "EVD-ACC-0005", "evidenced", "2025-04-09", None, {}),
]

MARKER_EDGE = EDGES[-1][0]  # written last, so it exists only after a complete load


def customer_node(customer_id: str) -> Node:
    """The graph node for an existing customer: its ID and display name only, never the KYC record."""
    row = db.fetch_one("SELECT customer_id, full_name FROM customers WHERE customer_id = ?", (customer_id,))
    if not row:
        raise ValueError(f"Unknown customer {customer_id}")
    return Node(f"CUS-{row['customer_id']}", "CUSTOMER", row["full_name"], ref_id=row["customer_id"],
                synthetic=True)


def load_fixture(actor: str = "demo_fixture") -> None:
    """Write the fixture. Idempotent: records that already match are left alone."""
    observed = {e[0]: e[5] for e in EVIDENCE}
    for evidence_id, source_type, ref, title, excerpt, when in EVIDENCE:
        store.upsert_evidence(Evidence(evidence_id, source_type, ref, title, excerpt, when), actor=actor)
    for node_id, node_type, label, attrs in NODES:
        store.upsert_node(Node(node_id, node_type, label, attrs={**attrs, "note": SYNTHETIC}), actor=actor)
    for customer_id in CUSTOMERS:
        store.upsert_node(customer_node(customer_id), actor=actor)
    for edge_id, src, dst, rel, evidence_id, basis, valid_from, valid_to, attrs in EDGES:
        store.upsert_edge(Edge(edge_id, src, dst, rel, evidence_id, basis=basis, observed_at=observed[evidence_id],
                               valid_from=valid_from, valid_to=valid_to, attrs=attrs), actor=actor)


def ensure_fixture() -> None:
    """Load the fixture once per database (db.init_db calls this, including after a demo reset)."""
    if db.fetch_one("SELECT COUNT(*) AS n FROM customers")["n"] == 0:
        return
    if not db.fetch_one("SELECT 1 AS ok FROM graph_edges WHERE edge_id = ?", (MARKER_EDGE,)):
        load_fixture()
