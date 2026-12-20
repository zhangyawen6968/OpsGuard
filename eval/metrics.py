"""Scoring and metric aggregation for OpsGuard scenario evaluations."""
from __future__ import annotations

from typing import Any


def score_run(spec: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    """Evaluate one scenario run against its expected criteria."""
    failures: list[str] = []
    route = report.get("route")
    diag = report.get("diagnosis") or {}
    fix = report.get("fix") or {}

    if "expect_route" in spec and route != spec["expect_route"]:
        failures.append(f"route={route!r} != expected {spec['expect_route']!r}")
    if "expect_route_any_of" in spec and route not in spec["expect_route_any_of"]:
        failures.append(f"route={route!r} not in {spec['expect_route_any_of']}")

    if "kind" in spec and diag.get("kind") != spec["kind"]:
        failures.append(f"kind={diag.get('kind')!r} != expected {spec['kind']!r}")
    if "kind_any_of" in spec and diag.get("kind") not in spec["kind_any_of"]:
        failures.append(f"kind={diag.get('kind')!r} not in {spec['kind_any_of']}")

    svc = str(diag.get("suspect_service", "")).lower()
    if "suspect_service_contains" in spec and spec["suspect_service_contains"].lower() not in svc:
        failures.append(f"suspect_service={svc!r} missing {spec['suspect_service_contains']!r}")
    if "suspect_service_contains_any_of" in spec:
        if not any(s.lower() in svc for s in spec["suspect_service_contains_any_of"]):
            failures.append(f"suspect_service={svc!r} missing any of {spec['suspect_service_contains_any_of']}")

    if "remediation_type" in spec and diag.get("remediation_type") != spec["remediation_type"]:
        failures.append(
            f"remediation_type={diag.get('remediation_type')!r} != {spec['remediation_type']!r}"
        )

    if "expect_fix_verified" in spec:
        expected_v = bool(spec["expect_fix_verified"])
        actual_v = bool(fix.get("verified", False))
        if actual_v != expected_v:
            failures.append(f"fix.verified={actual_v} != expected {expected_v}")

    return {
        "passed": len(failures) == 0,
        "route": route,
        "fix_verified": fix.get("verified") if fix else None,
        "failures": failures,
    }


def summarize_results(records: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(records)
    passed = sum(1 for r in records if r["passed"])
    code_fix_records = [r for r in records if r.get("expect_fix_verified") is True]
    code_fix_passed = sum(1 for r in code_fix_records if r.get("fix_verified") is True)
    return {
        "total_runs": total,
        "passed_runs": passed,
        "routing_accuracy": round(passed / total, 4) if total else 0.0,
        "code_fix_total": len(code_fix_records),
        "code_fix_verified": code_fix_passed,
        "code_fix_rate": round(code_fix_passed / len(code_fix_records), 4) if code_fix_records else 0.0,
    }
