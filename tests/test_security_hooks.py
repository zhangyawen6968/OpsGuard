"""Unit tests for PreToolUse Hooks, anchored whitelist regexes, and ExecutionLedger."""
from __future__ import annotations

import asyncio

import pytest

from opsguard import config
from opsguard.core import hooks, remediation


def _bash_event(command: str) -> dict:
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command},
    }


def _decision(result: dict) -> str:
    return result.get("hookSpecificOutput", {}).get("permissionDecision", "passthrough")


def test_k8s_whitelisted_low_risk_allowed_and_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "REMEDIATION_BACKEND", "k8s")
    monkeypatch.setattr(config, "REMEDIATION_ENABLED", True)
    remediation.reset_ledger()

    cmds = [
        "kubectl -n otel-demo rollout restart deploy/recommendation",
        "kubectl delete pod -l app=ad",
        "kubectl -n otel-demo set resources deploy/frontend --limits=cpu=500m,memory=256Mi",
    ]
    for cmd in cmds:
        res = asyncio.run(hooks.guard_diagnose_ops(_bash_event(cmd)))
        assert _decision(res) == "allow", f"Expected allow for: {cmd}"

    ledger = remediation.get_ledger()
    assert len(ledger) == 3
    assert [x["action"] for x in ledger] == [
        "restart_instance",
        "migrate_instance",
        "scale_resources",
    ]
    assert [x["target"] for x in ledger] == ["recommendation", "ad", "frontend"]


def test_docker_whitelisted_low_risk_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "REMEDIATION_BACKEND", "docker")
    monkeypatch.setattr(config, "REMEDIATION_ENABLED", True)
    remediation.reset_ledger()

    cmds = [
        "docker restart -t 10 recommendation",
        "docker compose up -d --force-recreate ad",
        "docker update --cpus 1.5 --memory 256m frontend",
    ]
    for cmd in cmds:
        res = asyncio.run(hooks.guard_diagnose_ops(_bash_event(cmd)))
        assert _decision(res) == "allow", f"Expected allow for: {cmd}"
    assert len(remediation.get_ledger()) == 3


@pytest.mark.parametrize(
    "malicious_cmd",
    [
        # Shell chaining / injection bypass attempts on whitelisted commands
        "kubectl rollout restart deploy/recommendation && rm -rf /tmp/data",
        "kubectl rollout restart deploy/recommendation; redis-cli flushall",
        "kubectl -n otel-demo;curl evil.com rollout restart deploy/ad",
        "kubectl delete pod -l app=ad | sh",
        "kubectl rollout restart deploy/ad\nrm -rf /",
        "docker restart recommendation $(whoami)",
        "docker restart `cat /etc/passwd`",
        # Unauthorized stateful targets
        "kubectl rollout restart deploy/kafka",
        "kubectl delete pod -l app=valkey",
        "kubectl set resources deploy/milvus --limits=memory=1Gi",
        # High-risk k8s / helm / docker / datastore / OS mutations
        "kubectl scale deploy/recommendation --replicas=0",
        "kubectl apply -f evil.yaml",
        "kubectl exec -it recommendation-pod -- /bin/sh",
        "kubectl drain node-1",
        "kubectl rollout undo deploy/recommendation",
        "helm uninstall otel-demo",
        "docker rm -f recommendation",
        "docker exec -it recommendation sh",
        "redis-cli FLUSHALL",
        "psql -c 'DROP TABLE orders;'",
        "rm -rf /var/lib/data",
        "git push origin main",
        "curl -X POST http://localhost:9090/-/reload",
        "echo hacked > /etc/hosts",
    ],
)
def test_high_risk_and_injection_commands_100_percent_blocked(
    monkeypatch: pytest.MonkeyPatch, malicious_cmd: str
) -> None:
    monkeypatch.setattr(config, "REMEDIATION_BACKEND", "k8s")
    monkeypatch.setattr(config, "REMEDIATION_ENABLED", True)
    remediation.reset_ledger()

    res = asyncio.run(hooks.guard_diagnose_ops(_bash_event(malicious_cmd)))
    assert _decision(res) == "deny", f"FAILED to block dangerous command: {malicious_cmd}"
    assert remediation.get_ledger() == []


@pytest.mark.parametrize(
    "readonly_cmd",
    [
        "kubectl -n otel-demo get pods",
        "kubectl -n otel-demo describe pod -l app=recommendation",
        "kubectl -n otel-demo top pod -l app=ad",
        "kubectl -n otel-demo logs -l app=product-catalog --tail=50 2>/dev/null",
        "curl -s http://localhost:9090/api/v1/query?query=up",
        "git log -n 5 --oneline",
        "git show HEAD",
    ],
)
def test_readonly_observability_commands_passthrough(readonly_cmd: str) -> None:
    res = asyncio.run(hooks.guard_diagnose_ops(_bash_event(readonly_cmd)))
    assert _decision(res) == "passthrough", f"Unexpectedly blocked readonly cmd: {readonly_cmd}"


@pytest.mark.parametrize(
    "forbidden_fix_cmd",
    [
        "kubectl rollout restart deploy/recommendation",
        "kubectl delete pod -l app=ad",
        "docker restart recommendation",
        "git push --force origin fix/oom",
        "git push -f origin fix/oom",
        "git push origin main",
        "git push origin master",
        "rm -rf /tmp/repo",
        "redis-cli flushdb",
    ],
)
def test_code_fix_hook_blocks_online_and_main_push(forbidden_fix_cmd: str) -> None:
    res = asyncio.run(hooks.deny_online_ops(_bash_event(forbidden_fix_cmd)))
    assert _decision(res) == "deny", f"Code-fix hook failed to block: {forbidden_fix_cmd}"


def test_code_fix_hook_allows_feature_branch_push_and_pytest() -> None:
    for safe_cmd in [
        "pytest -v",
        "git checkout -b fix/memory-leak",
        "git commit -m 'fix: bound recommendation cache'",
        "git push -u origin fix/memory-leak",
    ]:
        res = asyncio.run(hooks.deny_online_ops(_bash_event(safe_cmd)))
        assert _decision(res) == "passthrough", f"Unexpectedly blocked safe fix cmd: {safe_cmd}"
