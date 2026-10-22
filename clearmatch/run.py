"""Command line: run one designation end to end and print the result.

python -m clearmatch.run --notice data/notices/fiu_2026_014_volkanov.txt [--mock | --live] [--reset]
"""
import argparse
from datetime import datetime

from . import config, db, observe
from .agent import run_designation


def _secs(a: str | None, b: str | None) -> str:
    if not a or not b:
        return "-"
    return f"{(datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds():.1f}s"


def print_summary(run_id: str) -> None:
    run = db.fetch_one("SELECT * FROM runs WHERE run_id = ?", (run_id,))
    alerts = db.fetch_all("SELECT * FROM alerts WHERE run_id = ? ORDER BY alert_id", (run_id,))
    cost = db.fetch_one("SELECT COALESCE(SUM(cost_usd),0) AS usd, COALESCE(SUM(input_tokens),0) AS tin, "
                        "COALESCE(SUM(output_tokens),0) AS tout FROM cost_log WHERE run_id = ?", (run_id,))
    print(f"\nRun {run_id}  mode={run['mode']}  status={run['status']}  {run['note'] or ''}")
    print(f"  notice received        {run['notice_received']}")
    print(f"  list updated           {run['list_updated']}  (+{_secs(run['notice_received'], run['list_updated'])})")
    print(f"  re-screen done         {run['rescreen_done']}  (+{_secs(run['notice_received'], run['rescreen_done'])})")
    print(f"  recommendation queued  {run['recommendation_submitted']}  "
          f"(+{_secs(run['notice_received'], run['recommendation_submitted'])})")
    print(f"  customers re-screened  {run['customers_screened']}")
    print(f"\n{'alert':18} {'customer':8} {'name':24} {'score':>5} {'model':18} {'decision':17} {'status':17} {'cost $':>8}")
    for a in alerts:
        print(f"{a['alert_id']:18} {a['customer_id']:8} {a['customer_name'][:24]:24} {a['match_score']:5.1f} "
              f"{a['route_model']:18} {a['decision'] or '-':17} {a['status']:17} {a['cost_usd'] or 0:8.5f}")
    print(f"\nTotal cost ${cost['usd']:.5f}  tokens in {cost['tin']}  out {cost['tout']}  "
          f"(caps: ${config.ALERT_COST_CAP_USD}/alert, {config.ALERT_TURN_CAP} turns, "
          f"${config.DESIGNATION_COST_CAP_USD}/designation)")


def main() -> None:
    p = argparse.ArgumentParser(description="Run ClearMatch on one FIU designation notice")
    p.add_argument("--notice", help="Notice file; default is the newest file in the runtime inbox")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--backend", choices=config.BACKENDS,
                      help="mock, api (ANTHROPIC_API_KEY) or agent_sdk (CLAUDE_CODE_OAUTH_TOKEN); default from credentials")
    mode.add_argument("--mock", action="store_true", help="Same as --backend mock")
    mode.add_argument("--live", action="store_true", help="api if an API key is set, else agent_sdk")
    p.add_argument("--reset", action="store_true", help="Delete the database first")
    p.add_argument("--run-id", help="Use this run ID (the dashboard sets it)")
    args = p.parse_args()

    db.init_db(reset=args.reset)
    backend = args.backend or ("mock" if args.mock else config.live_backend() if args.live else None)
    run_id = run_designation(args.notice, backend=backend, run_id=args.run_id)
    print_summary(run_id)
    if observe.enabled():
        observe.flush()
        print(f"LangSmith: traces sent to project '{observe.project()}'")


if __name__ == "__main__":
    main()
