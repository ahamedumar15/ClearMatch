"""SQLite store: watchlist, customers, alerts, decisions, cost log, audit log and run timeline.

Each call opens its own connection so the agent's worker threads and the dashboard process
can share one file safely (WAL mode plus a busy timeout).
"""
import csv
import json
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timezone

from . import config
from .graph.schema import SCHEMA as GRAPH_SCHEMA

_write_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    customer_id TEXT PRIMARY KEY, full_name TEXT, dob TEXT, nationality TEXT, nic TEXT,
    passport_no TEXT, address TEXT, occupation TEXT, account_opened TEXT, risk_tier TEXT,
    account_status TEXT
);
CREATE TABLE IF NOT EXISTS watchlist (
    entry_id TEXT PRIMARY KEY, primary_name TEXT, aliases TEXT, dob TEXT, nationality TEXT,
    id_numbers TEXT, list_name TEXT, reference TEXT, source_notice TEXT, added_at TEXT, run_id TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, notice_file TEXT, mode TEXT, status TEXT, started_at TEXT,
    finished_at TEXT, notice_received TEXT, list_updated TEXT, rescreen_done TEXT,
    recommendation_submitted TEXT, customers_screened INTEGER, entry_id TEXT, note TEXT, trace_url TEXT,
    source TEXT
);
CREATE TABLE IF NOT EXISTS alerts (
    alert_id TEXT PRIMARY KEY, run_id TEXT, customer_id TEXT, entry_id TEXT, customer_name TEXT,
    matched_name TEXT, match_score REAL, route_model TEXT, route_reason TEXT, status TEXT,
    decision TEXT, risk_score INTEGER, reason TEXT, evidence TEXT, cost_usd REAL DEFAULT 0,
    turns INTEGER DEFAULT 0, cap_hit TEXT, policy_override TEXT, approver TEXT,
    approval_note TEXT, created_at TEXT, decided_at TEXT, submitted_at TEXT, approved_at TEXT
);
CREATE TABLE IF NOT EXISTS cost_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, alert_id TEXT, step TEXT,
    requested_model TEXT, served_model TEXT, input_tokens INTEGER, output_tokens INTEGER,
    cache_read_tokens INTEGER, cache_write_tokens INTEGER, cost_usd REAL, mock INTEGER, ts TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, alert_id TEXT, actor TEXT, event TEXT,
    detail TEXT, ts TEXT
);
CREATE INDEX IF NOT EXISTS idx_alerts_run ON alerts (run_id);
CREATE INDEX IF NOT EXISTS idx_alerts_status ON alerts (status);
CREATE INDEX IF NOT EXISTS idx_cost_run ON cost_log (run_id);
CREATE INDEX IF NOT EXISTS idx_cost_alert ON cost_log (alert_id);
CREATE INDEX IF NOT EXISTS idx_audit_run ON audit_log (run_id);
CREATE INDEX IF NOT EXISTS idx_audit_alert ON audit_log (alert_id);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def connect() -> sqlite3.Connection:
    config.RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db(reset: bool = False) -> None:
    """Create tables and load customers and the seed watchlist if they are empty."""
    if reset and config.DB_PATH.exists():
        for suffix in ("", "-wal", "-shm"):
            path = config.DB_PATH.with_name(config.DB_PATH.name + suffix)
            if path.exists():
                path.unlink()
    with _write_lock, closing(connect()) as conn:
        conn.executescript(SCHEMA + GRAPH_SCHEMA)
        run_cols = {r[1] for r in conn.execute("PRAGMA table_info(runs)")}
        if "trace_url" not in run_cols:  # databases created before LangSmith links existed
            conn.execute("ALTER TABLE runs ADD COLUMN trace_url TEXT")
        if "source" not in run_cols:  # databases created before the inbox watcher existed
            conn.execute("ALTER TABLE runs ADD COLUMN source TEXT")
        if conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0:
            if not config.CUSTOMERS_CSV.exists():
                raise FileNotFoundError(
                    f"{config.CUSTOMERS_CSV} not found. Run: python scripts/make_data.py"
                )
            with open(config.CUSTOMERS_CSV, newline="", encoding="utf-8") as f:
                rows = list(csv.DictReader(f))
            cols = [
                "customer_id", "full_name", "dob", "nationality", "nic", "passport_no",
                "address", "occupation", "account_opened", "risk_tier", "account_status",
            ]
            conn.executemany(
                f"INSERT INTO customers ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                [[r.get(c, "") for c in cols] for r in rows],
            )
        if conn.execute("SELECT COUNT(*) FROM watchlist").fetchone()[0] == 0 and config.WATCHLIST_SEED.exists():
            seed = json.loads(config.WATCHLIST_SEED.read_text(encoding="utf-8"))
            for e in seed:
                conn.execute(
                    "INSERT INTO watchlist VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        e["entry_id"], e["primary_name"], json.dumps(e.get("aliases", [])),
                        e.get("dob", ""), e.get("nationality", ""), json.dumps(e.get("id_numbers", [])),
                        e.get("list_name", ""), e.get("reference", ""), "seed", e.get("added_at", ""), None,
                    ),
                )
        conn.commit()
    from .graph import demo  # late import: the graph package uses this module

    demo.ensure_fixture()


@contextmanager
def transaction():
    """One connection, committed on success and rolled back on error, holding this process's write lock."""
    with _write_lock, closing(connect()) as conn:
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


def execute(sql: str, params: tuple | list = ()) -> int:
    with _write_lock, closing(connect()) as conn:
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.lastrowid


def fetch_all(sql: str, params: tuple | list = ()) -> list[dict]:
    with closing(connect()) as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def fetch_one(sql: str, params: tuple | list = ()) -> dict | None:
    rows = fetch_all(sql, params)
    return rows[0] if rows else None


def _update(table: str, key_col: str, key: str, fields: dict) -> None:
    if not fields:
        return
    sets = ", ".join(f"{k} = ?" for k in fields)
    execute(f"UPDATE {table} SET {sets} WHERE {key_col} = ?", [*fields.values(), key])


def update_run(run_id: str, **fields) -> None:
    _update("runs", "run_id", run_id, fields)


def update_alert(alert_id: str, **fields) -> None:
    _update("alerts", "alert_id", alert_id, fields)


def _update_if(table: str, key_col: str, key: str, statuses: tuple[str, ...], fields: dict) -> bool:
    sets = ", ".join(f"{k} = ?" for k in fields)
    marks = ",".join("?" * len(statuses))
    with _write_lock, closing(connect()) as conn:
        cur = conn.execute(f"UPDATE {table} SET {sets} WHERE {key_col} = ? AND status IN ({marks})",
                           [*fields.values(), key, *statuses])
        conn.commit()
        return cur.rowcount == 1


def update_alert_if(alert_id: str, statuses: tuple[str, ...], **fields) -> bool:
    """Update only while the alert is still in one of these statuses. False if it has moved on."""
    return _update_if("alerts", "alert_id", alert_id, statuses, fields)


def update_run_if(run_id: str, statuses: tuple[str, ...], **fields) -> bool:
    """Update only while the run is still in one of these statuses. False if it has moved on."""
    return _update_if("runs", "run_id", run_id, statuses, fields)


def audit(run_id: str | None, actor: str, event: str, detail: dict | str | None = None,
          alert_id: str | None = None) -> None:
    if detail is not None and not isinstance(detail, str):
        detail = json.dumps(detail, default=str)
    execute(
        "INSERT INTO audit_log (run_id, alert_id, actor, event, detail, ts) VALUES (?,?,?,?,?,?)",
        (run_id, alert_id, actor, event, detail, now()),
    )


def log_cost(run_id: str, alert_id: str | None, step: str, requested_model: str, served_model: str,
             input_tokens: int, output_tokens: int, cache_read: int, cache_write: int,
             cost_usd: float, mock: bool) -> None:
    execute(
        "INSERT INTO cost_log (run_id, alert_id, step, requested_model, served_model, input_tokens, "
        "output_tokens, cache_read_tokens, cache_write_tokens, cost_usd, mock, ts) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, alert_id, step, requested_model, served_model, input_tokens, output_tokens,
         cache_read, cache_write, cost_usd, int(mock), now()),
    )
