"""Main dual-agent orchestration pipeline.

Flow:
  Alert(s) -> Time-window aggregation & Call-chain topology convergence
           -> Diagnosis Agent (read + whitelisted low-risk remediation + Agentic RAG + Skills)
           -> Low-confidence escape hatch (confidence < threshold -> Feishu HITL)
           -> Risk-tiered routing:
                * online_op + ledger non-empty     -> auto_remediated (+ optional also_code_fix PR)
                * online_op + ledger empty         -> feishu_online_op (+ optional also_code_fix PR)
                * code_fix                         -> Code-Fix Agent (build+test -> PR, else feishu_fix_unverified)
                * info_only                        -> info_only
           -> Persist ticket in HITLStore (`pending_approval`) + send Feishu interactive approval card
           -> Human approves via FastAPI callback -> BGE Embedding -> Milvus experience store
"""
from __future__ import annotations

from typing import Any, Optional

from opsguard import config
from opsguard.agents.code_fix import code_fix
from opsguard.agents.diagnose import diagnose
from opsguard.core.convergence import AlertConvergenceEngine, alert_fingerprint, default_engine
from opsguard.core.schema import Diagnosis, FixResult
from opsguard.integrations import memory
from opsguard.integrations.feishu import send_feishu_card
from opsguard.integrations.hitl_store import HITLStore, default_store


def _build_report(
    alert: dict[str, Any],
    diagnosis: Optional[Diagnosis],
    *,
    route: str,
    meta: dict[str, Any],
    fix: Optional[FixResult] = None,
    feishu: Optional[dict[str, Any]] = None,
    routing_note: Optional[str] = None,
    ticket_id: Optional[str] = None,
    approval_status: Optional[str] = None,
) -> dict[str, Any]:
    return {
        "ticket_id": ticket_id,
        "approval_status": approval_status,
        "alert": alert,
        "route": route,
        "routing_note": routing_note,
        "diagnosis": diagnosis.model_dump(by_alias=True) if diagnosis else None,
        "fix": fix.model_dump() if fix else None,
        "feishu": feishu,
        "meta": meta,
    }


def _auto_remediation_note(diag: Diagnosis) -> str:
    acts = "；".join(f"{a.action} -> {a.target}" for a in diag.executed_actions)
    return f"已通过白名单自动执行低风险止血（{acts}），请人工复核并确认是否沉淀至经验库。"


async def run_alert(
    alert: dict[str, Any],
    *,
    convergence_engine: Optional[AlertConvergenceEngine] = None,
    store: Optional[HITLStore] = None,
    skip_dedup: bool = False,
) -> dict[str, Any]:
    """Process a single alert end-to-end and persist a HITL ticket."""
    engine = convergence_engine or default_engine
    ticket_store = store or default_store

    fp = alert_fingerprint(alert)
    if not skip_dedup and engine.is_duplicate(fp):
        return _build_report(alert, None, route="skipped_duplicate", meta={"fingerprint": fp})

    # === Stage 1: Diagnosis Agent ===
    dr = await diagnose(alert)
    diag: Diagnosis = dr["diagnosis"]
    meta: dict[str, Any] = dict(dr["meta"])
    meta["fingerprint"] = fp
    converged_ctx = alert.get("converged_context")

    # === Low-confidence escape hatch ===
    if diag.confidence < config.CONFIDENCE_THRESHOLD:
        note = f"置信度 {diag.confidence:.2f} < 阈值 {config.CONFIDENCE_THRESHOLD}，走低置信度逃生口降级人工处理。"
        return _finalize_ticket(
            alert,
            diag,
            route="feishu_low_confidence",
            meta=meta,
            routing_note=note,
            converged_ctx=converged_ctx,
            store=ticket_store,
            send_card=True,
        )

    # === Stage 2: Risk-tiered Routing & Hybrid Root-Cause ===
    if diag.remediation_type == "online_op":
        auto_done = bool(diag.executed_actions)
        note = _auto_remediation_note(diag) if auto_done else "高风险或未命中白名单的线上操作，请值班工程师人工审批执行。"

        if diag.also_code_fix:
            fr = await code_fix(diag.model_dump(by_alias=True))
            fix_res: FixResult = fr["fix"]
            meta["fix_meta"] = fr["meta"]
            if fix_res.verified:
                route = (
                    "auto_remediated_and_code_fix_pr"
                    if auto_done
                    else "online_op_and_code_fix_pr"
                )
                prefix = "混合根因（先止血再根治）：已自动止血" if auto_done else "混合根因：已通知人工止血"
                note = f"{prefix}，且修复 Agent 已通过 build+test 验证并提交 PR。"
            else:
                route = "auto_remediated" if auto_done else "feishu_online_op"
                note = f"{note}（同步触发的代码修复未通过验证，需人工跟进根治。）"
            return _finalize_ticket(
                alert,
                diag,
                route=route,
                meta=meta,
                fix=fix_res,
                routing_note=note,
                converged_ctx=converged_ctx,
                store=ticket_store,
                send_card=True,
            )

        route = "auto_remediated" if auto_done else "feishu_online_op"
        return _finalize_ticket(
            alert,
            diag,
            route=route,
            meta=meta,
            routing_note=note,
            converged_ctx=converged_ctx,
            store=ticket_store,
            send_card=True,
        )

    if diag.remediation_type == "code_fix":
        fr = await code_fix(diag.model_dump(by_alias=True))
        fix_res = fr["fix"]
        meta["fix_meta"] = fr["meta"]
        if not fix_res.verified:
            note = "定位到代码缺陷，但自动修复未通过本地 build+test 验证，已拦截 PR 并降级人工。"
            return _finalize_ticket(
                alert,
                diag,
                route="feishu_fix_unverified",
                meta=meta,
                fix=fix_res,
                routing_note=note,
                converged_ctx=converged_ctx,
                store=ticket_store,
                send_card=True,
            )
        note = "代码修复 Agent 已完成改码与 build+test 验证并自动提交 PR，请人工确认沉淀至经验库。"
        return _finalize_ticket(
            alert,
            diag,
            route="code_fix_pr",
            meta=meta,
            fix=fix_res,
            routing_note=note,
            converged_ctx=converged_ctx,
            store=ticket_store,
            send_card=True,
        )

    # info_only
    return _finalize_ticket(
        alert,
        diag,
        route="info_only",
        meta=meta,
        routing_note="仅信息告知，无需线上变更或代码修复。",
        converged_ctx=converged_ctx,
        store=ticket_store,
        send_card=False,
    )


def _finalize_ticket(
    alert: dict[str, Any],
    diag: Diagnosis,
    *,
    route: str,
    meta: dict[str, Any],
    routing_note: Optional[str],
    converged_ctx: Optional[dict[str, Any]],
    store: HITLStore,
    send_card: bool,
    fix: Optional[FixResult] = None,
) -> dict[str, Any]:
    """Persist ticket and enforce HITL approval gate before Milvus indexing."""
    draft = _build_report(
        alert,
        diag,
        route=route,
        meta=meta,
        fix=fix,
        routing_note=routing_note,
    )

    if config.HITL_APPROVAL_REQUIRED:
        ticket_id = store.create_ticket(draft, status="pending_approval")
        approval_status = "pending_approval"
    else:
        ticket_id = store.create_ticket(draft, status="approved")
        indexed = memory.store_ticket(draft, ticket_id=ticket_id)
        approval_status = "indexed" if indexed else "approved"
        store.update_status(ticket_id, approval_status, reviewer="auto-bypass")

    feishu_res: Optional[dict[str, Any]] = None
    if send_card:
        feishu_res = send_feishu_card(
            diag,
            ticket_id=ticket_id,
            routing_note=routing_note,
            fix=fix,
            converged_context=converged_ctx,
            approval_status=approval_status,
        )

    return _build_report(
        alert,
        diag,
        route=route,
        meta=meta,
        fix=fix,
        feishu=feishu_res,
        routing_note=routing_note,
        ticket_id=ticket_id,
        approval_status=approval_status,
    )


async def run_alert_batch(
    alerts: list[dict[str, Any]],
    *,
    convergence_engine: Optional[AlertConvergenceEngine] = None,
    store: Optional[HITLStore] = None,
) -> dict[str, Any]:
    """Run time-window aggregation + topology convergence on a burst of alerts, then diagnose roots."""
    engine = convergence_engine or default_engine
    conv = engine.converge_batch(alerts)
    reports: list[dict[str, Any]] = []
    for root_alert in conv.root_alerts:
        report = await run_alert(
            root_alert,
            convergence_engine=engine,
            store=store,
            skip_dedup=True,  # already deduplicated & marked seen by converge_batch
        )
        reports.append(report)
    return {
        "input_count": len(alerts),
        "diagnosed_count": len(reports),
        "suppressed_duplicates": conv.suppressed_duplicates,
        "suppressed_cascades": conv.suppressed_cascades,
        "reports": reports,
    }
