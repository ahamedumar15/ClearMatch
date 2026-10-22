"""The dashboard, headless (Streamlit AppTest): officer queue, case view, runs, manual intake."""
import time
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from clearmatch import agent, cases, config, db, llm, tools

pytestmark = pytest.mark.usefixtures("fresh_db")

APP = str(Path(__file__).resolve().parent.parent / "app.py")
RUNS_PAGE = "clearmatch/ui/pages/runs.py"
RUN_ID = "RUN-20261021-100000-abcd"
ENTRY = {"primary_name": "Arkadi Petrovich Volkanov", "aliases": ["Arkadi Volkanoff"], "dob": "1971-08-22",
         "nationality": "Russian Federation", "id_numbers": ["N4471932"], "list_name": "UN", "reference": "SYN-1"}


def _completed_run_with_a_freeze() -> str:
    db.execute("INSERT INTO runs (run_id, status, mode, started_at, notice_file) VALUES (?,?,?,?,?)",
               (RUN_ID, "COMPLETED", "MOCK", db.now(), "notice.txt"))
    entry_id = tools.update_watchlist(dict(ENTRY), "notice.txt", RUN_ID)
    alerts = tools.rescreen_customers(entry_id, RUN_ID)["alerts"]
    freeze = next(a for a in alerts if a["customer_id"] == "C00288")
    db.update_alert(freeze["alert_id"], decision="RECOMMEND_FREEZE", status="PENDING_APPROVAL", reason="r",
                    evidence="[]")
    return freeze["alert_id"]


def _app() -> AppTest:
    return AppTest.from_file(APP, default_timeout=60).run()


def _runs_page() -> AppTest:
    return _app().switch_page(RUNS_PAGE).run()


def _named(at: AppTest, name: str = "S. Fernando") -> AppTest:
    at.sidebar.text_input(key="officer").input(name).run()
    return at


def _main_text(at: AppTest) -> str:
    """What the officer reads on the main page (the sidebar's Admin section keeps the safety-limit settings)."""
    main = at.main
    parts = [m.value for m in main.markdown] + [c.value for c in main.caption]
    parts += [m.label for m in main.metric] + [t.label for t in main.tabs]
    parts += [str(getattr(h, "proto", "")) for h in main.get("html")]
    return "\n".join(parts)


# ---------------------------------------------------------------- queue (landing page)

def test_empty_queue_says_nothing_is_waiting():
    at = _app()
    assert not at.exception
    assert any("Nothing is waiting" in s.value for s in at.success)


def test_the_landing_page_is_the_officer_queue():
    _completed_run_with_a_freeze()
    at = _app()
    assert not at.exception
    assert "Arkadi Volkanoff" in at.dataframe[0].value["customer_name"].tolist()


def test_decision_buttons_stay_disabled_until_the_officer_names_themselves():
    _completed_run_with_a_freeze()
    approve = next(b for b in _app().button if b.label == "Approve freeze")
    assert approve.disabled


def test_named_officer_approves_a_freeze_from_the_queue():
    alert_id = _completed_run_with_a_freeze()
    at = _named(_app())
    next(b for b in at.button if b.label == "Approve freeze").click().run()
    assert not at.exception
    row = db.fetch_one("SELECT status, approver FROM alerts WHERE alert_id = ?", (alert_id,))
    assert row == {"status": "FREEZE_APPROVED", "approver": "S. Fernando"}


def test_the_case_shows_customer_and_designated_person_side_by_side():
    _completed_run_with_a_freeze()
    at = _app()
    comparison = next(d.value for d in at.dataframe if "designated" in d.value.columns)
    assert comparison["field"].tolist() == ["Name", "Date of birth", "ID numbers", "Nationality"]


def test_an_approved_freeze_offers_the_fiu_report_draft():
    alert_id = _completed_run_with_a_freeze()
    cases.officer_decide(alert_id, "approve_freeze", officer="S. Fernando", note="")
    at = _runs_page()
    at.selectbox(key=f"alert_pick_{RUN_ID}").set_value(alert_id).run()
    assert not at.exception
    assert any("FIU report" in str(getattr(d, "proto", "")) for d in at.get("download_button"))


# ---------------------------------------------------------------- runs page

def test_the_runs_page_shows_no_spend_or_token_counts():
    _completed_run_with_a_freeze()
    db.log_cost(RUN_ID, None, "intake_extract", "claude-haiku-5-5", "claude-haiku-5-5", 1200, 300, 0, 0, 0.00027, True)
    text = _main_text(_runs_page())
    assert "tokens" not in text.lower()
    assert "$0.0" not in text


def test_the_alert_table_lists_compliance_fields_only():
    _completed_run_with_a_freeze()
    at = _runs_page()
    table = next(d.value for d in at.dataframe if "alert_id" in d.value.columns)
    assert {"customer_name", "matched_name", "match_score", "decision", "status", "risk_score"} <= set(table.columns)
    assert not {"cost_usd", "turns", "route_model", "cap_hit"} & set(table.columns)


def test_start_button_is_disabled_while_the_kill_switch_is_on():
    config.KILL_FILE.write_text("on", encoding="utf-8")
    at = _app()
    start = next(b for b in at.sidebar.button if b.label == "Receive notice and run agent")
    assert start.disabled


def test_a_duplicate_notice_says_it_was_already_processed():
    clean = str(config.NOTICE_TEMPLATES_DIR / "fiu_2026_014_volkanov.txt")
    first = agent.run_designation(clean, backend="mock")
    agent.run_designation(clean, backend="mock")
    text = _main_text(_runs_page())
    assert "Already on the watchlist" in text
    assert any(first in w.value for w in _runs_page().warning)


# ---------------------------------------------------------------- inbox watcher

def _watcher_on() -> None:
    config.WATCHER_HEARTBEAT.write_text(db.now(), encoding="utf-8")


def _two_runs() -> AppTest:
    """The runs page showing RUN-A, then RUN-B started by the inbox watcher after it loaded."""
    db.execute("INSERT INTO runs (run_id, status, started_at) VALUES ('RUN-A', 'COMPLETED', ?)", (db.now(),))
    at = _runs_page()
    time.sleep(0.01)
    db.execute("INSERT INTO runs (run_id, status, started_at, source) VALUES ('RUN-B', 'COMPLETED', ?, 'inbox')",
               (db.now(),))
    return at


def test_with_the_watcher_on_an_empty_runs_page_mentions_the_inbox():
    _watcher_on()
    try:
        assert any("drop one in the inbox" in i.value for i in _runs_page().info)
    finally:
        config.WATCHER_HEARTBEAT.unlink(missing_ok=True)


def test_the_runs_page_follows_a_run_the_watcher_starts():
    at = _two_runs()
    at.session_state["follow_run"] = "RUN-B"
    at.run()
    assert not at.exception
    assert at.selectbox(key="run_pick").value == "RUN-B"


def test_an_officer_looking_at_an_older_run_gets_a_toast_instead():
    at = _two_runs()
    at.session_state["new_run_toast"] = "RUN-B"
    at.run()
    assert not at.exception
    assert at.selectbox(key="run_pick").value == "RUN-A"
    assert any("RUN-B" in t.value for t in at.toast)


# ---------------------------------------------------------------- manual intake

def test_officer_enters_an_unreadable_designation_and_the_run_continues():
    run_id = agent.run_designation(str(config.NOTICE_TEMPLATES_DIR / "fiu_2026_015_unreadable.txt"), backend="mock")
    at = _named(_runs_page())
    assert not at.exception
    at.text_input(key="mi_name").input("Arkadi Petrovich Volkanov")
    at.text_input(key="mi_dob").input("22/08/1971")
    at.text_input(key="mi_ids").input("N4471932")
    at.text_input(key="mi_nationality").input("Russian Federation")
    at.text_input(key="mi_reference").input("SYN-PF-2026-099")
    next(b for b in at.button if b.label == "Screen the book with this designation").click().run()
    assert not at.exception
    deadline = time.time() + 60
    while time.time() < deadline:
        status = db.fetch_one("SELECT status FROM runs WHERE run_id = ?", (run_id,))["status"]
        if status not in ("RUNNING", "ESCALATED_INTAKE"):
            break
        time.sleep(0.5)
    assert status == "COMPLETED"
    assert db.fetch_one("SELECT status FROM alerts WHERE run_id = ? AND customer_id = 'C00288'",
                        (run_id,))["status"] == "PENDING_APPROVAL"


def test_officer_confirms_a_designation_the_notice_does_not_support(monkeypatch):
    real = llm.MockClient._intake
    monkeypatch.setattr(llm.MockClient, "_intake", staticmethod(lambda text: {**real(text), "dob": "1971-08-23"}))
    run_id = agent.run_designation(str(config.NOTICE_TEMPLATES_DIR / "fiu_2026_014_volkanov.txt"), backend="mock")
    at = _named(_runs_page())
    assert not at.exception
    text = _main_text(at)
    assert "Details to confirm" in text
    assert "Not found in the notice: date of birth" in text
    at.text_input(key="mi_dob").input("22 Aug 1971")
    next(b for b in at.button if b.label == "Screen the book with this designation").click().run()
    assert not at.exception
    deadline = time.time() + 60
    while time.time() < deadline:
        status = db.fetch_one("SELECT status FROM runs WHERE run_id = ?", (run_id,))["status"]
        if status not in ("RUNNING", "AWAITING_CONFIRMATION"):
            break
        time.sleep(0.5)
    assert status == "COMPLETED"
    assert db.fetch_one("SELECT status FROM alerts WHERE run_id = ? AND customer_id = 'C00288'",
                        (run_id,))["status"] == "PENDING_APPROVAL"
