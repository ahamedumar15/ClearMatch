"""Inbox watcher: start a designation run for each FIU notice dropped in the incoming folder.

python -m clearmatch.watch [--backend mock|api|agent_sdk] [--once] [--interval 5]

Notices are taken oldest first, one run at a time. A notice waits in the folder while another run is live
or the kill switch is on, and while it may still be being written. Once its run is claimed it moves to the
inbox, so it is never picked up twice; a designation already on the watchlist ends as Already processed.
"""
import argparse
import shutil
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path

from . import agent, config, db

ACTOR = "inbox_watcher"


def pending_notices() -> list[Path]:
    """Notices in the incoming folder that have finished arriving, oldest first."""
    if not config.INCOMING_DIR.exists():
        return []
    settled = time.time() - config.WATCH_SETTLE_S
    files = [p for p in config.INCOMING_DIR.glob("*.txt") if p.is_file() and p.stat().st_mtime <= settled]
    return sorted(files, key=lambda p: (p.stat().st_mtime, p.name))


def poll_once(backend: str) -> str | None:
    """Start a run for the oldest waiting notice and wait for it to finish. Its run ID, or None if none started."""
    config.WATCHER_HEARTBEAT.parent.mkdir(parents=True, exist_ok=True)
    config.WATCHER_HEARTBEAT.write_text(db.now(), encoding="utf-8")
    agent.sweep_stale_runs()  # a dead run must not hold up the watcher when no dashboard is open
    notices = pending_notices()
    if not notices:
        return None
    notice = notices[0]
    run_id = f"RUN-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
    if not agent.claim_run(run_id, backend, "inbox"):
        return None
    config.INBOX_DIR.mkdir(parents=True, exist_ok=True)
    arrived = config.INBOX_DIR / f"{datetime.now():%Y%m%d-%H%M%S}_{notice.name}"
    try:
        shutil.move(notice, arrived)
    except OSError:
        # Still locked by whoever is writing it: give the run back and try again on the next poll.
        db.execute("DELETE FROM runs WHERE run_id = ? AND status = 'STARTING'", (run_id,))
        return None
    db.audit(run_id, ACTOR, "notice_picked_up", {"file": notice.name})
    try:
        agent.run_designation(str(arrived), backend=backend, run_id=run_id)
    except Exception:
        traceback.print_exc()  # run_designation has already marked the run FAILED
    return run_id


def is_on() -> bool:
    """Whether a watcher has checked the incoming folder recently (a run in progress pauses its checks)."""
    beat = config.WATCHER_HEARTBEAT
    return beat.exists() and time.time() - beat.stat().st_mtime < 3 * config.WATCH_INTERVAL_S + 60


def status_line() -> str:
    """One line for the dashboard: whether a watcher is checking the incoming folder."""
    if is_on():
        return f"Inbox watcher on: notices dropped in `{config.INCOMING_DIR}` start a run by themselves."
    return "Inbox watcher off. Start it with `python -m clearmatch.watch`."


def main() -> None:
    p = argparse.ArgumentParser(description="Start a ClearMatch run for each notice dropped in the incoming folder")
    p.add_argument("--backend", choices=config.BACKENDS, help="Default from credentials, as for clearmatch.run")
    p.add_argument("--once", action="store_true", help="Process waiting notices, then exit")
    p.add_argument("--interval", type=float, default=config.WATCH_INTERVAL_S, help="Seconds between checks")
    args = p.parse_args()

    db.init_db()
    backend = config.resolve_backend(args.backend)
    config.INCOMING_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Watching {config.INCOMING_DIR} ({config.BACKEND_LABELS[backend]}). Ctrl+C to stop.")
    last_blocker = None
    try:
        while True:
            run_id = poll_once(backend)
            if run_id:
                run = db.fetch_one("SELECT status, notice_file FROM runs WHERE run_id = ?", (run_id,))
                print(f"{run_id}  {run['notice_file']}  {run['status']}")
                continue  # another notice may be waiting
            blocker = agent.start_blocker() if pending_notices() else None
            if blocker != last_blocker and blocker:
                print(f"Waiting: {blocker}")
            last_blocker = blocker
            if args.once and not (pending_notices() and blocker is None):
                break
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass
    finally:
        config.WATCHER_HEARTBEAT.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
