"""Unit tests for time-window alert aggregation and call-chain topology convergence."""
from __future__ import annotations

from opsguard import config
from opsguard.core.convergence import AlertConvergenceEngine, TopologyGraph, load_alert


def test_cascade_storm_topology_convergence() -> None:
    payload = load_alert(config.REPO_ROOT / "alerts" / "s13_cascade_storm.json")
    alerts = payload["alerts"]
    assert len(alerts) == 5  # 3 upstream derived + 2 duplicate root alerts

    topo = TopologyGraph(
        {
            "frontend": ["checkout", "recommendation", "product-catalog"],
            "checkout": ["product-catalog"],
            "recommendation": ["product-catalog"],
        }
    )
    engine = AlertConvergenceEngine(dedup_ttl_seconds=300, window_seconds=60, topology=topo)
    result = engine.converge_batch(alerts, now=1000.0)

    # All 5 alerts must converge down to 1 root-cause diagnosis on `product-catalog`
    assert len(result.root_alerts) == 1
    assert len(result.suppressed_duplicates) == 1
    assert len(result.suppressed_cascades) == 3

    root = result.root_alerts[0]
    assert root["service"] == "product-catalog"
    ctx = root["converged_context"]
    assert ctx["aggregated_occurrences"] == 2
    assert set(ctx["affected_upstream"]) == {"frontend", "checkout", "recommendation"}
    assert len(ctx["derived_alerts"]) == 3


def test_ttl_idempotency_deduplication() -> None:
    engine = AlertConvergenceEngine(dedup_ttl_seconds=60, topology=TopologyGraph({}))
    alert = {
        "alertname": "HighCPUThrottling",
        "service": "ad",
        "labels": {"service": "ad", "severity": "warning"},
    }
    first = engine.converge_batch([alert], now=100.0)
    assert len(first.root_alerts) == 1

    # Within TTL -> suppressed
    second = engine.converge_batch([alert], now=130.0)
    assert len(second.root_alerts) == 0
    assert len(second.suppressed_duplicates) == 1

    # After TTL expires -> accepted again
    third = engine.converge_batch([alert], now=200.0)
    assert len(third.root_alerts) == 1
