"""Central settings: paths, models, prices and hard caps.

Every number that affects cost or behaviour lives here so the team can tune it in one place.
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Read KEY=VALUE lines from ROOT/.env without overriding real environment variables."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        if value:  # a blank placeholder must not count as a credential
            os.environ.setdefault(key.strip(), value)


_load_dotenv()

DATA_DIR = ROOT / "data"
NOTICE_TEMPLATES_DIR = DATA_DIR / "notices"
CUSTOMERS_CSV = DATA_DIR / "customers.csv"
WATCHLIST_SEED = DATA_DIR / "watchlist_seed.json"
ANSWER_KEY = DATA_DIR / "answer_key.json"


def _runtime_dir() -> Path:
    """SQLite and the kill flag live here. Synced folders (OneDrive) lock files mid-write, so avoid them."""
    if os.environ.get("CLEARMATCH_RUNTIME_DIR"):
        return Path(os.environ["CLEARMATCH_RUNTIME_DIR"])
    if "onedrive" in str(ROOT).lower() and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "ClearMatch" / "runtime"
    return ROOT / "runtime"


RUNTIME_DIR = _runtime_dir()
DB_PATH = RUNTIME_DIR / "clearmatch.db"
KILL_FILE = RUNTIME_DIR / "KILL"
INBOX_DIR = RUNTIME_DIR / "inbox"  # notices as they arrive (runtime state, not sample data)

# Inbox watcher: notices dropped here start a run by themselves, then move to INBOX_DIR.
INCOMING_DIR = Path(os.environ.get("CLEARMATCH_INCOMING_DIR") or RUNTIME_DIR / "incoming")
WATCHER_HEARTBEAT = RUNTIME_DIR / "WATCHER"  # the watcher's last check, shown on the dashboard
WATCH_INTERVAL_S = float(os.environ.get("CLEARMATCH_WATCH_INTERVAL_S", "5"))
WATCH_SETTLE_S = 2.0  # a file changed more recently than this may still be being written

# Models: Haiku for extraction and routine alerts, Sonnet for ambiguous or matching alerts.
HAIKU = "claude-haiku-5-5"
SONNET = "claude-sonnet-5-5"

# USD per million tokens. Cache prices for Haiku are assumed at 0.1x read / 1.25x write of input.
PRICES = {
    HAIKU: {"in": 0.10, "out": 0.50, "cache_read": 0.01, "cache_write": 0.125},
    SONNET: {"in": 2.00, "out": 10.00, "cache_read": 0.20, "cache_write": 2.50},
}

EFFORT = {HAIKU: "low", SONNET: "medium"}
MAX_TOKENS = {HAIKU: 2048, SONNET: 3072}

# Hard caps.
ALERT_COST_CAP_USD = float(os.environ.get("CLEARMATCH_ALERT_CAP_USD", "0.02"))
ALERT_TURN_CAP = int(os.environ.get("CLEARMATCH_ALERT_TURN_CAP", "6"))
DESIGNATION_COST_CAP_USD = float(os.environ.get("CLEARMATCH_DESIGNATION_CAP_USD", "0.50"))
MIN_AFFORDABLE_OUTPUT_TOKENS = 256

# Matching.
MATCH_THRESHOLD = float(os.environ.get("CLEARMATCH_MATCH_THRESHOLD", "85"))

# Triage concurrency.
TRIAGE_WORKERS = int(os.environ.get("CLEARMATCH_TRIAGE_WORKERS", "4"))

# Graph intelligence: traversal and rendering bounds, and the age after which a relationship record is stale.
GRAPH_MAX_DEPTH = int(os.environ.get("CLEARMATCH_GRAPH_MAX_DEPTH", "6"))  # hops from the designated person
GRAPH_MAX_PATHS = 200  # simple paths enumerated per customer before the best one is chosen
GRAPH_MAX_RENDER_NODES = 300  # nodes sent to the browser at once
GRAPH_EXPAND_LIMIT = 25  # relationships added per "expand" of one node
GRAPH_STALE_DAYS = int(os.environ.get("CLEARMATCH_GRAPH_STALE_DAYS", "730"))
GRAPH_POLL_S = float(os.environ.get("CLEARMATCH_GRAPH_POLL_S", "1"))  # graph page refresh while a run is live

# Server-side refusal fallback for Sonnet calls (Claude API only).
ENABLE_FALLBACKS = os.environ.get("CLEARMATCH_FALLBACKS", "1") == "1"


BACKENDS = ("mock", "api", "agent_sdk")
BACKEND_LABELS = {
    "mock": "MOCK",
    "api": "LIVE · Anthropic API",
    "agent_sdk": "LIVE · Claude Agent SDK",
}


def has_api_key() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def has_oauth_token() -> bool:
    return bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"))


def has_credentials() -> bool:
    return has_api_key() or has_oauth_token()


def resolve_backend(explicit: str | None = None) -> str:
    """Pick how models are called.

    mock      : deterministic stand-in, no network.
    api       : Anthropic Messages API (ANTHROPIC_API_KEY).
    agent_sdk : Claude Agent SDK (CLAUDE_CODE_OAUTH_TOKEN from `claude setup-token`).
    Order: explicit argument, CLEARMATCH_BACKEND, CLEARMATCH_MOCK=1, API key, OAuth token, else mock.
    """
    choice = explicit or os.environ.get("CLEARMATCH_BACKEND")
    if choice:
        if choice not in BACKENDS:
            raise ValueError(f"backend must be one of {BACKENDS}, got {choice!r}")
        return choice
    if os.environ.get("CLEARMATCH_MOCK") == "1":
        return "mock"
    if has_api_key():
        return "api"
    if has_oauth_token():
        return "agent_sdk"
    return "mock"


def live_backend() -> str:
    """The live backend the available credentials allow (agent_sdk when nothing is set)."""
    return "api" if has_api_key() else "agent_sdk"
