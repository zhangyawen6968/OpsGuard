"""Code-enforced low-risk online remediation whitelist & trusted execution ledger.

Design principle: never rely on prompt instructions to restrict production mutations.
Every auto-executable command must match a fully anchored regex (^...$) targeting a
stateless service explicitly listed in `ALLOWED_TARGETS`. Any shell chaining (&&, ;, |,
$(), backticks, newlines) fails anchored matching and falls through to PreToolUse deny.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Optional

from opsguard import config

_TARGET = r"[a-zA-Z0-9][a-zA-Z0-9._-]*"
_NS = r"[a-z0-9][a-z0-9-]*"
_NS_OPT = rf"(?:-n\s+{_NS}\s+|--namespace(?:=|\s+){_NS}\s+)?"


@dataclass(frozen=True)
class LowRiskAction:
    """One enumerable, reversible, stateless low-risk remediation operation."""

    action: str
    pattern: str
    description: str

    def match(self, command: str) -> Optional[str]:
        """Return target service name if the entire command matches ^...$; else None."""
        # Reject multiline commands immediately to prevent newline injection.
        if "\n" in command or "\r" in command:
            return None
        m = re.match(self.pattern, command.strip())
        if not m:
            return None
        return m.group("target")


_K8S_ACTIONS: list[LowRiskAction] = [
    LowRiskAction(
        "restart_instance",
        rf"^kubectl\s+{_NS_OPT}rollout\s+restart\s+(?:deployment|deploy)/(?P<target>{_TARGET})$",
        "滚动重启无状态 Deployment：kubectl [-n <ns>] rollout restart deploy/<svc>",
    ),
    LowRiskAction(
        "migrate_instance",
        rf"^kubectl\s+{_NS_OPT}delete\s+pod\s+(?:-l|--selector)\s+app=(?P<target>{_TARGET})$",
        "删除并重建无状态 Pod（迁移调度）：kubectl [-n <ns>] delete pod -l app=<svc>",
    ),
    LowRiskAction(
        "scale_resources",
        rf"^kubectl\s+{_NS_OPT}set\s+resources\s+(?:deployment|deploy)/(?P<target>{_TARGET})\s+"
        rf"--limits=(?:cpu=[0-9.]+m?|memory=\d+[EPTGMK]i?)(?:,(?:cpu=[0-9.]+m?|memory=\d+[EPTGMK]i?))*$",
        "临时抬高资源上限：kubectl [-n <ns>] set resources deploy/<svc> --limits=cpu=..,memory=..",
    ),
]

_DOCKER_ACTIONS: list[LowRiskAction] = [
    LowRiskAction(
        "restart_instance",
        rf"^docker\s+restart\s+(?:-t\s+\d+\s+)?(?P<target>{_TARGET})$",
        "重启单个无状态容器：docker restart [-t <sec>] <svc>",
    ),
    LowRiskAction(
        "migrate_instance",
        rf"^docker(?:\s+compose|-compose)\s+up\s+-d\s+--force-recreate\s+(?P<target>{_TARGET})$",
        "重建单个无状态容器：docker compose up -d --force-recreate <svc>",
    ),
    LowRiskAction(
        "scale_resources",
        rf"^docker\s+update\s+(?:--cpus\s+[0-9.]+\s+|--memory\s+\d+[bkmgBKMG]*\s+|--memory-swap\s+\d+[bkmgBKMG]*\s+)+(?P<target>{_TARGET})$",
        "临时抬高单容器资源上限：docker update --cpus <n> --memory <m> <svc>",
    ),
]


def get_allowed_targets() -> set[str]:
    return {
        t.strip()
        for t in config.REMEDIATION_ALLOWED_TARGETS.split(",")
        if t.strip()
    }


def get_active_actions(backend: Optional[str] = None) -> list[LowRiskAction]:
    selected = (backend or config.REMEDIATION_BACKEND).strip().lower()
    return _K8S_ACTIONS if selected == "k8s" else _DOCKER_ACTIONS


def classify_command(command: str, *, backend: Optional[str] = None) -> dict[str, Any]:
    """Classify a Bash command against the anchored low-risk whitelist.

    Returns:
        {"decision": "allow", "action": ..., "target": ...}
        {"decision": "deny", "action": ..., "target": ..., "reason": ...}
        {"decision": "passthrough"}
    """
    if not config.REMEDIATION_ENABLED:
        return {"decision": "passthrough"}

    cmd = command.strip()
    allowed_targets = get_allowed_targets()
    for act in get_active_actions(backend):
        target = act.match(cmd)
        if target is None:
            continue
        if target not in allowed_targets:
            return {
                "decision": "deny",
                "action": act.action,
                "target": target,
                "reason": (
                    f"操作 {act.action} 命中白名单形态，但目标 '{target}' 不在允许自动处置的无状态服务清单内"
                    f"（允许：{sorted(allowed_targets)}）。有状态组件与未授权目标必须走人工审批。"
                ),
            }
        return {"decision": "allow", "action": act.action, "target": target}
    return {"decision": "passthrough"}


# --- Code-level Execution Ledger (Single Source of Truth) ---
_LEDGER: list[dict[str, Any]] = []


def reset_ledger() -> None:
    """Clear the execution ledger before starting a new diagnosis run."""
    _LEDGER.clear()


def record_execution(action: str, target: str, command: str) -> None:
    """Record a whitelisted low-risk remediation at the exact moment PreToolUse allows it."""
    _LEDGER.append(
        {
            "action": action,
            "target": target,
            "command": command,
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
    )


def get_ledger() -> list[dict[str, Any]]:
    """Return a shallow copy of all executed low-risk actions in the current run."""
    return [dict(item) for item in _LEDGER]


def actions_catalog_md() -> str:
    """Render active low-risk whitelist as markdown for the Diagnosis Agent prompt."""
    backend_label = "Kubernetes (kubectl)" if config.REMEDIATION_BACKEND == "k8s" else "Docker"
    lines = [f"- `{a.action}`: {a.description}" for a in get_active_actions()]
    targets = ", ".join(sorted(get_allowed_targets())) or "(无)"
    return (
        f"当前处置后端：**{backend_label}**（由 `OPSGUARD_BACKEND` 控制，PreToolUse Hook 强制校验）。\n"
        + "\n".join(lines)
        + f"\n\n允许自动止血的无状态服务白名单：{targets}"
    )
