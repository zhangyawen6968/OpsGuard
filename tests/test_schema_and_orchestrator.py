"""Unit tests for Pydantic schemas, low-confidence escape hatch, and dual-agent routing."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from opsguard import config, orchestrator
from opsguard.core.convergence import AlertConvergenceEngine
from opsguard.core.schema import Diagnosis, ExecutedAction, FixResult
from opsguard.integrations import memory
from opsguard.integrations.hitl_store import HITLStore


def test_diagnosis_fallback_triggers_low_confidence() -> None:
    fb = Diagnosis.fallback("timeout")
    assert fb.confidence == 0.0
    assert fb.confidence < config.CONFIDENCE_THRESHOLD
    assert fb.evidence and "timeout" in fb.evidence[0]


def test_hybrid_root_cause_auto_remediate_and_code_fix_pr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = HITLStore(tmp_path / "tickets.db")
    engine = AlertConvergenceEngine()
    monkeypatch.setattr(config, "HITL_APPROVAL_REQUIRED", True)
    monkeypatch.setattr(config, "FEISHU_WEBHOOK_URL", "")

    stored_in_milvus: list[Any] = []
    monkeypatch.setattr(memory, "store_ticket", lambda report, ticket_id="": stored_in_milvus.append(ticket_id) or True)

    fake_diag = Diagnosis(
        summary="recommendation 内存泄漏导致 OOM，已滚动重启止血并需改码根治",
        kind="deploy_regression",
        suspect_service="recommendation",
        suspect_file_hint="recommendation_server.py",
        remediation_type="online_op",
        remediation_detail="已重启工作负载止血，并需将全局缓存改为有界 deque",
        confidence=0.92,
        evidence=["kubectl describe 显示 OOMKilled", "git show 发现无界 list 缓存"],
        also_code_fix=True,
        executed_actions=[
            ExecutedAction(
                action="restart_instance",
                target="recommendation",
                command="kubectl -n otel-demo rollout restart deploy/recommendation",
            )
        ],
    )
    fake_fix = FixResult(
        verified=True,
        pr_url="https://github.com/example/recommendation/pull/42",
        build_cmd="python -m py_compile recommendation_server.py",
        test_cmd="pytest -v",
        changed_files=["recommendation_server.py"],
    )

    async def _fake_diagnose(alert: dict) -> dict:
        return {"diagnosis": fake_diag, "meta": {"attempts": 1, "degraded": None}}

    async def _fake_code_fix(diag: dict, **kwargs: Any) -> dict:
        return {"fix": fake_fix, "meta": {"degraded": None}}

    monkeypatch.setattr(orchestrator, "diagnose", _fake_diagnose)
    monkeypatch.setattr(orchestrator, "code_fix", _fake_code_fix)

    report = asyncio.run(
        orchestrator.run_alert(
            {"alertname": "PodOOMKilled", "service": "recommendation"},
            convergence_engine=engine,
            store=store,
        )
    )

    assert report["route"] == "auto_remediated_and_code_fix_pr"
    assert report["fix"]["verified"] is True
    assert report["fix"]["pr_url"].endswith("/pull/42")
    assert report["approval_status"] == "pending_approval"
    # HITL gate: must NOT index into Milvus before human approves!
    assert stored_in_milvus == []


def test_low_confidence_escape_hatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = HITLStore(tmp_path / "tickets.db")
    engine = AlertConvergenceEngine()
    monkeypatch.setattr(config, "FEISHU_WEBHOOK_URL", "")

    async def _fake_diagnose(alert: dict) -> dict:
        return {"diagnosis": Diagnosis.fallback("telemetry_missing"), "meta": {"attempts": 3, "degraded": "timeout"}}

    monkeypatch.setattr(orchestrator, "diagnose", _fake_diagnose)

    report = asyncio.run(
        orchestrator.run_alert(
            {"alertname": "MysteryBlip", "service": "unknown-edge"},
            convergence_engine=engine,
            store=store,
        )
    )
    assert report["route"] == "feishu_low_confidence"
    assert report["ticket_id"] is not None
