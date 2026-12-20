"""Unit tests for FastAPI HITL Feishu approval callbacks, Milvus gating, and MCP RAG tool."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opsguard import config
from opsguard.core.convergence import AlertConvergenceEngine
from opsguard.integrations import memory, rag_tool
from opsguard.integrations.hitl_store import HITLStore
from opsguard.server import create_app


def _sample_report() -> dict:
    return {
        "alert": {"alertname": "PodOOMKilled", "service": "recommendation"},
        "route": "code_fix_pr",
        "routing_note": "已自动提 PR，请确认沉淀经验库",
        "diagnosis": {
            "summary": "recommendation 缓存无界增长导致 OOM",
            "kind": "deploy_regression",
            "suspect_service": "recommendation",
            "remediation_type": "code_fix",
            "remediation_detail": "改为 deque(maxlen=1000)",
            "confidence": 0.91,
            "evidence": ["OOMKilled RestartCount=3"],
            "also_code_fix": False,
            "executed_actions": [],
        },
        "fix": {
            "verified": True,
            "pr_url": "https://github.com/example/recommendation/pull/7",
            "changed_files": ["recommendation.py"],
        },
        "meta": {"fingerprint": "abc1234567890def"},
    }


def test_feishu_url_verification_challenge(tmp_path: Path) -> None:
    app = create_app(store=HITLStore(tmp_path / "hitl.db"), convergence_engine=AlertConvergenceEngine())
    client = TestClient(app)

    resp = client.post(
        "/webhook/feishu/callback",
        json={"type": "url_verification", "challenge": "challenge-xyz-123"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"challenge": "challenge-xyz-123"}


def test_feishu_callback_approve_indexes_into_milvus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = HITLStore(tmp_path / "hitl.db")
    tid = store.create_ticket(_sample_report(), status="pending_approval")
    monkeypatch.setattr(config, "FEISHU_VERIFICATION_TOKEN", "")

    indexed_calls: list[str] = []
    monkeypatch.setattr(
        memory,
        "store_ticket",
        lambda report, ticket_id="": indexed_calls.append(ticket_id) or True,
    )

    app = create_app(store=store, convergence_engine=AlertConvergenceEngine())
    client = TestClient(app)

    resp = client.post(
        "/webhook/feishu/callback",
        json={
            "open_id": "ou_sre_alice",
            "action": {"value": {"ticket_id": tid, "decision": "approve"}},
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["toast"]["type"] == "success"
    assert "card" in body
    assert indexed_calls == [tid]

    ticket = store.get_ticket(tid)
    assert ticket is not None
    assert ticket["status"] == "indexed"
    assert ticket["reviewer"] == "ou_sre_alice"


def test_feishu_callback_reject_skips_milvus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = HITLStore(tmp_path / "hitl.db")
    tid = store.create_ticket(_sample_report(), status="pending_approval")
    monkeypatch.setattr(config, "FEISHU_VERIFICATION_TOKEN", "")

    indexed_calls: list[str] = []
    monkeypatch.setattr(
        memory,
        "store_ticket",
        lambda report, ticket_id="": indexed_calls.append(ticket_id) or True,
    )

    app = create_app(store=store, convergence_engine=AlertConvergenceEngine())
    client = TestClient(app)

    resp = client.post(
        "/webhook/feishu/callback",
        json={
            "open_id": "ou_sre_bob",
            "action": {"value": {"ticket_id": tid, "decision": "reject"}},
        },
    )
    assert resp.status_code == 200
    assert indexed_calls == []
    ticket = store.get_ticket(tid)
    assert ticket is not None
    assert ticket["status"] == "rejected"


def test_mcp_rag_tool_returns_formatted_experience(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        memory,
        "search_tickets",
        lambda q, top_k=None: [
            {
                "score": 0.8912,
                "ticket_id": "INC-20261220-001",
                "suspect_service": "recommendation",
                "kind": "deploy_regression",
                "route": "code_fix_pr",
                "summary": "无界缓存导致 OOM",
                "remediation_detail": "改为有界 deque",
            }
        ],
    )
    res = asyncio.run(rag_tool.execute_search_past_incidents({"query": "Pod OOMKilled 内存增长", "top_k": 3}))
    assert not res.get("is_error")
    text = res["content"][0]["text"]
    assert "INC-20261220-001" in text
    assert "0.8912" in text
    assert "无界缓存导致 OOM" in text
