"""FastAPI HITL approval callback & alert ingestion webhook server.

Endpoints:
- GET  /health                       : Liveness probe
- POST /webhook/alert                : Ingest single alert -> converge -> diagnose -> Feishu HITL card
- POST /webhook/alerts/batch         : Ingest time-window alert batch -> topology convergence -> diagnose roots
- POST /webhook/feishu/callback      : Feishu interactive card callback (handles url_verification & Approve/Reject)
- GET  /tickets                      : List HITL incident tickets
- GET  /tickets/{ticket_id}          : Inspect a single ticket
- POST /tickets/{ticket_id}/approve  : Approve ticket via REST -> BGE embed -> Milvus experience store
- POST /tickets/{ticket_id}/reject   : Reject ticket via REST (do not index into Milvus)
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

from opsguard import config
from opsguard.core.convergence import AlertConvergenceEngine, default_engine
from opsguard.core.schema import Diagnosis, FixResult
from opsguard.integrations import memory
from opsguard.integrations.feishu import build_interactive_card
from opsguard.integrations.hitl_store import HITLStore, default_store
from opsguard.orchestrator import run_alert, run_alert_batch

log = logging.getLogger("opsguard.server")


class ReviewRequest(BaseModel):
    reviewer: str = "operator"
    comment: str = ""


class AlertBatchRequest(BaseModel):
    alerts: list[dict[str, Any]]


def _process_decision(
    store: HITLStore,
    ticket_id: str,
    decision: str,
    *,
    reviewer: str = "feishu-operator",
    comment: str = "",
) -> dict[str, Any]:
    """Apply a human approval/rejection decision; index into Milvus ONLY on approval."""
    ticket = store.get_ticket(ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail=f"Ticket {ticket_id} not found")

    if decision == "approve":
        indexed = memory.store_ticket(ticket["report"], ticket_id=ticket_id)
        final_status = "indexed" if indexed else "approved"
        updated = store.update_status(
            ticket_id,
            final_status,
            reviewer=reviewer,
            comment=comment or "Human approved via HITL",
        )
        return {"ticket": updated, "milvus_indexed": indexed}

    if decision == "reject":
        updated = store.update_status(
            ticket_id,
            "rejected",
            reviewer=reviewer,
            comment=comment or "Human rejected via HITL",
        )
        return {"ticket": updated, "milvus_indexed": False}

    raise HTTPException(status_code=400, detail=f"Unsupported decision: {decision}")


def create_app(
    *,
    store: Optional[HITLStore] = None,
    convergence_engine: Optional[AlertConvergenceEngine] = None,
) -> FastAPI:
    """App factory allowing isolated SQLite stores & convergence engines in tests."""
    app = FastAPI(
        title="OpsGuard HITL & Alert Convergence API",
        version="1.0.0",
        description="FastAPI callback server for Feishu HITL experience approval and microservice alert ingestion.",
    )
    active_store = store or default_store
    active_engine = convergence_engine or default_engine

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "backend": config.REMEDIATION_BACKEND,
            "rag_enabled": config.RAG_ENABLED,
            "hitl_approval_required": config.HITL_APPROVAL_REQUIRED,
        }

    @app.post("/webhook/alert")
    async def ingest_single_alert(alert: dict[str, Any]) -> dict[str, Any]:
        return await run_alert(
            alert,
            convergence_engine=active_engine,
            store=active_store,
        )

    @app.post("/webhook/alerts/batch")
    async def ingest_alert_batch(payload: AlertBatchRequest) -> dict[str, Any]:
        return await run_alert_batch(
            payload.alerts,
            convergence_engine=active_engine,
            store=active_store,
        )

    @app.post("/webhook/feishu/callback")
    async def feishu_card_callback(request: Request) -> dict[str, Any]:
        body: dict[str, Any] = await request.json()

        # 1. Feishu endpoint URL verification handshake
        if body.get("type") == "url_verification" or "challenge" in body:
            return {"challenge": body.get("challenge", "")}

        # 2. Optional verification token check
        if config.FEISHU_VERIFICATION_TOKEN:
            incoming_token = body.get("token") or (body.get("header") or {}).get("token", "")
            if incoming_token != config.FEISHU_VERIFICATION_TOKEN:
                raise HTTPException(status_code=403, detail="Invalid Feishu verification token")

        # 3. Extract interactive card action payload (supports both v1 & v2 callback shapes)
        action = body.get("action") or (body.get("event") or {}).get("action") or {}
        value = action.get("value") or {}
        ticket_id = str(value.get("ticket_id", "")).strip()
        decision = str(value.get("decision", "")).strip().lower()
        reviewer = (
            body.get("open_id")
            or ((body.get("event") or {}).get("operator") or {}).get("open_id")
            or "feishu-operator"
        )

        if not ticket_id or decision not in ("approve", "reject"):
            raise HTTPException(
                status_code=400,
                detail="Missing valid action.value.ticket_id or decision (approve/reject)",
            )

        outcome = _process_decision(active_store, ticket_id, decision, reviewer=str(reviewer))
        ticket = outcome["ticket"]
        report = ticket["report"]
        diag = Diagnosis.model_validate(report["diagnosis"])
        fix = FixResult.model_validate(report["fix"]) if report.get("fix") else None
        updated_card = build_interactive_card(
            diag,
            ticket_id=ticket_id,
            routing_note=report.get("routing_note"),
            fix=fix,
            converged_context=(report.get("alert") or {}).get("converged_context"),
            approval_status=ticket["status"],
            reviewer=ticket["reviewer"],
        )["card"]

        return {
            "toast": {
                "type": "success" if decision == "approve" else "info",
                "content": (
                    "已审批确认并向量化入库 Milvus"
                    if outcome["milvus_indexed"]
                    else ("已审批确认（Milvus 降级未入库）" if decision == "approve" else "已驳回，未入库")
                ),
            },
            "card": updated_card,
        }

    @app.get("/tickets")
    async def list_tickets(status: Optional[str] = None, limit: int = 50) -> dict[str, Any]:
        items = active_store.list_tickets(status=status, limit=limit)
        return {"count": len(items), "tickets": items}

    @app.get("/tickets/{ticket_id}")
    async def get_ticket(ticket_id: str) -> dict[str, Any]:
        ticket = active_store.get_ticket(ticket_id)
        if ticket is None:
            raise HTTPException(status_code=404, detail=f"Ticket {ticket_id} not found")
        return ticket

    @app.post("/tickets/{ticket_id}/approve")
    async def approve_ticket(ticket_id: str, req: ReviewRequest = ReviewRequest()) -> dict[str, Any]:
        return _process_decision(
            active_store, ticket_id, "approve", reviewer=req.reviewer, comment=req.comment
        )

    @app.post("/tickets/{ticket_id}/reject")
    async def reject_ticket(ticket_id: str, req: ReviewRequest = ReviewRequest()) -> dict[str, Any]:
        return _process_decision(
            active_store, ticket_id, "reject", reviewer=req.reviewer, comment=req.comment
        )

    return app


app = create_app()


def main() -> None:
    import uvicorn

    uvicorn.run(
        "opsguard.server:app",
        host=config.HITL_SERVER_HOST,
        port=config.HITL_SERVER_PORT,
        reload=False,
    )


if __name__ == "__main__":
    main()
