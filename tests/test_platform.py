"""Platform defaults a bank pilot depends on: query indexes and what leaves the bank in traces."""
import pytest

from clearmatch import db, observe


@pytest.mark.usefixtures("fresh_db")
def test_lookup_columns_are_indexed():
    indexed = {(r["tbl_name"], r["sql"]) for r in db.fetch_all(
        "SELECT tbl_name, sql FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL")}
    wanted = {("alerts", "run_id"), ("alerts", "status"), ("cost_log", "run_id"), ("cost_log", "alert_id"),
              ("audit_log", "run_id"), ("audit_log", "alert_id")}
    found = {(table, col) for table, col in wanted for t, sql in indexed if t == table and f"({col})" in sql}
    assert found == wanted


def test_trace_content_is_redacted_unless_switched_on(monkeypatch):
    monkeypatch.delenv("CLEARMATCH_TRACE_CONTENT", raising=False)
    assert observe._content({"kyc": "Arkadi Volkanoff, N4471932"}) == {"redacted": True}


def test_trace_content_is_sent_when_switched_on(monkeypatch):
    monkeypatch.setenv("CLEARMATCH_TRACE_CONTENT", "1")
    assert observe._content({"kyc": "x"}) == {"kyc": "x"}
