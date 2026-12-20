"""SQLite persistence for HITL incident tickets awaiting human approval before Milvus indexing."""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from opsguard import config


class HITLStore:
    """Durable ticket state store: pending_approval -> approved -> indexed | rejected."""

    def __init__(self, db_path: Optional[Path | str] = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else config.HITL_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tickets (
                    ticket_id TEXT PRIMARY KEY,
                    fingerprint TEXT,
                    service TEXT,
                    route TEXT,
                    status TEXT NOT NULL,
                    reviewer TEXT,
                    review_comment TEXT,
                    report_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.commit()

    def create_ticket(
        self,
        report: dict[str, Any],
        *,
        status: str = "pending_approval",
        ticket_id: Optional[str] = None,
    ) -> str:
        tid = ticket_id or f"INC-{time.strftime('%Y%m%d')}-{uuid.uuid4().hex[:8]}"
        now = time.time()
        diag = report.get("diagnosis") or {}
        meta = report.get("meta") or {}
        payload = dict(report)
        payload["ticket_id"] = tid
        payload["approval_status"] = status

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tickets (
                    ticket_id, fingerprint, service, route, status,
                    reviewer, review_comment, report_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?)
                """,
                (
                    tid,
                    str(meta.get("fingerprint", "")),
                    str(diag.get("suspect_service", "unknown")),
                    str(report.get("route", "")),
                    status,
                    json.dumps(payload, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            conn.commit()
        return tid

    def get_ticket(self, ticket_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM tickets WHERE ticket_id = ?", (ticket_id,)
            ).fetchone()
        if row is None:
            return None
        return self._row_to_dict(row)

    def list_tickets(
        self, *, status: Optional[str] = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM tickets WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM tickets ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def update_status(
        self,
        ticket_id: str,
        status: str,
        *,
        reviewer: str = "feishu-operator",
        comment: str = "",
    ) -> Optional[dict[str, Any]]:
        existing = self.get_ticket(ticket_id)
        if existing is None:
            return None
        now = time.time()
        report = existing["report"]
        report["approval_status"] = status
        report["reviewer"] = reviewer
        if comment:
            report["review_comment"] = comment

        with self._connect() as conn:
            conn.execute(
                """
                UPDATE tickets
                SET status = ?, reviewer = ?, review_comment = ?, report_json = ?, updated_at = ?
                WHERE ticket_id = ?
                """,
                (
                    status,
                    reviewer,
                    comment,
                    json.dumps(report, ensure_ascii=False),
                    now,
                    ticket_id,
                ),
            )
            conn.commit()
        return self.get_ticket(ticket_id)

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "ticket_id": row["ticket_id"],
            "fingerprint": row["fingerprint"],
            "service": row["service"],
            "route": row["route"],
            "status": row["status"],
            "reviewer": row["reviewer"],
            "review_comment": row["review_comment"],
            "report": json.loads(row["report_json"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }


default_store = HITLStore()
