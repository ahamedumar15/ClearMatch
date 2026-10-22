"""Case lifecycle: watchlist entries, alert IDs, officer decisions, run guards and interrupted runs."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from clearmatch import agent, cases, config, db, llm, tools

pytestmark = pytest.mark.usefixtures("fresh_db")

ENTRY = {"primary_name": "Arkadi Petrovich Volkanov", "aliases": ["Arkady Volkanov", "Arkadi Volkanoff"],
         "dob": "22 Aug 1971", "nationality": "Russian Federation", "id_numbers": ["N4471932"],
         "list_name": "UN Security Council Consolidated List", "reference": "SYN-PF-2026-014"}


def _new_run(run_id: str, status: str = "RUNNING", started_at: str | None = None) -> str:
    db.execute("INSERT INTO runs (run_id, status, started_at) VALUES (?,?,?)", (run_id, status, started_at or db.now()))
    return run_id


def _screened_run(run_id: str = "RUN-20261021-100000-abcd") -> list[dict]:
    _new_run(run_id)
    entry_id = tools.update_watchlist(dict(ENTRY), "notice.txt", run_id)
    return tools.rescreen_customers(entry_id, run_id)["alerts"]


def _alert(alert_id: str) -> dict:
    return db.fetch_one("SELECT * FROM alerts WHERE alert_id = ?", (alert_id,))


def _set_status(alert_id: str, decision: str, status: str) -> None:
    db.update_alert(alert_id, decision=decision, status=status)


# ---------------------------------------------------------------- watchlist and IDs

def test_watchlist_stores_dob_in_iso_form():
    run_id = _new_run("RUN-20261021-100000-abcd")
    entry_id = tools.update_watchlist(dict(ENTRY), "notice.txt", run_id)
    assert tools.get_sanctions_entry(entry_id)["dob"] == "1971-08-22"


def test_unreadable_dob_is_stored_blank_and_audited():
    run_id = _new_run("RUN-20261021-100000-abcd")
    entry_id = tools.update_watchlist({**ENTRY, "dob": "??/??/19??"}, "notice.txt", run_id)
    assert tools.get_sanctions_entry(entry_id)["dob"] == ""
    events = [r["event"] for r in db.fetch_all("SELECT event FROM audit_log WHERE run_id = ?", (run_id,))]
    assert "dob_unreadable" in events


def test_runs_sharing_a_suffix_get_distinct_entries_and_alerts():
    first = _screened_run("RUN-20261021-100000-abcd")
    second = _screened_run("RUN-20261022-110000-abcd")  # same last four characters
    assert {a["alert_id"] for a in first}.isdisjoint(a["alert_id"] for a in second)
    assert first[0]["entry_id"] != second[0]["entry_id"]
    assert db.fetch_one("SELECT COUNT(*) AS n FROM watchlist WHERE run_id IS NOT NULL")["n"] == 2


def test_the_true_match_is_found_and_routed_to_sonnet():
    alerts = {a["customer_id"]: a for a in _screened_run()}
    assert alerts["C00288"]["route_model"] == config.SONNET


# ---------------------------------------------------------------- officer decisions

def test_officer_approves_a_freeze_and_the_account_is_frozen():
    a = next(x for x in _screened_run() if x["customer_id"] == "C00288")
    _set_status(a["alert_id"], "RECOMMEND_FREEZE", "PENDING_APPROVAL")
    cases.officer_decide(a["alert_id"], "approve_freeze", officer="S. Fernando", note="")
    assert _alert(a["alert_id"])["status"] == "FREEZE_APPROVED"
    assert _alert(a["alert_id"])["approver"] == "S. Fernando"
    assert tools.get_kyc("C00288")["account_status"] == "Frozen"


def test_rejecting_a_freeze_needs_a_note():
    a = _screened_run()[0]
    _set_status(a["alert_id"], "RECOMMEND_FREEZE", "PENDING_APPROVAL")
    with pytest.raises(ValueError, match="note"):
        cases.officer_decide(a["alert_id"], "reject_freeze", officer="S. Fernando", note="  ")
    assert _alert(a["alert_id"])["status"] == "PENDING_APPROVAL"


def test_a_decision_needs_a_named_officer():
    a = _screened_run()[0]
    _set_status(a["alert_id"], "RECOMMEND_FREEZE", "PENDING_APPROVAL")
    with pytest.raises(ValueError, match="officer"):
        cases.officer_decide(a["alert_id"], "approve_freeze", officer=" ", note="")


def test_a_decided_alert_cannot_be_decided_again():
    a = _screened_run()[0]
    _set_status(a["alert_id"], "RECOMMEND_FREEZE", "PENDING_APPROVAL")
    cases.officer_decide(a["alert_id"], "approve_freeze", officer="S. Fernando", note="")
    with pytest.raises(ValueError, match="no longer"):
        cases.officer_decide(a["alert_id"], "reject_freeze", officer="K. Silva", note="stale page")
    assert _alert(a["alert_id"])["status"] == "FREEZE_APPROVED"


def test_officer_can_close_an_escalation_as_a_false_positive():
    a = _screened_run()[0]
    _set_status(a["alert_id"], "ESCALATE", "ESCALATED")
    cases.officer_decide(a["alert_id"], "confirm_clear", officer="S. Fernando", note="Branch confirmed DOB 1988")
    row = _alert(a["alert_id"])
    assert row["status"] == "CLEARED_BY_OFFICER"
    assert row["approval_note"] == "Branch confirmed DOB 1988"


def test_officer_can_request_information_then_decide_later():
    a = _screened_run()[0]
    _set_status(a["alert_id"], "ESCALATE", "ESCALATED")
    cases.officer_decide(a["alert_id"], "request_info", officer="S. Fernando", note="Ask branch for passport copy")
    assert _alert(a["alert_id"])["status"] == "INFO_REQUESTED"
    cases.officer_decide(a["alert_id"], "freeze", officer="S. Fernando", note="Passport matches the entry")
    assert _alert(a["alert_id"])["status"] == "FREEZE_APPROVED"
    assert tools.get_kyc(a["customer_id"])["account_status"] == "Frozen"


def test_an_escalation_cannot_be_approved_as_if_it_were_a_freeze_recommendation():
    a = _screened_run()[0]
    _set_status(a["alert_id"], "ESCALATE", "ESCALATED")
    with pytest.raises(ValueError, match="no longer"):
        cases.officer_decide(a["alert_id"], "approve_freeze", officer="S. Fernando", note="")


def test_every_officer_decision_is_audited():
    a = _screened_run()[0]
    _set_status(a["alert_id"], "ESCALATE", "ESCALATED")
    cases.officer_decide(a["alert_id"], "confirm_clear", officer="S. Fernando", note="Different person")
    trail = db.fetch_all("SELECT actor, event, detail FROM audit_log WHERE alert_id = ?", (a["alert_id"],))
    assert any(r["actor"] == "S. Fernando" and r["event"] == "officer_confirm_clear" for r in trail)


# ---------------------------------------------------------------- run guards

def test_a_run_cannot_start_while_the_kill_switch_is_on():
    config.KILL_FILE.write_text("on", encoding="utf-8")
    assert "kill switch" in agent.start_blocker().lower()


def test_a_run_cannot_start_while_another_is_running():
    _new_run("RUN-20261021-100000-abcd", status="RUNNING")
    assert "RUN-20261021-100000-abcd" in agent.start_blocker()


def test_a_run_can_start_when_nothing_is_running():
    _new_run("RUN-20261021-100000-abcd", status="COMPLETED")
    assert agent.start_blocker() is None


def test_an_abandoned_run_is_failed_and_its_open_alerts_go_to_a_human():
    alerts = _screened_run("RUN-20261021-100000-abcd")
    old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="milliseconds")
    db.execute("UPDATE audit_log SET ts = ?", (old,))
    db.update_run("RUN-20261021-100000-abcd", started_at=old)
    db.update_alert(alerts[0]["alert_id"], status="IN_REVIEW")

    swept = agent.sweep_stale_runs(idle_minutes=10)

    assert swept == ["RUN-20261021-100000-abcd"]
    assert db.fetch_one("SELECT status FROM runs WHERE run_id = ?", ("RUN-20261021-100000-abcd",))["status"] == "FAILED"
    statuses = {_alert(a["alert_id"])["status"] for a in alerts}
    assert statuses == {"ESCALATED"}


def test_a_run_with_recent_activity_is_left_alone():
    _screened_run("RUN-20261021-100000-abcd")
    assert agent.sweep_stale_runs(idle_minutes=10) == []


# ---------------------------------------------------------------- truncated model output

class _TruncatingClient:
    """Every response is cut off by max_tokens."""

    def __init__(self):
        self.calls = 0
        self.messages = SimpleNamespace(create=self._create)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls += 1
        usage = SimpleNamespace(input_tokens=100, output_tokens=kw["max_tokens"],
                                cache_read_input_tokens=0, cache_creation_input_tokens=0)
        return SimpleNamespace(content=[], stop_reason="max_tokens", usage=usage, model=kw["model"])


def test_cut_off_output_escalates_instead_of_retrying_the_same_call():
    run_id = "RUN-20261021-100000-abcd"
    alert = next(a for a in _screened_run(run_id) if a["route_model"] == config.HAIKU)
    client = _TruncatingClient()
    agent.triage_alert(client, False, alert, run_id, llm.Budget("designation", 1.0))
    row = _alert(alert["alert_id"])
    assert client.calls == 1
    assert row["status"] == "ESCALATED"
    assert "cut off" in row["reason"]
