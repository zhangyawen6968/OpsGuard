"""Evaluation runner for OpsGuard's 13 fault scenarios (23 total rounds).

Usage:
    python -m eval.run --dry-run
    python -m eval.run --only s2_cpu_throttle s13_cascade_storm
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

from eval.metrics import score_run, summarize_results
from opsguard import config
from opsguard.core.convergence import AlertConvergenceEngine, load_alert
from opsguard.orchestrator import run_alert, run_alert_batch

EXPECTED_PATH = config.REPO_ROOT / "eval" / "expected.json"


def load_expected() -> dict[str, Any]:
    with open(EXPECTED_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def validate_fixtures(expected: dict[str, Any]) -> tuple[int, int]:
    total_runs = 0
    for name, spec in expected.items():
        alert_path = config.REPO_ROOT / spec["alert"]
        if not alert_path.exists():
            raise FileNotFoundError(f"Scenario {name} missing fixture: {alert_path}")
        load_alert(alert_path)
        total_runs += int(spec.get("runs", 1))
    return len(expected), total_runs


async def run_eval(only: list[str] | None, dry_run: bool) -> dict[str, Any]:
    expected = load_expected()
    scenario_count, planned_runs = validate_fixtures(expected)
    if dry_run:
        print(f"[dry-run] Validated {scenario_count} scenarios ({planned_runs} total rounds). All fixtures OK.")
        return {"scenarios": scenario_count, "planned_runs": planned_runs, "dry_run": True}

    selected = {k: v for k, v in expected.items() if not only or k in only}
    engine = AlertConvergenceEngine()
    records: list[dict[str, Any]] = []

    for name, spec in selected.items():
        alert_data = load_alert(config.REPO_ROOT / spec["alert"])
        runs = int(spec.get("runs", 1))
        for idx in range(runs):
            if not spec.get("depends_on"):
                engine.reset()
            if spec.get("mode") == "batch":
                batch_res = await run_alert_batch(alert_data["alerts"], convergence_engine=engine)
                rep = batch_res["reports"][0] if batch_res["reports"] else {"route": "empty"}
            else:
                rep = await run_alert(alert_data, convergence_engine=engine)
            scored = score_run(spec, rep)
            scored["scenario"] = name
            scored["run_index"] = idx + 1
            scored["expect_fix_verified"] = spec.get("expect_fix_verified")
            records.append(scored)
            status = "PASS" if scored["passed"] else f"FAIL ({'; '.join(scored['failures'])})"
            print(f"[{name} #{idx + 1}] route={scored['route']} -> {status}")

    summary = summarize_results(records)
    print("\n=== Eval Summary ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return {"summary": summary, "records": records}


def main() -> None:
    parser = argparse.ArgumentParser(description="Run OpsGuard evaluation benchmark")
    parser.add_argument("--dry-run", action="store_true", help="Validate fixtures only without invoking Agents")
    parser.add_argument("--only", nargs="+", help="Run a subset of scenarios by key")
    args = parser.parse_args()
    asyncio.run(run_eval(args.only, args.dry_run))


if __name__ == "__main__":
    main()
