"""The inbox watcher on the mock backend: pick-up, half-written files, order, and the run-start guards."""
import os
import shutil
import time

import pytest

from clearmatch import agent, config, db, watch

pytestmark = pytest.mark.usefixtures("fresh_db", "empty_folders")

CLEAN = config.NOTICE_TEMPLATES_DIR / "fiu_2026_014_volkanov.txt"
GARBLED = config.NOTICE_TEMPLATES_DIR / "fiu_2026_015_unreadable.txt"


@pytest.fixture
def empty_folders():
    for folder in (config.INCOMING_DIR, config.INBOX_DIR):
        shutil.rmtree(folder, ignore_errors=True)
    config.INCOMING_DIR.mkdir(parents=True)
    yield
    config.WATCHER_HEARTBEAT.unlink(missing_ok=True)


def _drop(template, name: str | None = None, age_s: float = 60):
    """Put a notice in the incoming folder, last written age_s seconds ago."""
    path = config.INCOMING_DIR / (name or template.name)
    shutil.copy(template, path)
    t = time.time() - age_s
    os.utime(path, (t, t))
    return path


def _run(run_id: str) -> dict:
    return db.fetch_one("SELECT * FROM runs WHERE run_id = ?", (run_id,))


def test_a_dropped_notice_starts_a_run_and_moves_to_the_inbox():
    _drop(CLEAN)
    run_id = watch.poll_once("mock")
    run = _run(run_id)
    assert run["status"] == "COMPLETED"
    assert run["source"] == "inbox"
    assert run["notice_file"].endswith("_fiu_2026_014_volkanov.txt")
    assert not list(config.INCOMING_DIR.iterdir())
    assert (config.INBOX_DIR / run["notice_file"]).exists()
    picked = db.fetch_one("SELECT actor FROM audit_log WHERE run_id = ? AND event = 'notice_picked_up'", (run_id,))
    assert picked["actor"] == "inbox_watcher"


def test_nothing_waiting_starts_nothing():
    assert watch.poll_once("mock") is None
    assert db.fetch_all("SELECT * FROM runs") == []


def test_a_file_still_being_written_waits():
    path = _drop(CLEAN, age_s=0)
    assert watch.poll_once("mock") is None
    assert path.exists()


def test_only_text_files_are_notices():
    _drop(CLEAN, name="notice.pdf")
    assert watch.poll_once("mock") is None


def test_the_oldest_notice_goes_first():
    _drop(CLEAN, name="b_newer.txt", age_s=30)
    _drop(GARBLED, name="a_older.txt", age_s=90)
    first = watch.poll_once("mock")
    assert _run(first)["notice_file"].endswith("_a_older.txt")
    assert _run(first)["status"] == "ESCALATED_INTAKE"
    second = watch.poll_once("mock")
    assert _run(second)["notice_file"].endswith("_b_newer.txt")


def test_the_kill_switch_holds_notices_in_the_folder():
    path = _drop(CLEAN)
    config.KILL_FILE.write_text(db.now(), encoding="utf-8")
    assert watch.poll_once("mock") is None
    assert path.exists()
    assert db.fetch_all("SELECT * FROM runs") == []


def test_a_live_run_holds_notices_in_the_folder():
    assert agent.claim_run("RUN-LIVE", "mock", "dashboard")
    path = _drop(CLEAN)
    assert watch.poll_once("mock") is None
    assert path.exists()


def test_only_one_run_can_be_claimed_at_a_time():
    assert agent.claim_run("RUN-A", "mock", "dashboard")
    assert not agent.claim_run("RUN-B", "mock", "inbox")
    assert _run("RUN-B") is None


def test_the_same_notice_dropped_twice_is_not_screened_again():
    _drop(CLEAN, name="first.txt")
    first = watch.poll_once("mock")
    _drop(CLEAN, name="again.txt")
    second = watch.poll_once("mock")
    assert _run(second)["status"] == "DUPLICATE_NOTICE"
    assert first in _run(second)["note"]


def test_the_dashboard_shows_whether_the_watcher_is_running():
    assert watch.status_line().startswith("Inbox watcher off")
    watch.poll_once("mock")
    assert watch.status_line().startswith("Inbox watcher on")
