"""Centralized runtime configuration loaded from environment variables (.env supported)."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(REPO_ROOT / ".env", override=False)


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off", ""}


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    return int(raw) if raw and raw.strip() else default


def _float(name: str, default: float) -> float:
    raw = os.getenv(name)
    return float(raw) if raw and raw.strip() else default


# --- LLM & Claude Agent SDK ---
MODEL: str = os.getenv("OPSGUARD_MODEL", "claude-sonnet-4-20250514")
LLM_BASE_URL: str = os.getenv("OPSGUARD_LLM_BASE_URL", "")
LLM_API_KEY: str = os.getenv("OPSGUARD_LLM_API_KEY", os.getenv("ANTHROPIC_API_KEY", ""))
LLM_AUTH_TOKEN: str = os.getenv("OPSGUARD_LLM_AUTH_TOKEN", "")
MAX_BUDGET_USD: float | None = (
    float(os.getenv("MAX_BUDGET_USD")) if os.getenv("MAX_BUDGET_USD") else None
)

# --- Execution Backend & Remediation ---
REMEDIATION_BACKEND: str = os.getenv("OPSGUARD_BACKEND", "k8s").strip().lower()
K8S_NAMESPACE: str = os.getenv("OPSGUARD_K8S_NAMESPACE", "otel-demo")
REMEDIATION_ENABLED: bool = _bool("OPSGUARD_REMEDIATION_ENABLED", True)
REMEDIATION_ALLOWED_TARGETS: str = os.getenv(
    "OPSGUARD_REMEDIATION_TARGETS",
    "recommendation,ad,frontend,cart,checkout,currency,payment,shipping,quote,email",
)

# --- Observability Stack ---
PROMETHEUS_URL: str = os.getenv("PROMETHEUS_URL", "http://localhost:9090").rstrip("/")
JAEGER_URL: str = os.getenv("JAEGER_URL", "http://localhost:16686").rstrip("/")
JAEGER_LOOKBACK_MS: int = _int("JAEGER_LOOKBACK_MS", 3_600_000)

# --- Alert Convergence ---
CONVERGENCE_WINDOW_SECONDS: int = _int("CONVERGENCE_WINDOW_SECONDS", 60)
DEDUP_TTL_SECONDS: int = _int("DEDUP_TTL_SECONDS", 1800)

# --- GitHub Code-Fix PR ---
GITHUB_TOKEN: str = os.getenv("GITHUB_TOKEN", "")
GITHUB_UPSTREAM_OWNER: str = os.getenv("GITHUB_UPSTREAM_OWNER", "")
GITHUB_REPO: str = os.getenv("GITHUB_REPO", "recommendation")
GITHUB_FORK_OWNER: str = os.getenv("GITHUB_FORK_OWNER", GITHUB_UPSTREAM_OWNER)
GITHUB_DEFAULT_BRANCH: str = os.getenv("GITHUB_DEFAULT_BRANCH", "main")
GITHUB_API_BASE: str = os.getenv("GITHUB_API_BASE", "https://api.github.com").rstrip("/")
WORKSPACE_DIR: Path = Path(os.getenv("OPSGUARD_WORKSPACE_DIR", str(REPO_ROOT / "workspace")))

# --- Feishu Interactive Card & FastAPI HITL Callback ---
FEISHU_WEBHOOK_URL: str = os.getenv("FEISHU_WEBHOOK_URL", "")
FEISHU_VERIFICATION_TOKEN: str = os.getenv("FEISHU_VERIFICATION_TOKEN", "")
HITL_APPROVAL_REQUIRED: bool = _bool("HITL_APPROVAL_REQUIRED", True)
HITL_DB_PATH: Path = Path(os.getenv("HITL_DB_PATH", str(REPO_ROOT / "data" / "tickets.db")))
HITL_SERVER_HOST: str = os.getenv("HITL_SERVER_HOST", "0.0.0.0")
HITL_SERVER_PORT: int = _int("HITL_SERVER_PORT", 8088)
HITL_CALLBACK_PUBLIC_URL: str = os.getenv(
    "HITL_CALLBACK_PUBLIC_URL",
    f"http://localhost:{HITL_SERVER_PORT}/webhook/feishu/callback",
)

# --- Agentic RAG (Milvus + Local BGE Embedding) ---
RAG_ENABLED: bool = _bool("OPSGUARD_RAG_ENABLED", True)
MILVUS_URI: str = os.getenv("MILVUS_URI", "http://localhost:19530")
MILVUS_COLLECTION: str = os.getenv("MILVUS_COLLECTION", "opsguard_incidents")
EMBEDDING_MODEL: str = os.getenv("OPSGUARD_EMBEDDING_MODEL", "BAAI/bge-small-zh-v1.5")
EMBEDDING_DIM: int = _int("EMBEDDING_DIM", 512)
RAG_TOP_K: int = _int("RAG_TOP_K", 5)

# --- Guardrails & Retry ---
CONFIDENCE_THRESHOLD: float = _float("CONFIDENCE_THRESHOLD", 0.6)
DIAGNOSE_MAX_TURNS: int = _int("DIAGNOSE_MAX_TURNS", 40)
DIAGNOSE_TIMEOUT_S: int = _int("DIAGNOSE_TIMEOUT_S", 600)
FIX_MAX_TURNS: int = _int("FIX_MAX_TURNS", 40)
FIX_TIMEOUT_S: int = _int("FIX_TIMEOUT_S", 900)
SCHEMA_RETRY_MAX: int = _int("SCHEMA_RETRY_MAX", 2)
