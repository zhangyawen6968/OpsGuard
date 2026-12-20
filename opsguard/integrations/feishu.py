"""Feishu interactive card builder & webhook dispatcher with HITL approval buttons.

Each card carries interactive `Approve` / `Reject` buttons bound to `ticket_id`.
When an engineer clicks a button in Feishu, Feishu POSTs the callback to our FastAPI
endpoint (`/webhook/feishu/callback`), which approves/rejects the ticket and triggers
BGE vectorization + Milvus indexing ONLY upon human confirmation.
"""
from __future__ import annotations

import json
import urllib.request
from typing import Any, Optional

from opsguard import config
from opsguard.core.schema import Diagnosis, FixResult

_KIND_LABELS = {
    "dependency": "依赖故障",
    "resource": "资源瓶颈",
    "deploy_regression": "发版回归",
    "config": "配置异常",
}

_REMEDIATION_LABELS = {
    "online_op": "线上运维处置",
    "code_fix": "代码缺陷修复",
    "info_only": "仅告警知会",
}


def build_interactive_card(
    diag: Diagnosis,
    *,
    ticket_id: str,
    routing_note: Optional[str] = None,
    fix: Optional[FixResult] = None,
    converged_context: Optional[dict[str, Any]] = None,
    approval_status: str = "pending_approval",
    reviewer: Optional[str] = None,
) -> dict[str, Any]:
    """Construct a Feishu interactive card payload with HITL approval actions."""
    conf_pct = f"{diag.confidence * 100:.0f}%"
    if approval_status in ("indexed", "approved"):
        header_color = "green"
    elif approval_status == "rejected":
        header_color = "grey"
    elif diag.confidence < config.CONFIDENCE_THRESHOLD:
        header_color = "red"
    else:
        header_color = "orange"

    lines = [
        f"**工单编号**：`{ticket_id}`",
        f"**疑似根因服务**：`{diag.suspect_service}`",
        f"**根因分类**：{_KIND_LABELS.get(diag.kind, diag.kind)}",
        f"**诊断置信度**：{conf_pct}",
        f"**建议处置方式**：{_REMEDIATION_LABELS.get(diag.remediation_type, diag.remediation_type)}",
        f"**处置详情**：{diag.remediation_detail}",
    ]
    if diag.executed_actions:
        acts = "；".join(f"`{a.action}` → `{a.target}`" for a in diag.executed_actions)
        lines.append(f"**已自动止血（执行台账）**：{acts}")
    if fix is not None:
        pr_info = fix.pr_url or "未创建 PR"
        lines.append(f"**代码修复状态**：verified=`{fix.verified}` | PR: {pr_info}")
    if converged_context:
        upstream = converged_context.get("affected_upstream") or []
        if upstream:
            lines.append(f"**调用链收敛上游告警**：{', '.join(upstream)}")
    if routing_note:
        lines.append(f"**路由说明**：{routing_note}")

    evidence_md = "\n".join(f"- {item}" for item in diag.evidence)
    elements: list[dict[str, Any]] = [
        {"tag": "div", "text": {"tag": "lark_md", "content": "\n".join(lines)}},
        {"tag": "hr"},
        {"tag": "div", "text": {"tag": "lark_md", "content": f"**关键观测证据**\n{evidence_md}"}},
        {"tag": "hr"},
    ]

    if approval_status == "pending_approval":
        elements.append(
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "✅ 确认归档并沉淀至 Milvus 经验库"},
                        "type": "primary",
                        "value": {"ticket_id": ticket_id, "decision": "approve"},
                    },
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "❌ 驳回（不入库）"},
                        "type": "danger",
                        "value": {"ticket_id": ticket_id, "decision": "reject"},
                    },
                ],
            }
        )
    else:
        status_text = {
            "indexed": f"✅ 已由 `{reviewer or '值班工程师'}` 审批确认，并经 BGE Embedding 向量化存入 Milvus 经验库。",
            "approved": f"✅ 已由 `{reviewer or '值班工程师'}` 审批确认（Milvus 当前降级，未写入向量库）。",
            "rejected": f"❌ 已由 `{reviewer or '值班工程师'}` 驳回，未沉淀至经验库。",
        }.get(approval_status, f"当前状态：{approval_status}")
        elements.append({"tag": "div", "text": {"tag": "lark_md", "content": status_text}})

    return {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {
                "template": header_color,
                "title": {"tag": "plain_text", "content": f"[OpsGuard] {diag.summary}"},
            },
            "elements": elements,
        },
    }


def send_feishu_card(
    diag: Diagnosis,
    *,
    ticket_id: str,
    routing_note: Optional[str] = None,
    fix: Optional[FixResult] = None,
    converged_context: Optional[dict[str, Any]] = None,
    approval_status: str = "pending_approval",
) -> dict[str, Any]:
    """Dispatch Feishu interactive card via webhook (or print to stdout when webhook is unset)."""
    payload = build_interactive_card(
        diag,
        ticket_id=ticket_id,
        routing_note=routing_note,
        fix=fix,
        converged_context=converged_context,
        approval_status=approval_status,
    )

    if not config.FEISHU_WEBHOOK_URL:
        print("\n===== [FEISHU HITL CARD — stdout fallback] =====")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        print("================================================\n")
        return {"sent": False, "status": "stdout_fallback", "card": payload["card"]}

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        config.FEISHU_WEBHOOK_URL,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return {"sent": True, "status": f"http {resp.status}", "card": payload["card"]}
    except Exception as exc:  # noqa: BLE001
        print(f"[feishu] webhook dispatch failed: {exc}")
        return {"sent": False, "status": f"error: {exc}", "card": payload["card"]}
