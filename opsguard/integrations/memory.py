"""Cross-service incident experience store backed by Milvus + local BGE Embedding.

Design guarantees:
- Lazy-loads BGE (`BAAI/bge-small-zh-v1.5`) and Milvus collection on first use.
- Prefers local ModelScope cache (~/.cache/modelscope) for offline/fast startup.
- Graceful degradation: if RAG is disabled, Milvus is down, or embedding fails,
  all methods return cleanly (False / []) and never crash the diagnosis pipeline.
- Tickets are written ONLY after human approval (HITL) via FastAPI callback (unless
  HITL_APPROVAL_REQUIRED=0).
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Optional

from opsguard import config

log = logging.getLogger("opsguard.memory")

_model: Any = None
_collection: Any = None
_connected: bool = False


def _resolve_model_path() -> str:
    ms_cache = os.path.expanduser(
        os.path.join("~/.cache/modelscope", config.EMBEDDING_MODEL)
    )
    if os.path.isdir(ms_cache):
        return ms_cache
    return config.EMBEDDING_MODEL


def _get_model() -> Any:
    global _model
    if _model is not None:
        return _model
    try:
        from sentence_transformers import SentenceTransformer

        path = _resolve_model_path()
        log.info("Loading local BGE embedding model from %s", path)
        _model = SentenceTransformer(path)
    except Exception as exc:  # noqa: BLE001
        log.warning("BGE embedding model unavailable; RAG degraded to no-op: %s", exc)
        _model = None
    return _model


def embed(text: str, *, is_query: bool = False) -> Optional[list[float]]:
    """Encode text into a normalized BGE vector; returns None on failure."""
    model = _get_model()
    if model is None:
        return None
    try:
        payload = (
            f"为这个句子生成表示以用于检索相关文章：{text}" if is_query else text
        )
        vec = model.encode(payload, normalize_embeddings=True)
        return vec.tolist()
    except Exception as exc:  # noqa: BLE001
        log.warning("Embedding failed: %s", exc)
        return None


def _ensure_collection() -> Any:
    global _collection, _connected
    if _collection is not None:
        return _collection
    try:
        from pymilvus import (
            Collection,
            CollectionSchema,
            DataType,
            FieldSchema,
            connections,
            utility,
        )

        if not _connected:
            connections.connect(alias="default", uri=config.MILVUS_URI)
            _connected = True

        name = config.MILVUS_COLLECTION
        if utility.has_collection(name):
            _collection = Collection(name)
            _collection.load()
            return _collection

        fields = [
            FieldSchema(name="id", dtype=DataType.INT64, is_primary=True, auto_id=True),
            FieldSchema(name="vector", dtype=DataType.FLOAT_VECTOR, dim=config.EMBEDDING_DIM),
            FieldSchema(name="ticket_id", dtype=DataType.VARCHAR, max_length=64),
            FieldSchema(name="fingerprint", dtype=DataType.VARCHAR, max_length=64),
            FieldSchema(name="alertname", dtype=DataType.VARCHAR, max_length=256),
            FieldSchema(name="suspect_service", dtype=DataType.VARCHAR, max_length=256),
            FieldSchema(name="kind", dtype=DataType.VARCHAR, max_length=64),
            FieldSchema(name="route", dtype=DataType.VARCHAR, max_length=64),
            FieldSchema(name="summary", dtype=DataType.VARCHAR, max_length=4096),
            FieldSchema(name="remediation_detail", dtype=DataType.VARCHAR, max_length=4096),
            FieldSchema(name="ts", dtype=DataType.DOUBLE),
        ]
        schema = CollectionSchema(fields, description="OpsGuard approved incident experience store")
        _collection = Collection(name, schema)
        _collection.create_index(
            field_name="vector",
            index_params={
                "index_type": "HNSW",
                "metric_type": "IP",
                "params": {"M": 8, "efConstruction": 64},
            },
        )
        _collection.load()
        log.info("Created Milvus collection %s (dim=%d)", name, config.EMBEDDING_DIM)
        return _collection
    except Exception as exc:  # noqa: BLE001
        log.warning("Milvus unavailable; RAG degraded to no-op: %s", exc)
        _collection = None
        return None


def _ticket_text(diag: dict[str, Any]) -> str:
    parts = [
        str(diag.get("suspect_service", "")),
        str(diag.get("summary", "")),
        str(diag.get("remediation_detail", "")),
        "\n".join(diag.get("evidence", []) or []),
    ]
    return "\n".join(p for p in parts if p).strip()


def _truncate(text: str, limit: int) -> str:
    return text[:limit] if text else ""


def store_ticket(report: dict[str, Any], *, ticket_id: str = "") -> bool:
    """Vectorize an approved incident report with BGE and persist it to Milvus.

    Returns True if successfully indexed in Milvus, False if skipped/degraded.
    """
    if not config.RAG_ENABLED:
        return False
    diag = report.get("diagnosis")
    if not diag:
        return False
    try:
        vec = embed(_ticket_text(diag), is_query=False)
        if vec is None:
            return False
        col = _ensure_collection()
        if col is None:
            return False

        alert = report.get("alert", {}) or {}
        meta = report.get("meta", {}) or {}
        col.insert(
            [
                {
                    "vector": vec,
                    "ticket_id": _truncate(ticket_id or report.get("ticket_id", ""), 64),
                    "fingerprint": _truncate(str(meta.get("fingerprint", "")), 64),
                    "alertname": _truncate(str(alert.get("alertname", "")), 256),
                    "suspect_service": _truncate(str(diag.get("suspect_service", "")), 256),
                    "kind": _truncate(str(diag.get("kind", "")), 64),
                    "route": _truncate(str(report.get("route", "")), 64),
                    "summary": _truncate(str(diag.get("summary", "")), 4096),
                    "remediation_detail": _truncate(str(diag.get("remediation_detail", "")), 4096),
                    "ts": time.time(),
                }
            ]
        )
        col.flush()
        log.info(
            "Indexed approved ticket=%s service=%s kind=%s",
            ticket_id,
            diag.get("suspect_service"),
            diag.get("kind"),
        )
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("store_ticket failed (ignored): %s", exc)
        return False


def search_tickets(query: str, top_k: Optional[int] = None) -> list[dict[str, Any]]:
    """Semantic similarity search over approved cross-service incident tickets."""
    if not config.RAG_ENABLED or not query.strip():
        return []
    k = top_k or config.RAG_TOP_K
    try:
        vec = embed(query, is_query=True)
        if vec is None:
            return []
        col = _ensure_collection()
        if col is None:
            return []

        hits = col.search(
            data=[vec],
            anns_field="vector",
            param={"metric_type": "IP", "params": {"ef": 64}},
            limit=k,
            output_fields=[
                "ticket_id",
                "alertname",
                "suspect_service",
                "kind",
                "route",
                "summary",
                "remediation_detail",
                "ts",
            ],
        )
        results: list[dict[str, Any]] = []
        for hit in hits[0]:
            e = hit.entity
            results.append(
                {
                    "score": round(float(hit.distance), 4),
                    "ticket_id": e.get("ticket_id"),
                    "alertname": e.get("alertname"),
                    "suspect_service": e.get("suspect_service"),
                    "kind": e.get("kind"),
                    "route": e.get("route"),
                    "summary": e.get("summary"),
                    "remediation_detail": e.get("remediation_detail"),
                    "ts": e.get("ts"),
                }
            )
        return results
    except Exception as exc:  # noqa: BLE001
        log.warning("search_tickets failed (ignored): %s", exc)
        return []
