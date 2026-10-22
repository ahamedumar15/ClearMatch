"""Graph intelligence on the mock backend: schema, store, fixture, analysis, live events, findings and safety rules."""
import json
import threading
from datetime import date

import pytest

from clearmatch import agent, cases, config, db, llm
from clearmatch.graph import analysis, demo, payload, service, store, traversal
from clearmatch.graph.schema import Edge, Evidence, Node, check_id

pytestmark = pytest.mark.usefixtures("fresh_db")

CLEAN = str(config.NOTICE_TEMPLATES_DIR / "fiu_2026_014_volkanov.txt")
GARBLED = str(config.NOTICE_TEMPLATES_DIR / "fiu_2026_015_unreadable.txt")
DSP = "DSP-SYN-PF-2026-014"


def _findings(run_id: str) -> dict:
    return {f["customer_id"]: f for f in service.findings(run_id)}


def _event_types(run_id: str) -> list[str]:
    return [e["event_type"] for e in store.events_since(run_id)]


# ---------------------------------------------------------------- schema and store

def test_ids_are_validated():
    assert check_id("ORG-0001", "ORG") == "ORG-0001"
    for bad in ("ORG 0001", "org-1", "ORG-", "ORG-1;DROP", "X-1"):
        with pytest.raises(ValueError):
            check_id(bad)
    with pytest.raises(ValueError):
        check_id("CUS-C00001", "ORG")


def test_records_are_validated():
    with pytest.raises(ValueError):
        Node("ORG-9", "COMPANY", "x").validate()
    with pytest.raises(ValueError):
        Edge("EDG-X", "PER-0001", "ORG-0001", "OWNS", None).validate()  # evidenced with no evidence
    with pytest.raises(ValueError):
        Edge("EDG-X", "PER-0001", "ORG-0001", "DIRECTOR_OF", "EVD-REG-0412", attrs={"pct": 10}).validate()
    with pytest.raises(ValueError):
        Edge("EDG-X", "PER-0001", "PER-0001", "RELATED_TO", "EVD-REG-0412").validate()
    with pytest.raises(ValueError):
        Evidence("EVD-X", "rumour", "ref", "title").validate()


def test_an_edge_must_cite_existing_nodes_and_evidence():
    with pytest.raises(ValueError):
        store.upsert_edge(Edge("EDG-T1", "PER-0001", "ORG-9999", "OWNS", "EVD-REG-0412"))
    with pytest.raises(ValueError):
        store.upsert_edge(Edge("EDG-T2", "PER-0001", "ORG-0001", "OWNS", "EVD-NOPE"))


def test_graph_tables_are_added_to_an_existing_database_without_losing_data():
    db.execute("INSERT INTO runs (run_id, status) VALUES ('RUN-OLD', 'COMPLETED')")
    with db.transaction() as conn:
        for table in ("graph_events", "graph_findings", "graph_changes", "graph_edges", "graph_nodes", "graph_evidence"):
            conn.execute(f"DROP TABLE {table}")
    db.init_db()  # an installation from before the graph: tables are created and the fixture loaded
    assert db.fetch_one("SELECT status FROM runs WHERE run_id = 'RUN-OLD'")["status"] == "COMPLETED"
    assert store.get_node("ORG-0001")["label"] == "Northgate Maritime Holdings Ltd"


def test_the_fixture_is_loaded_and_loading_it_again_changes_nothing():
    nodes = db.fetch_one("SELECT COUNT(*) AS n FROM graph_nodes")["n"]
    changes = db.fetch_one("SELECT COUNT(*) AS n FROM graph_changes")["n"]
    assert nodes == len(demo.NODES) + len(demo.CUSTOMERS)
    demo.load_fixture()
    assert db.fetch_one("SELECT COUNT(*) AS n FROM graph_nodes")["n"] == nodes
    assert db.fetch_one("SELECT COUNT(*) AS n FROM graph_changes")["n"] == changes


def test_every_fixture_relationship_cites_evidence_and_every_record_is_synthetic():
    assert analysis.missing_evidence(store.all_edges()) == []
    assert all(n["synthetic"] for n in store.all_nodes())
    assert all(e["synthetic"] for e in db.fetch_all("SELECT synthetic FROM graph_evidence"))


def test_an_upsert_records_changes_and_keeps_review_status():
    store.set_review("EDG-F001", "confirmed", actor="S. Fernando")
    edge = store.get_edge("EDG-F001")
    changed = store.upsert_edge(Edge("EDG-F001", "PER-0001", "ORG-0001", "OWNS", "EVD-REG-0412",
                                     observed_at=edge["observed_at"], valid_from="2021-02-01", attrs={"pct": 71.0}))
    assert changed
    after = store.get_edge("EDG-F001")
    assert after["attrs"]["pct"] == 71.0 and after["review_status"] == "confirmed"
    assert [c["change"] for c in store.changes("edge", "EDG-F001")][:2] == ["updated", "review_status"]


def test_a_stale_review_update_is_refused():
    version = store.get_edge("EDG-F001")["version"]
    assert store.set_review("EDG-F001", "under_review", actor="A", expected_version=version)
    assert not store.set_review("EDG-F001", "confirmed", actor="B", expected_version=version)
    assert store.get_edge("EDG-F001")["review_status"] == "under_review"


def test_events_are_ordered_once_and_readable_from_a_cursor():
    first = store.emit("RUN-X", "k1", "notice_received", "one")
    second = store.emit("RUN-X", "k2", "notice_parsed", "two")
    assert store.emit("RUN-X", "k1", "notice_received", "again") is None
    assert second > first
    assert [e["summary"] for e in store.events_since("RUN-X")] == ["one", "two"]
    assert [e["summary"] for e in store.events_since("RUN-X", after_seq=first)] == ["two"]
    assert store.last_seq("RUN-X") == second


def test_the_graph_survives_a_restart():
    run_id = agent.run_designation(CLEAN, backend="mock")
    before = (store.last_seq(run_id), len(service.findings(run_id)))
    db.init_db()  # what the dashboard does on every load and after a restart
    assert (store.last_seq(run_id), len(service.findings(run_id))) == before


def test_a_demo_reset_restores_the_fixture_and_clears_runs():
    agent.run_designation(CLEAN, backend="mock")
    db.init_db(reset=True)
    assert db.fetch_one("SELECT COUNT(*) AS n FROM graph_findings")["n"] == 0
    assert db.fetch_one("SELECT COUNT(*) AS n FROM graph_events")["n"] == 0
    assert store.get_edge("EDG-F003")["attrs"]["pct"] == 80.0


# ---------------------------------------------------------------- analysis

def test_ownership_chain_multiplies_documented_percentages():
    run_id = agent.run_designation(CLEAN, backend="mock")
    f = _findings(run_id)["C00407"]
    assert f["finding_type"] == "INDIRECT_OWNERSHIP"
    assert f["path_length"] == 4
    assert f["indirect_interest"] == pytest.approx(56.0)
    assert "70% × 80% = 56%" in f["interest_note"]
    assert "not a legal ownership or control determination" in f["interest_note"]


def test_a_missing_percentage_is_never_guessed():
    path_nodes = ["DSP-X", "PER-0001", "ORG-0001", "ORG-0002"]
    edges = [{"rel_type": "MATCHED_TO", "src": "PER-0001", "dst": "DSP-X", "attrs": {}},
             {"rel_type": "OWNS", "src": "PER-0001", "dst": "ORG-0001", "attrs": {"pct": 70.0}},
             {"rel_type": "OWNS", "src": "ORG-0001", "dst": "ORG-0002", "attrs": {}}]
    chain = analysis.ownership_chain(path_nodes, edges, {}, {})
    assert chain["interest"] is None and "No percentage documented" in chain["note"]


def test_conflicting_ownership_records_block_the_calculation():
    edges = store.all_edges()
    conflicts = analysis.ownership_conflicts(edges)
    assert conflicts[("PER-0003", "ORG-0003")] == [35.0, 50.0]
    chain = analysis.ownership_chain(["DSP-X", "PER-0003", "ORG-0003"],
                                     [{"rel_type": "MATCHED_TO", "src": "PER-0003", "dst": "DSP-X", "attrs": {}},
                                      store.get_edge("EDG-F009")], conflicts, {})
    assert chain["interest"] is None and "Sources disagree" in chain["note"]


def test_common_director_with_stale_and_conflicting_records():
    run_id = agent.run_designation(CLEAN, backend="mock")
    f = _findings(run_id)["C00444"]
    assert f["finding_type"] == "COMMON_DIRECTOR"
    codes = {s["code"] for s in f["signals"]}
    assert {"COMMON_DIRECTOR", "STALE_DATA", "CONFLICTING_RECORDS"} <= codes
    assert f["indirect_interest"] is None


def test_a_payment_link_is_found_six_steps_away():
    run_id = agent.run_designation(CLEAN, backend="mock")
    f = _findings(run_id)["C00481"]
    assert f["finding_type"] == "TRANSACTION_LINK"
    assert f["path_length"] == 6
    assert any(n.startswith("TXN-") for n in f["path_nodes"])


def test_a_name_only_registry_match_gives_an_incomplete_finding():
    run_id = agent.run_designation(CLEAN, backend="mock")
    f = _findings(run_id)["C00148"]
    assert f["evidence_completeness"] == "incomplete"
    assert "INCOMPLETE_EVIDENCE" in {s["code"] for s in f["signals"]}
    match = store.get_edge(f["path_edges"][0])
    assert match["rel_type"] == "MATCHED_TO" and match["basis"] == "unverified"


def test_unrelated_and_address_only_customers_get_no_finding():
    run_id = agent.run_designation(CLEAN, backend="mock")
    found = _findings(run_id)
    assert set(found) == {"C00407", "C00444", "C00481", "C00148"}
    assert "C00185" not in found  # unconnected company
    assert "C00259" not in found  # shares only an address
    assert "C00288" not in found  # name-screening hit: handled by its alert, not the graph


def test_traversal_is_bounded():
    g = traversal.build()
    assert "CUS-C00481" not in traversal.reachable(g, "PER-0001", max_depth=3)
    assert traversal.edge_paths(g, "PER-0001", "CUS-C00481", max_depth=4) == []
    nodes, edges = traversal.neighbourhood("ORG-0001", depth=3, limit=5)
    assert len(edges) <= 5


def test_shortest_paths_prefer_evidenced_links():
    paths = traversal.shortest_paths("PER-0001", "CUS-C00444")
    assert paths[0]["edges"][0]["basis"] == "evidenced"
    assert len(paths[0]["edges"]) == 2  # director of the same company, not via the unverified associate


def test_duplicate_candidates_are_reported_not_merged():
    pairs = {(a, b) for a, b, _ in analysis.duplicate_candidates(store.all_nodes())}
    assert ("ORG-0001", "ORG-0005") in pairs
    assert store.get_node("ORG-0005") is not None


def test_staleness_uses_record_age():
    old = {"observed_at": "2022-06-30", "valid_to": None, "rel_type": "DIRECTOR_OF"}
    assert analysis.is_stale(old, today=date(2026, 10, 22))
    assert not analysis.is_stale({**old, "observed_at": "2026-01-01"}, today=date(2026, 10, 22))


# ---------------------------------------------------------------- live events and the pipeline

def test_a_run_writes_events_in_pipeline_order():
    run_id = agent.run_designation(CLEAN, backend="mock")
    types = _event_types(run_id)
    order = ["notice_received", "notice_parsed", "notice_validated", "designation_recorded",
             "designated_person_added", "screening_started", "screening_progress", "customer_matched",
             "analysis_started", "indirect_connection", "finding_created", "finding_escalated", "analysis_done",
             "alert_decided", "run_finished"]
    positions = [types.index(t) for t in order]
    assert positions == sorted(positions)
    assert "evidence_attached" in types and "relationship_discovered" in types


def test_graph_events_are_written_while_the_run_is_still_going():
    seen_during_triage = []
    real = agent.triage_alert

    def spy(*args, **kwargs):
        seen_during_triage.append(store.last_seq(args[3]))
        return real(*args, **kwargs)

    agent.triage_alert = spy
    try:
        run_id = agent.run_designation(CLEAN, backend="mock")
    finally:
        agent.triage_alert = real
    assert seen_during_triage and min(seen_during_triage) > 0
    assert store.last_seq(run_id) > max(seen_during_triage)


def test_an_unreadable_notice_stops_the_graph_at_intake():
    run_id = agent.run_designation(GARBLED, backend="mock")
    types = _event_types(run_id)
    assert "notice_unreadable" in types and "designation_recorded" not in types
    assert service.findings(run_id) == []


def test_a_duplicate_notice_adds_nothing_to_the_graph():
    agent.run_designation(CLEAN, backend="mock")
    second = agent.run_designation(CLEAN, backend="mock")
    assert service.findings(second) == []
    assert "designation_recorded" not in _event_types(second)


def test_the_kill_switch_stops_graph_analysis():
    config.KILL_FILE.write_text("on", encoding="utf-8")
    run_id = agent.run_designation(CLEAN, backend="mock")
    assert service.findings(run_id) == []
    assert "finding_created" not in _event_types(run_id)


def test_an_interrupted_run_leaves_its_findings_open():
    run_id = agent.run_designation(CLEAN, backend="mock")
    db.update_run(run_id, status="RUNNING")
    db.execute("UPDATE audit_log SET ts = '2000-01-01T00:00:00+00:00' WHERE run_id = ?", (run_id,))
    assert run_id in agent.sweep_stale_runs()
    assert {f["status"] for f in service.findings(run_id)} == {"OPEN"}
    assert _event_types(run_id)[-1] == "run_finished"


def test_a_graph_failure_is_audited_and_does_not_stop_screening(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("graph store unavailable")

    monkeypatch.setattr(service.analysis, "find_connections", boom)
    run_id = agent.run_designation(CLEAN, backend="mock")
    assert db.fetch_one("SELECT status FROM runs WHERE run_id = ?", (run_id,))["status"] == "COMPLETED"
    errors = db.fetch_all("SELECT detail FROM audit_log WHERE run_id = ? AND event = 'graph_error'", (run_id,))
    assert errors and "graph store unavailable" in errors[0]["detail"]
    assert "graph_error" in _event_types(run_id)


def test_alert_decisions_show_on_the_screening_edges():
    run_id = agent.run_designation(CLEAN, backend="mock")
    alert = db.fetch_one("SELECT alert_id FROM alerts WHERE run_id = ? AND customer_id = 'C00288'", (run_id,))
    edge_id = f"EDG-SCR-{alert['alert_id']}"
    assert store.get_edge(edge_id)["review_status"] == "freeze_recommended"
    cases.officer_decide(alert["alert_id"], "approve_freeze", officer="S. Fernando", note="")
    assert store.get_edge(edge_id)["review_status"] == "confirmed"
    assert _event_types(run_id)[-1] == "officer_decision"


# ---------------------------------------------------------------- findings: officer workflow and safety

def test_a_finding_decision_needs_a_named_officer_and_a_reason():
    run_id = agent.run_designation(CLEAN, backend="mock")
    f = _findings(run_id)["C00407"]
    with pytest.raises(ValueError, match="named officer"):
        service.decide_finding(f["finding_id"], "confirm", officer=" ", note="x", expected_version=f["version"])
    with pytest.raises(ValueError, match="note"):
        service.decide_finding(f["finding_id"], "confirm", officer="S. Fernando", note="", expected_version=f["version"])


def test_confirming_a_finding_marks_its_path_and_is_audited():
    run_id = agent.run_designation(CLEAN, backend="mock")
    f = _findings(run_id)["C00407"]
    service.decide_finding(f["finding_id"], "confirm", officer="S. Fernando", note="Registry extract matches",
                           expected_version=f["version"])
    after = service.get_finding(f["finding_id"])
    assert after["status"] == "CONFIRMED" and after["officer"] == "S. Fernando"
    assert {store.get_edge(e)["review_status"] for e in f["path_edges"]} == {"confirmed"}
    audit = db.fetch_one("SELECT actor, detail FROM audit_log WHERE event = 'graph_finding_confirm'")
    assert audit["actor"] == "S. Fernando" and json.loads(audit["detail"])["finding_id"] == f["finding_id"]


def test_a_stale_page_cannot_overwrite_a_decision():
    run_id = agent.run_designation(CLEAN, backend="mock")
    f = _findings(run_id)["C00148"]
    service.decide_finding(f["finding_id"], "request_info", officer="A. Officer", note="Ask for registry extract",
                           expected_version=f["version"])
    with pytest.raises(ValueError, match="changed since"):
        service.decide_finding(f["finding_id"], "dismiss", officer="B. Officer", note="Not relevant",
                               expected_version=f["version"])
    assert service.get_finding(f["finding_id"])["status"] == "INFO_REQUESTED"


def test_competing_decisions_only_one_wins():
    run_id = agent.run_designation(CLEAN, backend="mock")
    f = _findings(run_id)["C00444"]
    results = []

    def decide(action, officer):
        try:
            service.decide_finding(f["finding_id"], action, officer=officer, note="n", expected_version=f["version"])
            results.append(officer)
        except ValueError:
            pass

    threads = [threading.Thread(target=decide, args=(a, o)) for a, o in (("dismiss", "A"), ("escalate", "B"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 1


def test_dismissing_a_finding_never_touches_alerts_or_accounts():
    run_id = agent.run_designation(CLEAN, backend="mock")
    for f in service.findings(run_id):
        service.decide_finding(f["finding_id"], "dismiss", officer="S. Fernando", note="Irrelevant",
                               expected_version=f["version"])
    pending = db.fetch_one("SELECT status FROM alerts WHERE run_id = ? AND customer_id = 'C00288'", (run_id,))
    assert pending["status"] == "PENDING_APPROVAL"  # the screening safeguard is untouched
    assert db.fetch_one("SELECT COUNT(*) AS n FROM customers WHERE account_status = 'Frozen'")["n"] == 0


def test_findings_never_freeze_anyone():
    run_id = agent.run_designation(CLEAN, backend="mock")
    for f in service.findings(run_id):
        service.decide_finding(f["finding_id"], "escalate", officer="S. Fernando", note="Investigate",
                               expected_version=f["version"])
    assert db.fetch_one("SELECT COUNT(*) AS n FROM customers WHERE account_status = 'Frozen'")["n"] == 0
    assert not hasattr(service, "freeze")


# ---------------------------------------------------------------- browser payloads

def test_the_payload_grows_with_the_run_and_carries_no_kyc():
    run_id = agent.run_designation(CLEAN, backend="mock")
    view = payload.build(run_id)
    ids = {n["id"] for n in view["nodes"]}
    assert {DSP, "CUS-C00407", "ORG-0002", "TXN-0001"} <= ids
    assert "CUS-C00185" not in ids  # never revealed by this run
    assert all(e["source"] in ids and e["target"] in ids for e in view["edges"])
    text = payload.as_json(view)
    for secret in ("1971-08-22", "N4471932", "R7720415", "Colombo 07", "passport"):
        assert secret not in text
    assert set(view["nodes"][0]) == {"id", "label", "type", "seq", "status", "synthetic"}


def test_the_payload_is_bounded_and_ordered_by_arrival():
    run_id = agent.run_designation(CLEAN, backend="mock")
    view = payload.build(run_id, limit=5)
    assert len(view["nodes"]) == 5 and view["truncated"]
    seqs = [n["seq"] for n in view["nodes"]]
    assert seqs == sorted(seqs)


def test_an_expanded_node_and_evidence_join_the_payload():
    run_id = agent.run_designation(CLEAN, backend="mock")
    view = payload.build(run_id, expanded=["ORG-0006"], show_evidence=True)
    ids = {n["id"] for n in view["nodes"]}
    assert {"ORG-0006", "CUS-C00185"} <= ids
    assert any(n["type"] == "EVIDENCE" for n in view["nodes"])


def test_finding_status_reaches_the_canvas():
    run_id = agent.run_designation(CLEAN, backend="mock")
    f = _findings(run_id)["C00407"]
    service.decide_finding(f["finding_id"], "dismiss", officer="S. Fernando", note="n", expected_version=f["version"])
    node = next(n for n in payload.build(run_id)["nodes"] if n["id"] == "CUS-C00407")
    assert node["status"] == "finding:DISMISSED"


def test_kill_switch_file_is_cleaned_between_tests():
    assert not llm.kill_requested()
