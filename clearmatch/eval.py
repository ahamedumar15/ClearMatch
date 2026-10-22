"""Evaluate ClearMatch against the labelled answer key, several runs in a row.

python -m clearmatch.eval --runs 2 [--mock | --live]

Pass condition: zero missed true matches on every run, and identical decisions across runs.
"""
import argparse
import json
import sys
from datetime import datetime

from . import config, db, observe
from .agent import run_designation


def score_run(run_id: str, key: dict) -> dict:
    run = db.fetch_one("SELECT * FROM runs WHERE run_id = ?", (run_id,))
    alerts = {a["customer_id"]: a for a in db.fetch_all("SELECT * FROM alerts WHERE run_id = ?", (run_id,))}
    rows, correct, misses = [], 0, 0
    for cid, exp in key["expected_alerts"].items():
        got = alerts[cid]["decision"] if cid in alerts else "NOT_ALERTED"
        ok = got == exp["decision"]
        miss = cid in key["true_matches"] and got in ("NOT_ALERTED", "CLEAR")
        correct += ok
        misses += miss
        rows.append({"customer_id": cid, "name": exp["name"], "expected": exp["decision"], "got": got,
                     "ok": ok, "miss": miss, "model": alerts.get(cid, {}).get("route_model", "-"),
                     "cost_usd": alerts.get(cid, {}).get("cost_usd", 0) or 0})
    unexpected = sorted(set(alerts) - set(key["expected_alerts"]))
    cost = db.fetch_one("SELECT COALESCE(SUM(cost_usd),0) AS usd FROM cost_log WHERE run_id = ?", (run_id,))["usd"]
    t0, t1 = run["notice_received"], run["recommendation_submitted"] or run["finished_at"]
    elapsed = (datetime.fromisoformat(t1) - datetime.fromisoformat(t0)).total_seconds() if t0 and t1 else None
    return {"run_id": run_id, "mode": run["mode"], "status": run["status"], "correct": correct,
            "total": len(key["expected_alerts"]), "misses": misses, "unexpected_alerts": unexpected,
            "cost_usd": round(cost, 6), "notice_to_recommendation_s": elapsed, "rows": rows}


def main() -> None:
    p = argparse.ArgumentParser(description="Evaluate ClearMatch against the answer key")
    p.add_argument("--runs", type=int, default=2)
    p.add_argument("--notice", default=str(config.NOTICE_TEMPLATES_DIR / "fiu_2026_014_volkanov.txt"))
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--backend", choices=config.BACKENDS)
    mode.add_argument("--mock", action="store_true")
    mode.add_argument("--live", action="store_true")
    args = p.parse_args()

    key = json.loads(config.ANSWER_KEY.read_text(encoding="utf-8"))
    backend = args.backend or ("mock" if args.mock else config.live_backend() if args.live else None)
    db.init_db()
    results = []
    for i in range(args.runs):
        run_id = run_designation(args.notice, backend=backend, allow_duplicate=True)  # same notice on purpose
        r = score_run(run_id, key)
        results.append(r)
        print(f"Run {i + 1}: {r['run_id']} [{r['mode']}] {r['correct']}/{r['total']} correct, "
              f"{r['misses']} missed true matches, {len(r['unexpected_alerts'])} unexpected alerts, "
              f"${r['cost_usd']:.5f}, {r['notice_to_recommendation_s']:.1f}s notice to recommendation")
        for row in r["rows"]:
            if not row["ok"]:
                print(f"   wrong: {row['customer_id']} {row['name']}: expected {row['expected']}, got {row['got']}")

    decisions = [{row["customer_id"]: row["got"] for row in r["rows"]} for r in results]
    consistent = all(d == decisions[0] for d in decisions)
    passed = consistent and all(r["misses"] == 0 for r in results)
    report = {"passed": passed, "consistent_across_runs": consistent, "runs": results,
              "generated_at": db.now()}
    out = config.RUNTIME_DIR / "eval_report.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nConsistent across runs: {consistent}.  PASS: {passed}.  Report: {out}")
    observe.flush()
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
