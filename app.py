"""ClearMatch dashboard: the shared sidebar and the pages (officer queue, runs, watchlist).

streamlit run app.py
"""
import shutil
import threading
import traceback
import uuid
from datetime import datetime

import streamlit as st

from clearmatch import agent, cases, config, db, observe, watch
from clearmatch.agent import run_designation
from clearmatch.graph import service as graph_service

st.set_page_config(page_title="ClearMatch", page_icon=":material/policy:", layout="wide")
db.init_db()
agent.sweep_stale_runs()  # a run whose process died must not block new runs or leave alerts open

QUEUE_PAGE = "clearmatch/ui/pages/queue.py"
RUNS_PAGE = "clearmatch/ui/pages/runs.py"
WATCHLIST_PAGE = "clearmatch/ui/pages/watchlist.py"
GRAPH_PAGE = "clearmatch/ui/pages/graph.py"


def start_run(notice_path, backend: str) -> str | None:
    """Start a run in the background; None if another run (perhaps the inbox watcher's) got there first."""
    run_id = f"RUN-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
    if not agent.claim_run(run_id, backend, "dashboard"):
        return None
    config.INBOX_DIR.mkdir(parents=True, exist_ok=True)
    arrived = config.INBOX_DIR / f"{datetime.now():%Y%m%d-%H%M%S}_{notice_path.name}"
    shutil.copy(notice_path, arrived)
    # In-process thread: the Anthropic SDK is imported once with the app, not on every run.
    # A failure is recorded on the run row (status FAILED, note) by run_designation itself.
    threading.Thread(target=_run_quietly, args=(str(arrived), backend, run_id), daemon=True).start()
    return run_id


def _run_quietly(notice: str, backend: str, run_id: str) -> None:
    try:
        run_designation(notice, backend=backend, run_id=run_id)
    except Exception:
        traceback.print_exc()


# ---------------------------------------------------------------- sidebar

with st.sidebar:
    st.title("ClearMatch")
    st.caption("Designation Response Agent")

    st.text_input("Compliance Officer (your name)", key="officer", placeholder="Required to decide alerts")
    st.metric("Awaiting a Compliance Officer", len(cases.officer_queue()),
              help="Freeze recommendations and escalations, all runs")
    st.metric("Graph findings to review", len(graph_service.findings(statuses=graph_service.FINDING_AWAITING[:2])),
              help="Potential relationships found in the records, awaiting an officer. Separate from alerts.")

    st.divider()
    backend_names = {"agent_sdk": "Live: Claude Agent SDK (OAuth token)", "api": "Live: Anthropic API key",
                     "mock": "Mock: no model calls"}
    backend = st.radio("Model backend", list(backend_names), format_func=backend_names.get,
                       index=list(backend_names).index(config.resolve_backend()), key="backend")
    if backend == "api" and not config.has_api_key():
        st.warning("No ANTHROPIC_API_KEY found. Add it to .env or pick another backend.")
    if backend == "agent_sdk" and not config.has_oauth_token():
        st.info("No CLAUDE_CODE_OAUTH_TOKEN in .env. The Agent SDK will try this machine's Claude Code login.")

    notices = sorted(config.NOTICE_TEMPLATES_DIR.glob("*.txt"))
    notice = st.selectbox("FIU notice to receive", notices, format_func=lambda p: p.name)
    blocker = agent.start_blocker()
    if st.button("Receive notice and run agent", type="primary", width="stretch", disabled=bool(blocker)):
        started = start_run(notice, backend)
        if started:
            st.session_state.run_pick = started
            st.switch_page(RUNS_PAGE)
        st.caption(agent.start_blocker() or "Another run started first. Try again.")
    elif blocker:
        st.caption(blocker)
    st.caption(watch.status_line())

    if config.KILL_FILE.exists():
        st.error("Kill switch is ON. Model calls are blocked.")
        if st.button("Release kill switch", width="stretch"):
            config.KILL_FILE.unlink(missing_ok=True)
            db.audit(st.session_state.get("run_pick"), st.session_state.get("officer") or "operator",
                     "kill_switch_released")
            st.rerun()
    elif st.button("Kill switch: stop all agents", width="stretch"):
        config.KILL_FILE.parent.mkdir(parents=True, exist_ok=True)
        config.KILL_FILE.write_text(db.now(), encoding="utf-8")
        db.audit(st.session_state.get("run_pick"), st.session_state.get("officer") or "operator",
                 "kill_switch_pressed")
        st.rerun()

    st.caption(f"Name match threshold {config.MATCH_THRESHOLD:.0f}/100.")
    with st.expander("Admin"):
        st.caption(
            f"Safety limits per agent: ${config.ALERT_COST_CAP_USD:.2f} and {config.ALERT_TURN_CAP} turns; "
            f"${config.DESIGNATION_COST_CAP_USD:.2f} per designation. An agent that reaches a limit stops and its "
            "alert goes to a human.")
        st.caption(f"LangSmith tracing: on, project `{observe.project()}`" if observe.enabled()
                   else "LangSmith tracing: off (set LANGSMITH_API_KEY in .env)")
        if st.button("Reset all demo data"):
            db.init_db(reset=True)
            st.session_state.pop("run_pick", None)
            st.rerun()


st.navigation([
    st.Page(QUEUE_PAGE, title="Officer queue", icon=":material/inbox:", default=True),
    st.Page(RUNS_PAGE, title="Runs", icon=":material/play_circle:"),
    st.Page(GRAPH_PAGE, title="Graph Intelligence", icon=":material/hub:"),
    st.Page(WATCHLIST_PAGE, title="Watchlist", icon=":material/list_alt:"),
]).run()
