"""Pre-diagnosis alert convergence: time-window aggregation + call-chain topology convergence.

Solves cascading-failure alert storms (e.g. a downstream database/catalog outage triggering
simultaneous alerts across frontend, checkout, and cart):
  1. Time-window aggregation & fingerprint idempotency deduplication within a sliding window.
  2. Call-chain topology convergence using Jaeger's `/api/dependencies` graph (with graceful
     fallback to a configurable static service dependency graph when Jaeger is unreachable).
  3. Upstream derived alerts are folded into the downstream root-cause alert's
     `converged_context`, avoiding redundant Agent runs and alert fatigue.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from opsguard import config

log = logging.getLogger("opsguard.convergence")

# Default microservice call-chain topology (parent -> list of downstream dependencies)
# Used automatically when Jaeger is unavailable so topology convergence works out of the box.
DEFAULT_TOPOLOGY: dict[str, list[str]] = {
    "frontend": ["checkout", "cart", "product-catalog", "recommendation", "ad", "currency"],
    "checkout": ["payment", "shipping", "email", "cart", "product-catalog", "currency", "kafka"],
    "recommendation": ["product-catalog"],
    "cart": ["valkey"],
    "kafka": ["fraud-detection", "accounting"],
}


def load_alert(path: str | Path) -> dict[str, Any]:
    """Load a single alert JSON (or a cascade bundle JSON) from disk."""
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def extract_service(alert: dict[str, Any]) -> str:
    labels = alert.get("labels", {}) or {}
    return str(
        alert.get("service")
        or labels.get("service")
        or labels.get("app")
        or labels.get("job")
        or "unknown"
    ).strip()


def alert_fingerprint(alert: dict[str, Any]) -> str:
    """Compute a deterministic 16-hex-char fingerprint for (alertname, service, severity)."""
    name = str(alert.get("alertname") or alert.get("name") or "").strip()
    labels = alert.get("labels", {}) or {}
    service = extract_service(alert)
    severity = str(alert.get("severity") or labels.get("severity") or "").strip()
    raw = f"{name}|{service}|{severity}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class TopologyGraph:
    """Directed microservice dependency graph (`caller -> {callees}`)."""

    def __init__(self, edges: Optional[dict[str, list[str]]] = None) -> None:
        self._adj: dict[str, set[str]] = {}
        source = edges if edges is not None else DEFAULT_TOPOLOGY
        for parent, children in source.items():
            self._adj.setdefault(parent, set()).update(children)

    @classmethod
    def from_jaeger(
        cls,
        jaeger_url: Optional[str] = None,
        lookback_ms: Optional[int] = None,
        fallback_edges: Optional[dict[str, list[str]]] = None,
    ) -> "TopologyGraph":
        """Fetch live dependency graph from Jaeger `/api/dependencies`; fall back gracefully."""
        base = (jaeger_url or config.JAEGER_URL).rstrip("/")
        lookback = lookback_ms or config.JAEGER_LOOKBACK_MS
        end_ts = int(time.time() * 1000)
        url = f"{base}/api/dependencies?endTs={end_ts}&lookback={lookback}"
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=3) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            edges: dict[str, list[str]] = {}
            for item in payload.get("data", []) or []:
                parent = item.get("parent")
                child = item.get("child")
                if parent and child and parent != child:
                    edges.setdefault(parent, []).append(child)
            if edges:
                log.info("Loaded live service topology from Jaeger (%d callers)", len(edges))
                return cls(edges)
        except Exception as exc:  # noqa: BLE001
            log.debug("Jaeger dependencies unavailable (%s); using fallback topology", exc)
        return cls(fallback_edges if fallback_edges is not None else DEFAULT_TOPOLOGY)

    def downstream_path(self, caller: str, target: str) -> Optional[list[str]]:
        """Return shortest call path `[caller, ..., target]` if `caller` transitively calls `target`."""
        if caller == target:
            return None
        visited: set[str] = {caller}
        queue: deque[list[str]] = deque([[caller]])
        while queue:
            path = queue.popleft()
            node = path[-1]
            for nxt in self._adj.get(node, ()):
                if nxt == target:
                    return path + [nxt]
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(path + [nxt])
        return None


@dataclass
class ConvergenceResult:
    """Output of converging a batch of alerts arriving in a time window."""

    root_alerts: list[dict[str, Any]] = field(default_factory=list)
    suppressed_duplicates: list[dict[str, Any]] = field(default_factory=list)
    suppressed_cascades: list[dict[str, Any]] = field(default_factory=list)


class AlertConvergenceEngine:
    """Stateful sliding-window alert aggregator & call-chain topology convergence engine."""

    def __init__(
        self,
        *,
        dedup_ttl_seconds: Optional[int] = None,
        window_seconds: Optional[int] = None,
        topology: Optional[TopologyGraph] = None,
    ) -> None:
        self.dedup_ttl_seconds = (
            dedup_ttl_seconds if dedup_ttl_seconds is not None else config.DEDUP_TTL_SECONDS
        )
        self.window_seconds = (
            window_seconds if window_seconds is not None else config.CONVERGENCE_WINDOW_SECONDS
        )
        self._topology = topology
        # fingerprint -> last_processed_epoch
        self._seen: dict[str, float] = {}

    def reset(self) -> None:
        self._seen.clear()

    def _get_topology(self) -> TopologyGraph:
        if self._topology is not None:
            return self._topology
        return TopologyGraph.from_jaeger()

    def _evict_expired(self, now: float) -> None:
        expired = [fp for fp, ts in self._seen.items() if now - ts > self.dedup_ttl_seconds]
        for fp in expired:
            self._seen.pop(fp, None)

    def is_duplicate(self, fingerprint: str, *, now: Optional[float] = None, mark_seen: bool = True) -> bool:
        """Check whether `fingerprint` was already handled within `dedup_ttl_seconds`."""
        ts = now if now is not None else time.time()
        self._evict_expired(ts)
        last = self._seen.get(fingerprint)
        if last is not None and ts - last <= self.dedup_ttl_seconds:
            return True
        if mark_seen:
            self._seen[fingerprint] = ts
        return False

    def converge_batch(
        self,
        alerts: list[dict[str, Any]],
        *,
        now: Optional[float] = None,
        topology: Optional[TopologyGraph] = None,
    ) -> ConvergenceResult:
        """Aggregate a time-window batch of alerts and converge cascading upstream symptoms.

        Steps:
          1. Deduplicate identical fingerprints within the batch (merging occurrence counts)
             and skip fingerprints already processed within `dedup_ttl_seconds`.
          2. Using the call-chain topology, detect upstream services whose alerts are
             downstream-reachable from a failing callee in the same batch.
          3. Attach suppressed upstream alerts onto the downstream root-cause alert's
             `converged_context`, returning only the root alert(s) for diagnosis.
        """
        ts = now if now is not None else time.time()
        self._evict_expired(ts)
        result = ConvergenceResult()

        # Step 1: Time-window aggregation by fingerprint
        aggregated: dict[str, dict[str, Any]] = {}
        for raw in alerts:
            fp = alert_fingerprint(raw)
            if fp in aggregated:
                entry = aggregated[fp]
                entry["_agg_count"] += 1
                inst = (raw.get("labels") or {}).get("instance")
                if inst and inst not in entry["_agg_instances"]:
                    entry["_agg_instances"].append(inst)
                result.suppressed_duplicates.append(
                    {"fingerprint": fp, "service": extract_service(raw), "alertname": raw.get("alertname")}
                )
                continue

            if self.is_duplicate(fp, now=ts, mark_seen=False):
                result.suppressed_duplicates.append(
                    {"fingerprint": fp, "service": extract_service(raw), "alertname": raw.get("alertname")}
                )
                continue

            cloned = dict(raw)
            inst = (raw.get("labels") or {}).get("instance")
            cloned["_agg_count"] = 1
            cloned["_agg_instances"] = [inst] if inst else []
            cloned["_fingerprint"] = fp
            aggregated[fp] = cloned

        if not aggregated:
            return result

        # Step 2: Call-chain topology convergence
        graph = topology or self._get_topology()
        candidates = list(aggregated.values())
        service_to_fps: dict[str, list[str]] = {}
        for item in candidates:
            service_to_fps.setdefault(extract_service(item), []).append(item["_fingerprint"])

        active_services = set(service_to_fps.keys())
        # Identify true downstream root services (those with no failing downstream callee)
        root_services: set[str] = set()
        for svc in active_services:
            has_failing_downstream = any(
                graph.downstream_path(svc, other) is not None
                for other in active_services
                if other != svc
            )
            if not has_failing_downstream:
                root_services.add(svc)

        # Safety net: if a dependency cycle leaves no sink service, treat all active services as roots
        if not root_services:
            root_services = set(active_services)

        # Map each upstream derived service -> (downstream_root_service, path)
        derived_map: dict[str, tuple[str, list[str]]] = {}
        for svc in active_services:
            if svc in root_services:
                continue
            best_root: Optional[str] = None
            best_path: Optional[list[str]] = None
            for root_svc in sorted(root_services):
                path = graph.downstream_path(svc, root_svc)
                if path is not None:
                    if best_path is None or len(path) < len(best_path):
                        best_root = root_svc
                        best_path = path
            if best_root and best_path:
                derived_map[svc] = (best_root, best_path)

        # Attach derived upstream alerts to their downstream root-cause alert(s)
        root_buckets: dict[str, dict[str, Any]] = {}
        for item in candidates:
            svc = extract_service(item)
            if svc not in derived_map:
                root_buckets[item["_fingerprint"]] = item

        # Safety net: if a cycle caused all services to be marked derived, keep all candidates
        if not root_buckets:
            root_buckets = {item["_fingerprint"]: item for item in candidates}
            derived_map.clear()

        for item in candidates:
            svc = extract_service(item)
            if svc in derived_map:
                root_svc, path = derived_map[svc]
                target_fps = service_to_fps.get(root_svc, [])
                attached_fp = next((f for f in target_fps if f in root_buckets), None)
                summary = {
                    "service": svc,
                    "alertname": item.get("alertname"),
                    "fingerprint": item["_fingerprint"],
                    "occurrences": item["_agg_count"],
                    "cascade_path": " -> ".join(path),
                }
                if attached_fp:
                    root_item = root_buckets[attached_fp]
                    ctx = root_item.setdefault(
                        "converged_context",
                        {
                            "window_seconds": self.window_seconds,
                            "derived_alerts": [],
                            "affected_upstream": [],
                        },
                    )
                    ctx["derived_alerts"].append(summary)
                    if svc not in ctx["affected_upstream"]:
                        ctx["affected_upstream"].append(svc)
                result.suppressed_cascades.append(summary)
                # Mark suppressed cascade fingerprint as seen so retries don't re-trigger it
                self._seen[item["_fingerprint"]] = ts

        for fp, root_item in root_buckets.items():
            agg_count = root_item.pop("_agg_count", 1)
            agg_instances = root_item.pop("_agg_instances", [])
            root_item.pop("_fingerprint", None)
            if agg_count > 1 or agg_instances:
                ctx = root_item.setdefault(
                    "converged_context",
                    {
                        "window_seconds": self.window_seconds,
                        "derived_alerts": [],
                        "affected_upstream": [],
                    },
                )
                ctx["aggregated_occurrences"] = agg_count
                if agg_instances:
                    ctx["affected_instances"] = agg_instances
            self._seen[fp] = ts
            result.root_alerts.append(root_item)

        return result


# Module-level default engine instance for CLI & server orchestration
default_engine = AlertConvergenceEngine()
