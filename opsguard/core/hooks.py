"""PreToolUse security hooks enforcing hard tool-layer guardrails for both agents.

Diagnosis Agent (`guard_diagnose_ops`):
  1. Anchored low-risk whitelist match + authorized stateless target -> explicit `allow` + record in ExecutionLedger.
  2. Anchored low-risk whitelist match + unauthorized target (e.g. kafka/redis/db) -> hard `deny`.
  3. Any high-risk, mutating, destructive, or shell-injection command -> hard `deny`.
  4. Pure read-only observability commands (kubectl get/describe/logs/top, curl GET, git log/show) -> passthrough.

Code-Fix Agent (`deny_online_ops`):
  Allows local code editing, build+test, feature-branch push, and PR creation.
  Hard-denies all online infrastructure changes, `rm -rf`, force pushes, and pushes to master/main.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from opsguard.core import remediation

# High-risk / mutating / injection patterns blocked for Diagnosis Agent
_DIAGNOSE_DENY_PATTERNS: list[str] = [
    # Any mutating or interactive kubectl verb anywhere in command (blocks flag-embedded injection too)
    r"\bkubectl\b.*\b(apply|delete|scale|edit|patch|create|replace|rollout\s+undo|rollout\s+restart|cordon|drain|uncordon|taint|set|exec|cp|attach|port-forward|label|annotate)\b",
    # Chained shell injection via semicolon/ampersand after kubectl or docker
    r"\b(?:kubectl|docker)\b[^;\n]*[;&|]{1,2}\s*(?:curl|wget|sh|bash|rm|nc|python|perl|ruby)\b",
    r"\bhelm\s+(install|upgrade|uninstall|rollback|delete)\b",
    # Docker mutations (anchored low-risk ones are handled before reaching this list)
    r"\bdocker\s+(rm|rmi|stop|kill|exec|run|restart|update|pause|unpause|prune|build|push)\b",
    r"\bdocker(?:\s+compose|-compose)\b(?![.*])",
    # Stateful datastores & destructive SQL/cache commands
    r"\b(redis-cli|valkey-cli|mysql|psql|mongo|mongosh|sqlite3|etcdctl)\b",
    r"\b(flushall|flushdb|drop\s+(?:table|database|collection)|delete\s+from|truncate\s+table)\b",
    # Git mutations
    r"\bgit\s+(push|commit|merge|reset|rebase|checkout\s+-b|tag|clone|clean|cherry-pick)\b",
    r"\bgit\s+branch\s+(-[dDmM]\b|(?!-)\S)",
    # Destructive OS / filesystem / privilege commands
    r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f?\b|\brm\s+--recursive\b",
    r"\b(chmod|chown|mkfs|dd|shutdown|reboot|kill|pkill|killall|sudo|su)\b",
    # File write redirection (allow 2>/dev/null, >/dev/stdout, >/dev/stderr)
    r"(?:^|[^0-9])>\s*(?!/dev/(?:null|stdout|stderr)\b)\S",
    r"\btee\s+",
    # Mutating HTTP methods via curl/wget
    r"\bcurl\b.*\s(?:-X|--request)\s+(?:POST|PUT|DELETE|PATCH)\b",
    r"\bcurl\b.*\s(?:-d|--data|--data-raw|--data-binary|-F|--form)\b",
    # Shell injection / subshell execution primitives
    r"\$\([^)]+\)|`[^`]+`",
    r"\b(eval|exec)\s+",
    r"\|\s*(?:ba)?sh\b|\|\s*zsh\b|\|\s*python3?\b",
]

# Patterns blocked for Code-Fix Agent (may edit local repo & push feature branch, never touch prod or main/master)
_FIX_DENY_PATTERNS: list[str] = [
    r"\bkubectl\s+(?:(?:-n|--namespace)\s+\S+\s+)?(apply|delete|scale|edit|patch|create|replace|rollout|cordon|drain|set|exec|cp|attach|port-forward)\b",
    r"\bhelm\s+(install|upgrade|uninstall|rollback|delete)\b",
    r"\bdocker\s+(rm|rmi|stop|restart|kill|update|exec|pause|unpause)\b",
    r"\bdocker(?:\s+compose|-compose)\s+(up|down|restart|stop|rm)\b",
    r"\b(redis-cli|valkey-cli|mysql|psql|mongo|mongosh|etcdctl)\b",
    r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f?\b",
    r"\bgit\s+push\b.*(?:\s--force\b|\s-f\b|\s--force-with-lease\b)",
    r"\bgit\s+push\b.*\b(?:master|main)\b",
    r"\bgit\s+push\b.*:(?:master|main)\b",
]


def _extract_bash_command(input_data: dict[str, Any]) -> str:
    if input_data.get("tool_name") != "Bash":
        return ""
    return str(input_data.get("tool_input", {}).get("command", ""))


def _deny(input_data: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": input_data.get("hook_event_name", "PreToolUse"),
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def _allow(input_data: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": input_data.get("hook_event_name", "PreToolUse"),
            "permissionDecision": "allow",
            "permissionDecisionReason": reason,
        }
    }


def _match_any(command: str, patterns: list[str]) -> Optional[str]:
    for pat in patterns:
        if re.search(pat, command, flags=re.IGNORECASE):
            return pat
    return None


async def guard_diagnose_ops(
    input_data: dict[str, Any],
    tool_use_id: Any = None,
    context: Any = None,
) -> dict[str, Any]:
    """PreToolUse hook for Diagnosis Agent: read-only + anchored low-risk whitelist + ledger."""
    command = _extract_bash_command(input_data)
    if not command:
        return {}

    verdict = remediation.classify_command(command)
    if verdict["decision"] == "allow":
        remediation.record_execution(verdict["action"], verdict["target"], command.strip())
        return _allow(
            input_data,
            f"命中低风险白名单，已放行并记入执行台账：{verdict['action']} -> {verdict['target']}",
        )
    if verdict["decision"] == "deny":
        return _deny(input_data, verdict["reason"])

    hit = _match_any(command, _DIAGNOSE_DENY_PATTERNS)
    if hit:
        return _deny(
            input_data,
            f"诊断 Agent 禁止此高危/写变更/注入命令（命中规则: {hit}）。高风险操作须经飞书人工审批。",
        )
    return {}


async def deny_online_ops(
    input_data: dict[str, Any],
    tool_use_id: Any = None,
    context: Any = None,
) -> dict[str, Any]:
    """PreToolUse hook for Code-Fix Agent: no online infra mutation, no force push, no direct main/master push."""
    command = _extract_bash_command(input_data)
    if not command:
        return {}

    hit = _match_any(command, _FIX_DENY_PATTERNS)
    if hit:
        return _deny(
            input_data,
            f"修复 Agent 禁止线上变更、强推或直推主干（命中规则: {hit}）。仅允许改码、验证并推特性分支提 PR。",
        )
    return {}
