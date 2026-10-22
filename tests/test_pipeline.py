"""End to end on the mock backend: duplicate notices, the intake check, and manual intake."""
import pytest

from clearmatch import agent, config, db, llm

pytestmark = pytest.mark.usefixtures("fresh_db")

CLEAN = str(config.NOTICE_TEMPLATES_DIR / "fiu_2026_014_volkanov.txt")
GARBLED = str(config.NOTICE_TEMPLATES_DIR / "fiu_2026_015_unreadable.txt")
MANUAL_ENTRY = {"primary_name": "Arkadi Petrovich Volkanov", "aliases": ["Arkadi Volkanoff"], "dob": "22/08/1971",
                "nationality": "Russian Federation", "id_numbers": ["N4471932"],
                "list_name": "UN Security Council Consolidated List", "reference": "SYN-PF-2026-099"}


def _run(run_id: str) -> dict:
    return db.fetch_one("SELECT * FROM runs WHERE run_id = ?", (run_id,))


def _alerts(run_id: str) -> dict:
    return {a["customer_id"]: a for a in db.fetch_all("SELECT * FROM alerts WHERE run_id = ?", (run_id,))}


# ---------------------------------------------------------------- duplicate notices

def test_a_notice_already_processed_is_not_screened_again():
    first = agent.run_designation(CLEAN, backend="mock")
    second = agent.run_designation(CLEAN, backend="mock")
    assert _run(second)["status"] == "DUPLICATE_NOTICE"
    assert first in _run(second)["note"]
    assert _alerts(second) == {}
    assert db.fetch_one("SELECT COUNT(*) AS n FROM watchlist WHERE reference = 'SYN-PF-2026-014'")["n"] == 1


def test_evaluation_can_reprocess_a_notice_on_purpose():
    agent.run_designation(CLEAN, backend="mock")
    again = agent.run_designation(CLEAN, backend="mock", allow_duplicate=True)
    assert _run(again)["status"] == "COMPLETED"
    assert _alerts(again)["C00288"]["status"] == "PENDING_APPROVAL"


# ---------------------------------------------------------------- manual intake

def test_an_unreadable_notice_waits_for_manual_intake():
    run_id = agent.run_designation(GARBLED, backend="mock")
    assert _run(run_id)["status"] == "ESCALATED_INTAKE"
    draft = agent.intake_draft(run_id)
    assert draft["parse_confidence"] == "low"


def test_officer_entry_continues_the_run_to_screening_and_triage():
    run_id = agent.run_designation(GARBLED, backend="mock")
    agent.resume_with_manual_entry(run_id, dict(MANUAL_ENTRY), officer="S. Fernando", backend="mock")
    run = _run(run_id)
    assert run["status"] == "COMPLETED"
    assert run["customers_screened"] == 500
    alerts = _alerts(run_id)
    assert alerts["C00288"]["status"] == "PENDING_APPROVAL"
    entry = db.fetch_one("SELECT * FROM watchlist WHERE entry_id = ?", (run["entry_id"],))
    assert entry["dob"] == "1971-08-22"
    trail = db.fetch_all("SELECT actor, event FROM audit_log WHERE run_id = ?", (run_id,))
    assert {"actor": "S. Fernando", "event": "manual_intake"} in trail


@pytest.mark.parametrize("missing", [{"primary_name": " "}, {"dob": "", "id_numbers": []}])
def test_manual_entry_needs_a_name_and_a_dob_or_id(missing):
    run_id = agent.run_designation(GARBLED, backend="mock")
    with pytest.raises(ValueError):
        agent.resume_with_manual_entry(run_id, {**MANUAL_ENTRY, **missing}, officer="S. Fernando", backend="mock")
    assert _run(run_id)["status"] == "ESCALATED_INTAKE"


def test_manual_entry_needs_a_named_officer():
    run_id = agent.run_designation(GARBLED, backend="mock")
    with pytest.raises(ValueError, match="officer"):
        agent.resume_with_manual_entry(run_id, dict(MANUAL_ENTRY), officer="", backend="mock")


def test_manual_entry_only_applies_to_a_run_escalated_at_intake():
    run_id = agent.run_designation(CLEAN, backend="mock")
    with pytest.raises(ValueError, match="not waiting"):
        agent.resume_with_manual_entry(run_id, dict(MANUAL_ENTRY), officer="S. Fernando", backend="mock")


def test_manual_entry_for_an_already_processed_designation_is_a_duplicate():
    first = agent.run_designation(CLEAN, backend="mock")
    run_id = agent.run_designation(GARBLED, backend="mock")
    agent.resume_with_manual_entry(run_id, {**MANUAL_ENTRY, "reference": "SYN-PF-2026-014"}, officer="S. Fernando",
                                   backend="mock")
    assert _run(run_id)["status"] == "DUPLICATE_NOTICE"
    assert first in _run(run_id)["note"]


# ---------------------------------------------------------------- intake check

@pytest.fixture
def misread_dob(monkeypatch):
    """The model reads the clean notice but gets the date of birth one day wrong."""
    real = llm.MockClient._intake
    monkeypatch.setattr(llm.MockClient, "_intake", staticmethod(lambda text: {**real(text), "dob": "1971-08-23"}))


def _events(run_id: str) -> list[str]:
    return [r["event"] for r in db.fetch_all("SELECT event FROM audit_log WHERE run_id = ? ORDER BY id", (run_id,))]


def test_a_faithful_extraction_is_verified_and_screened():
    run_id = agent.run_designation(CLEAN, backend="mock")
    assert "intake_verified" in _events(run_id)
    assert _run(run_id)["status"] == "COMPLETED"


@pytest.mark.usefixtures("misread_dob")
def test_an_extraction_not_found_in_the_notice_waits_for_an_officer():
    run_id = agent.run_designation(CLEAN, backend="mock")
    assert _run(run_id)["status"] == "AWAITING_CONFIRMATION"
    assert agent.unverified_fields(run_id) == ["dob"]
    assert db.fetch_one("SELECT COUNT(*) AS n FROM watchlist WHERE reference = 'SYN-PF-2026-014'")["n"] == 0
    assert _alerts(run_id) == {}


@pytest.mark.usefixtures("misread_dob")
def test_the_officer_corrects_the_extraction_and_the_run_continues():
    run_id = agent.run_designation(CLEAN, backend="mock")
    corrected = {**agent.intake_draft(run_id), "dob": "22 Aug 1971"}
    agent.resume_with_manual_entry(run_id, corrected, officer="S. Fernando", backend="mock")
    assert _run(run_id)["status"] == "COMPLETED"
    assert _alerts(run_id)["C00288"]["status"] == "PENDING_APPROVAL"
    trail = db.fetch_all("SELECT actor, event FROM audit_log WHERE run_id = ?", (run_id,))
    assert {"actor": "S. Fernando", "event": "manual_intake"} in trail
